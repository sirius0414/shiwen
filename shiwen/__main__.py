"""Single-process server CLI. Collection and deployment are independent."""

from __future__ import annotations

import argparse
import getpass
import ipaddress
import re
import socket
import sqlite3
import sys
import warnings
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from .api import WEB, create_app
from .db import Database, Problem, get
from .gateway import GatewayError
from .ownership import exclusive

_LOCAL = "127.0.0.1"


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # An unknown argument could contain a secret or a private directory.
        self.exit(2, "参数无效。 Invalid arguments. See --help.\n")


class _LocalServer(uvicorn.Server):
    """Report the actual bound address only after ASGI startup succeeds."""

    def __init__(self, config: uvicorn.Config, *, demo: bool):
        super().__init__(config)
        self.suffix = "/demo/" if demo else "/"

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self.started:
            port = self.servers[0].sockets[0].getsockname()[1]
            print(f"拾问 · Shiwen   http://localhost:{port}{self.suffix}", flush=True)


def parser(prog: str = "python -m shiwen") -> Parser:
    root = Parser(prog=prog, description="拾问 · Shiwen")
    commands = root.add_subparsers(dest="command", required=True)
    new = commands.add_parser("init", help="新建个人数据库 · Initialize an empty library")
    new.add_argument("--db", required=True, type=Path, help="新数据库文件 · New library file")
    sample = commands.add_parser("demo", help="本机临时样例 · Temporary local sample")
    run = commands.add_parser("serve", help="启动服务 · Start the server")
    for command in (sample, run):
        command.add_argument(
            "--port",
            type=int,
            default=8765,
            help="监听端口，0 代表自动分配 · Port, 0 for automatic selection"
            if command is sample
            else "监听端口 · Port",
        )
    run.add_argument("--db", required=True, type=Path, help="数据库文件 · Library file")
    run.add_argument(
        "--demo", action="store_true", help="同时开放临时样例 · Also serve an isolated sample"
    )
    run.add_argument(
        "--host", type=ipaddress.IPv4Address, default=_LOCAL, help="监听 IPv4 地址 · IPv4 bind address"
    )
    run.add_argument("--public-host", help="外部 HTTPS 主机名 · External HTTPS hostname")
    run.add_argument("--cert", type=Path, help="证书链 · TLS certificate chain")
    run.add_argument("--key", type=Path, help="证书私钥 · TLS private key")
    run.add_argument(
        "--proxy-loopback", action="store_true", help="仅信任本机 HTTPS 反代 · Trust a local TLS proxy"
    )
    run.add_argument("--model-config", type=Path, help="模型配置 · Model settings file")
    run.add_argument("--setup-file", type=Path, help="初次设置码文件 · Initial setup code file")
    commands.add_parser("gateway", help="模型目录和授权 · Model catalog and credentials")
    commands.add_parser("backup", help="备份和恢复 · Back up and restore")
    return root


def _setup(path: Path, setup_file: Path | None, required: bool) -> str | None:
    if not required and not setup_file:
        return None
    store = Database(path)
    store.initialize(create=False)
    with store.session() as db:
        if get(db, "password"):
            return None
    if setup_file:
        with setup_file.open(encoding="utf-8") as f:
            code = f.read(258).strip()
    else:
        if not sys.stdin.isatty():
            raise Problem("setup_file_required")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            code = getpass.getpass("初次设置码 · Initial setup code (16–256) ")
    if not 16 <= len(code.strip()) <= 256:
        raise Problem("invalid_setup")
    return code


def _run(options: argparse.Namespace, resources: ExitStack) -> None:
    if options.command == "init":
        store = Database(options.db)
        with exclusive(store.path, creating=True):
            store.initialize(new_only=True)
        print("已初始化空库。 Library initialized.")
        return
    demo = options.command == "demo"
    if not (0 if demo else 1) <= options.port <= 65535:
        raise Problem("invalid_port")
    host = _LOCAL if demo else str(options.host)
    proxy = not demo and options.proxy_loopback
    tls = not demo and bool(options.cert or options.key)
    public = None if demo else options.public_host
    remote = host != _LOCAL or proxy or tls or public is not None
    if remote and (
        proxy
        and (host != _LOCAL or tls)
        or not proxy
        and not (options.cert and options.key)
        or not public
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,251}[A-Za-z0-9]", public)
    ):
        raise Problem("https_required")
    if not demo and options.demo and (host != _LOCAL or proxy):
        raise Problem("sample_local_only")
    if demo:
        temp = resources.enter_context(TemporaryDirectory(prefix="shiwen-"))
        db_path = Path(temp) / "library.sqlite3"
        code = None
    else:
        db_path = options.db
        resources.enter_context(exclusive(db_path))
        code = _setup(db_path, options.setup_file, remote)
    if not (WEB / "index.html").is_file():
        print("网页尚未构建。 Web assets missing. See README.", file=sys.stderr)
    application = create_app(
        db_path,
        demo=demo or options.demo,
        temporary=demo,
        setup_code=code,
        model_config=None if demo else options.model_config,
        hosts=(public.lower(),) if public else ("localhost", _LOCAL),
        require_https=remote,
        create=demo,
    )
    config = uvicorn.Config(
        application,
        host=host,
        port=options.port,
        workers=1,
        access_log=False,
        proxy_headers=proxy,
        forwarded_allow_ips=_LOCAL if proxy else "",
        server_header=False,
        ssl_certfile=str(options.cert) if tls else None,
        ssl_keyfile=str(options.key) if tls else None,
        log_level="warning",
        ws="none",
        limit_concurrency=96,
        timeout_keep_alive=5,
    )
    server = uvicorn.Server(config) if remote else _LocalServer(config, demo=demo)
    server.run()


def main(argv: list[str] | None = None, *, prog: str = "python -m shiwen") -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["gateway"]:
        from .gateway.__main__ import main as gateway_main

        return gateway_main(args[1:], prog=f"{prog} gateway")
    if args[:1] == ["backup"]:
        from .backup.__main__ import main as backup_main

        return backup_main(args[1:], prog=f"{prog} backup")
    options = parser(prog).parse_args(args)
    try:
        with ExitStack() as resources:
            _run(options, resources)
    except (Problem, GatewayError) as exc:
        if exc.code == "library_busy":
            print("资料库正在使用。 Library already in use.", file=sys.stderr)
        else:
            print(f"无法启动 · Startup failed ({exc.code})", file=sys.stderr)
        return 2
    except (sqlite3.Error, OSError, EOFError, getpass.GetPassWarning, UnicodeError):
        print("请检查配置文件和访问权限。 Check the files and access permissions.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
