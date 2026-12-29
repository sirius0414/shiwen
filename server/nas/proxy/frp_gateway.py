#!/usr/bin/python3 -I
"""Publish an already configured NAS through a pinned, loopback-only frp endpoint."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
from http.client import HTTPException
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
SETTINGS = ROOT / "link.json"
CERT = ROOT / "origin.crt"
TOOL = ROOT / "nginx_site.py"
NGINX = Path("/etc/nginx")
SITE = NGINX / "conf.d/shiwen.conf"
USAGE = """拾问 HTTPS 网关 · Shiwen HTTPS gateway
  ./start           使用已核验的入口启用 HTTPS · Enable the verified HTTPS endpoint
  ./start check     只读预检 · Read-only prerequisites
  ./start status    检查访问状态 · Verify public site locally
  ./start stop      停用拾问站点 · Disable the managed site
NAS 设置码只在 NAS 终端输入。 Only enter a setup code on the NAS."""


class Stop(Exception):
    pass


def require(ok: bool, message: str) -> None:
    if not ok:
        raise Stop(message)


def capture(argv: list[str]) -> str:
    result = subprocess.run(
        argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=10, check=False
    )
    require(result.returncode == 0, "请检查 Nginx 与 frps 配置。 Check Nginx and frps.")
    return result.stdout.decode("utf-8", "replace")


def discover() -> tuple[str, str, str]:
    # Read only public routing directives, never the private key or a complete config dump.
    candidates = set()
    files = [
        NGINX / "nginx.conf",
        *(NGINX / "conf.d").glob("*.conf"),
        *(NGINX / "sites-enabled").glob("*"),
    ]
    for path in files:
        if path == SITE or not path.is_file() or not os.access(path, os.R_OK):
            continue
        meta = capture(
            [
                "awk",
                '$1=="server_name" || $1=="ssl_certificate" || $1=="ssl_certificate_key" {print}',
                str(path),
            ]
        )
        fields: dict[str, set[str]] = {}
        for line in meta.splitlines():
            directive = line.partition(";")[0].split()
            if len(directive) > 1:
                fields.setdefault(directive[0], set()).update(x.strip("'\"") for x in directive[1:])
        names = {
            x
            for x in fields.get("server_name", set())
            if re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", x)
        }
        certs = fields.get("ssl_certificate", set())
        keys = fields.get("ssl_certificate_key", set())
        if len(names) == len(certs) == len(keys) == 1:
            candidates.add((next(iter(names)), next(iter(certs)), next(iter(keys))))
    require(len(candidates) == 1, "未找到唯一的 HTTPS 配置，请使用手动模式。 Ambiguous TLS settings.")
    return candidates.pop()


def settings() -> tuple[dict, SimpleNamespace]:
    cfg = json.loads(SETTINGS.read_bytes())
    for file, attr in [(CERT, "pin"), (TOOL, "tool_hash")]:
        require(
            file.is_file()
            and not file.is_symlink()
            and hashlib.sha256(file.read_bytes()).hexdigest() == cfg.get(attr),
            "网关组件或源站证书不匹配。 Check gateway files and origin certificate.",
        )
    site = SimpleNamespace(**runpy.run_path(str(TOOL)))
    return cfg, site


def listener(port: int) -> list[str]:
    return capture(["ss", "-H", "-ltn", f"sport = :{port}"]).splitlines()


def ensure_pin(path: Path) -> bool:
    if path.exists() or path.is_symlink():
        require(
            path.is_file()
            and not path.is_symlink()
            and path.stat().st_uid == 0
            and path.stat().st_size == CERT.stat().st_size
            and path.read_bytes() == CERT.read_bytes(),
            "已有不同的源站证书。 Existing origin certificate differs.",
        )
        return False
    with path.open("xb") as dest:
        dest.write(CERT.read_bytes())
        dest.flush()
        os.fsync(dest.fileno())
    return True


def publish(
    site,
    host: str,
    config: bytes,
    *,
    disable: bool,
    https_port: int = 443,
    legacy: bytes | None = None,
) -> None:
    current = None
    if SITE.exists() or SITE.is_symlink():
        current = site.managed(host)
        require(current in (config, legacy), "已有站点内容不匹配，已保留。 Existing site differs.")
    if disable:
        if SITE.exists():
            site.change(host, None)
            if (
                site.NGINX_PIN.is_file()
                and not site.NGINX_PIN.is_symlink()
                and site.NGINX_PIN.read_bytes() == CERT.read_bytes()
            ):
                site.NGINX_PIN.unlink()
        print("网关已停用。 Gateway disabled.")
        return
    if current != config:
        require(
            not listener(https_port),
            f"{https_port} 已占用，保留原配置。 Port {https_port} already occupied.",
        )
    new = ensure_pin(site.NGINX_PIN)
    try:
        site.change(host, config, previous=current)
    finally:
        if (
            new
            and not SITE.exists()
            and site.NGINX_PIN.is_file()
            and site.NGINX_PIN.read_bytes() == CERT.read_bytes()
        ):
            site.NGINX_PIN.unlink()


def serve(action: str, cfg: dict, site) -> None:
    host, chain, key = discover()
    require(
        hashlib.sha256(host.encode("ascii")).hexdigest() == cfg.get("host_hash"),
        "入口已变化，拒绝自动启用。 HTTPS endpoint changed.",
    )
    config = site.render(host, chain, key)
    port = cfg.get("https_port", 443)
    address = f"https://{site.authority(host)}/"
    exists = SITE.exists() or SITE.is_symlink()
    if action != "stop":
        require(
            capture(["systemctl", "is-active", "frps"]).strip() == "active", "请检查 frps。 Check frps."
        )
        require(
            exists or not listener(port),
            f"{port} 已占用，保留原配置。 Port {port} already occupied.",
        )
        bound = listener(cfg["port"])
        if action == "check" and not bound:
            print("网关预检通过，等待 NAS 启用转发。 Gateway ready for NAS activation.")
            return
        require(bool(bound), "请先在 NAS 运行同一条命令。 Run the same command on the NAS first.")
        site.probe(host)
        if action == "check":
            print("已核验 NAS 的 TLS 转发。 NAS TLS relay verified.")
            return
        if action == "status":
            require(exists, "尚未启用。 Site not enabled.")
            require(
                listener(port),
                f"{port} 尚未监听，请执行 start。 Port {port} inactive. Run start.",
            )
            site.probe(host, tls=True)
            print(f"网关本机验证通过 · Gateway verified locally   {address}")
            return
    if os.getuid() != 0:
        if action == "start":
            print(f"将启用 · Enabling   {address}", flush=True)
        print("如有提示，仅输入这台网关的 sudo 密码。 Gateway sudo password only.", flush=True)
        os.execvp(
            "sudo", ["sudo", "/usr/bin/python3", "-I", "-B", str(Path(__file__).resolve()), action]
        )
    with Path(__file__).open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Only migrate a byte-for-byte match for the earlier managed 443 site.
        legacy = site.render(host, chain, key, https_port=443) if port != 443 else None
        publish(site, host, config, disable=action == "stop", https_port=port, legacy=legacy)
    if action == "start":
        print(f"网关本机验证通过 · Gateway verified locally   {address}")
        print(f"请核对安全组入方向 TCP {port}。 Check cloud ingress TCP {port}.")


def main(action: str) -> None:
    cfg, site = settings()
    try:
        site.use_tls_relay(cfg["port"], CERT, https_port=cfg.get("https_port", 443))
        serve(action, cfg, site)
    except site.Invalid as exc:
        raise Stop(str(exc)) from None


if __name__ == "__main__":
    os.umask(0o077)
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    if sys.argv[1:] in (["-h"], ["--help"]):
        print(USAGE)
        sys.exit(0)
    if sys.argv[1:] not in ([], ["start"], ["stop"], ["check"], ["status"]):
        sys.exit(USAGE)
    try:
        main(sys.argv[1] if len(sys.argv) > 1 else "start")
    except Stop as exc:
        sys.exit(str(exc))
    except (
        OSError,
        HTTPException,
        ValueError,
        KeyError,
        TypeError,
        KeyboardInterrupt,
        subprocess.SubprocessError,
    ):
        sys.exit("请核对 NAS 转发、证书与 Nginx。 Check the NAS relay, certificates and Nginx.")
