"""Isolated entry point for the Linux package. No system or user site-packages."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def supported(target: dict) -> bool:
    if not (
        isinstance(target, dict)
        and sys.platform == "linux"
        and sys.implementation.name == "cpython"
        and sys.flags.isolated
        and sys.flags.no_site
        and sys.flags.dont_write_bytecode
        and sys.flags.utf8_mode
        and "t" not in sys.abiflags
        and list(sys.version_info[:2]) == target["python"]
        and os.uname().machine == target["machine"]
    ):
        return False
    glibc = os.confstr("CS_GNU_LIBC_VERSION") or ""
    return glibc.startswith("glibc ") and tuple(map(int, glibc.split()[1].split(".")[:2])) >= (2, 28)


def check(root: Path) -> int:
    try:
        from portable_inventory import verify_manifest

        verify_manifest(root)
        from check_server import main

        main(launcher=(str(root / "shiwen"),))
    except Exception:  # noqa: BLE001 - keep check inputs and filenames private
        print("校验未通过。 Installation check failed.", file=sys.stderr)
        return 1
    return 0


def run(args: list[str]) -> int:
    if not args or args in (["--help"], ["-h"]):
        print(
            """拾问服务端 · Shiwen Server

  ./shiwen demo                  临时样例 · Temporary local sample
  ./shiwen init --db FILE        新建空库 · Initialize an empty library
  ./shiwen serve --db FILE       启动服务 · Start the server
  ./shiwen backup --help         备份和迁移 · Backup and migration
  ./shiwen gateway --help        模型凭据 · Model credentials
  ./shiwen --check-installation  隔离自检 · Isolated installation check"""
        )
        return 0 if args else 2
    if args[0] in {"demo", "init", "serve", "backup", "gateway"}:
        from shiwen.__main__ import main

        return main(args, prog="./shiwen")
    print("参数无效。 Invalid arguments. See --help.", file=sys.stderr)
    return 2


def main() -> int:
    here = Path(__file__).resolve().parent
    try:
        import sqlite3
        from contextlib import closing

        if not supported(json.loads((here / "target.json").read_bytes())):
            raise ValueError
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("SELECT json_valid('[]')")
    except (ImportError, KeyError, OSError, TypeError, ValueError, RuntimeError):
        print("请核对安装包、处理器和 Python。 Check package, processor and Python.", file=sys.stderr)
        return 1
    except sqlite3.Error:
        print("需要 SQLite 的 JSON 功能。 SQLite JSON support required.", file=sys.stderr)
        return 1
    sys.path.extend((str(here), str(here / "packages")))
    if sys.argv[1:] == ["--check-installation"]:
        return check(here.parent)
    try:
        return run(sys.argv[1:])
    except (ImportError, OSError):
        print("运行环境不完整。 Incomplete runtime. See README.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
