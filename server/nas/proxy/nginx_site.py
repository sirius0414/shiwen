#!/usr/bin/env python3
"""Optional TLS endpoint. Never edits the main Nginx, FRP or SSH configuration."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path

SITE = Path("/etc/nginx/conf.d/shiwen.conf")
NGINX = ["/usr/sbin/nginx"]
RELOAD = ["/usr/bin/systemctl", "reload", "nginx"]
LOOPBACK = "127.0.0.1"
PORT = 18765
HTTPS_PORT = 443
ORIGIN_NAME = "origin.shiwen.invalid"
ORIGIN_CERT: Path | None = None
NGINX_PIN = SITE.with_name("shiwen-origin.pem")
USAGE = """阿里云或其他 Nginx 主机 · On the Nginx gateway
  python3 -I nginx_site.py check DOMAIN                  校验隧道 · Verify tunnel
  python3 -I nginx_site.py show DOMAIN CHAIN KEY         预览配置 · Preview
  sudo python3 -I nginx_site.py install DOMAIN CHAIN KEY 启用 HTTPS · Enable HTTPS
  python3 -I nginx_site.py verify DOMAIN                 验证 HTTPS · Verify HTTPS
  sudo python3 -I nginx_site.py disable DOMAIN           停用站点 · Disable this site
"""


class Invalid(Exception):
    pass


def require(test: bool, message: str) -> None:
    if not test:
        raise Invalid(message)


def domain(value: str) -> str:
    labels = value.split(".")
    if labels[-1].isdigit():
        try:
            ip = ipaddress.IPv4Address(value)
        except ValueError as exc:
            raise Invalid("IPv4 地址无效。 Invalid IPv4 address.") from exc
        require(
            not (
                ip.is_loopback
                or ip.is_link_local
                or ip.is_reserved
                or ip.is_multicast
                or ip.is_unspecified
                or value.startswith("0.")
            )
            and str(ip) == value,
            "需要带有效证书的单播 IPv4。 A unicast IPv4 address with a valid certificate is required.",
        )
        return value
    require(
        len(value) <= 253
        and len(labels) > 1
        and not labels[-1].isdigit()
        and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels),
        "请使用小写域名。 Use a lowercase DNS name.",
    )
    return value


def upstream(host: str) -> str:
    # The packaged NAS accepts DNS hostnames only. The alias never leaves the private link.
    domain(host)
    if ORIGIN_CERT is not None:
        return ORIGIN_NAME
    if host.split(".")[-1].isdigit():
        return "ip-" + hashlib.sha256(host.encode("ascii")).hexdigest()[:16] + ".shiwen.invalid"
    return host


def check_https_port(port: int, relay: int) -> None:
    require(
        type(port) is int and (port == 443 or 1024 <= port <= 65535) and port != relay,
        "HTTPS 端口无效或与中转冲突。 Invalid or conflicting HTTPS port.",
    )


def use_tls_relay(port: int, certificate: Path, *, https_port: int = 443) -> None:
    global PORT, ORIGIN_CERT, HTTPS_PORT
    require(type(port) is int and 1024 <= port <= 65535, "中转端口无效。 Invalid relay port.")
    check_https_port(https_port, port)
    PORT, ORIGIN_CERT, HTTPS_PORT = port, certificate, https_port


def authority(host: str) -> str:
    return host if HTTPS_PORT == 443 else f"{host}:{HTTPS_PORT}"


def ip_maps(host: str, target: str, port: int) -> str:
    # IP clients normally omit SNI. Require the exact external Host and validate Origin
    # before translating either header. Preserve requests without an Origin (device clients).
    names = [f"{host}:{port}"]
    if port == 443:
        names.insert(0, host)
    hosts = "\n".join(f'    "{name}" 1;' for name in names)
    origins = "\n".join(f'    "https://{name}" "https://{target}";' for name in names)
    return f"""map $ssl_server_name $shiwen_sni_ok {{
    default 0;
    "" 1;
    "{host}" 1;
}}
map $http_host $shiwen_host_ok {{
    default 0;
{hosts}
}}
map $http_origin $shiwen_origin {{
    default rejected;
    "" "";
{origins}
}}
"""


def cert_path(value: str) -> str:
    path = Path(value)
    require(
        path.is_absolute()
        and ".." not in path.parts
        and re.fullmatch(r"/[a-zA-Z0-9./_-]+", value) is not None,
        "证书或密钥路径无效。 Invalid certificate or key path.",
    )
    return value


def render(host: str, chain: str, key: str, *, https_port: int | None = None) -> bytes:
    port = HTTPS_PORT if https_port is None else https_port
    check_https_port(port, PORT)
    require(port == 443 or ORIGIN_CERT is not None, "自定义端口需要 TLS 转发。 TLS relay required.")
    target = upstream(host)
    cert_path(chain)
    cert_path(key)
    maps = origin = ""
    guard = f"if ($ssl_server_name != {host}) {{ return 421; }}"
    if target != host:
        maps = ip_maps(host, target, port)
        guard = """if ($shiwen_sni_ok = 0) { return 421; }
    if ($shiwen_host_ok = 0) { return 421; }
    if ($shiwen_origin = rejected) { return 403; }"""
        origin = "proxy_set_header Origin $shiwen_origin;\n        "
    backend = f"http://127.0.0.1:{PORT};"
    if ORIGIN_CERT is not None:
        if not host.split(".")[-1].isdigit():
            guard += f"\n    if ($ssl_server_name != {host}) {{ return 421; }}"
        backend = f"""https://127.0.0.1:{PORT};
        proxy_ssl_server_name on;
        proxy_ssl_name {ORIGIN_NAME};
        proxy_ssl_verify on;
        proxy_ssl_trusted_certificate {NGINX_PIN};
        proxy_ssl_protocols TLSv1.2 TLSv1.3;"""
    body = f"""{maps}server {{
    listen {port} ssl;
    server_name {host};
    ssl_certificate {chain};
    ssl_certificate_key {key};
    ssl_protocols TLSv1.2 TLSv1.3;
    if ($host != {host}) {{ return 421; }}
    {guard}

    access_log off;
    error_log /dev/null crit;
    client_max_body_size 8m;
    location / {{
        proxy_pass {backend}
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host {target};
        {origin}proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For "";
        proxy_set_header X-Forwarded-Host "";
        proxy_set_header X-Real-IP "";
        proxy_set_header Forwarded "";
        proxy_request_buffering off;
        proxy_buffering off;
        proxy_cache off;
        proxy_connect_timeout 5s;
        proxy_read_timeout 90s;
    }}
}}
""".encode("ascii")
    return marker(host, body) + body


def marker(host: str, body: bytes) -> bytes:
    return f"# shiwen-site-v1 {host} {hashlib.sha256(body).hexdigest()}\n".encode("ascii")


def command(args: list[str], *, syntax: bool = False) -> str:
    result = subprocess.run(
        args, stdin=subprocess.DEVNULL, capture_output=True, timeout=25, check=False
    )
    require(
        result.returncode == 0, "系统命令失败，未输出配置。 System command failed. Output withheld."
    )
    if syntax:
        require(
            b"conflicting server name" not in result.stderr.lower(),
            "发现 Nginx 域名冲突。 Conflicting Nginx virtual host.",
        )
    return result.stdout.decode("utf-8", "replace")


def listener() -> None:
    rows = command(["ss", "-H", "-ltn", f"sport = :{PORT}"]).strip().splitlines()
    require(
        len(rows) == 1 and rows[0].split()[3:4] == [f"{LOOPBACK}:{PORT}"],
        "中转端口须仅监听本机。 Expected one loopback-only relay.",
    )


class LocalTLS(HTTPSConnection):
    """Use the actual hostname for certificate checks without contacting public DNS."""

    def connect(self) -> None:
        raw = socket.create_connection((LOOPBACK, HTTPS_PORT), timeout=4)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)


class RelayTLS(HTTPSConnection):
    """Trust the provisioned certificate only, even if a different relay occupies this port."""

    def connect(self) -> None:
        if ORIGIN_CERT is None:
            raise Invalid("缺少源站证书。 Missing origin certificate.")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=str(ORIGIN_CERT))
        raw = socket.create_connection((LOOPBACK, PORT), timeout=4)
        self.sock = ctx.wrap_socket(raw, server_hostname=ORIGIN_NAME)


def request(
    host: str, path: str, tls: bool, forwarded: bool = True, *, origin: str = ""
) -> tuple[int, bytes]:
    if tls:
        client = LocalTLS(host, timeout=4)
    elif ORIGIN_CERT is not None:
        client = RelayTLS(ORIGIN_NAME, timeout=4)
    else:
        client = HTTPConnection(LOOPBACK, PORT, timeout=4)
    headers = {"Host": authority(host) if tls else upstream(host), "X-Shiwen": "1"}
    if origin:
        headers["Origin"] = origin
    if not tls and forwarded:
        headers["X-Forwarded-Proto"] = "https"
    try:
        client.request("GET", path, headers=headers)
        resp = client.getresponse()
        return resp.status, resp.read(4096)
    finally:
        client.close()


def probe(host: str, *, tls: bool = False) -> None:
    listener()
    # The frp https2http plugin terminates TLS and supplies X-Forwarded-Proto itself.
    if not tls and ORIGIN_CERT is None:
        require(
            request(host, "/health", False, False)[0] == 403,
            "请先开启 NAS 的反代模式。 Enable proxy mode on the NAS first.",
        )
    code, body = request(host, "/health", tls)
    require(code == 200 and json.loads(body) == {"status": "ok"}, "上游未就绪。 Upstream unavailable.")
    if tls and upstream(host) != host:
        require(
            request(host, "/api/session", True, origin="https://other.invalid")[0] == 403,
            "来源校验失败。 Origin validation failed.",
        )
    if tls and HTTPS_PORT != 443:
        require(
            request(host, "/api/session", True, origin="https://" + host)[0] == 403,
            "来源端口校验失败。 Origin port validation failed.",
        )
    code, body = request(host, "/api/session", tls, origin="https://" + authority(host) if tls else "")
    status = json.loads(body) if code == 200 else None
    require(
        isinstance(status, dict)
        and not status.get("temporary")
        and all(status.get(k) is False for k in ("setup", "demo", "has_demo", "authenticated")),
        "请先在本机设置密码。 A password-protected non-demo library is required.",
    )


def put(content: bytes, *, replacing: tuple[str, bytes] | None = None) -> None:
    with tempfile.TemporaryDirectory(dir=SITE.parent, prefix=".shiwen-") as directory:
        staged = Path(directory) / "site"
        with staged.open("xb") as tmp:
            staged.chmod(0o600)
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        if replacing is None:
            os.link(staged, SITE)  # No replacement, including dangling symlinks.
        else:
            host, expected = replacing
            require(managed(host) == expected, "配置已更改。 Site modified.")
            os.replace(staged, SITE)


def managed(host: str) -> bytes:
    require(
        SITE.is_file() and not SITE.is_symlink() and SITE.stat().st_size <= 8192,
        "找不到受管配置。 Managed site not found.",
    )
    content = SITE.read_bytes()
    _, _, body = content.partition(b"\n")
    require(content == marker(host, body) + body, "配置已更改，已停止。 Site modified. Stopping.")
    return content


def reload_site() -> None:
    command([*NGINX, "-t"], syntax=True)
    command(RELOAD)


def wait_tls(host: str) -> None:
    for _ in range(10):
        try:
            probe(host, tls=True)
            return
        except (Invalid, OSError, HTTPException, ValueError):
            time.sleep(0.4)
    raise Invalid("HTTPS 验证失败。 HTTPS verification failed.")


def replace_site(host: str, before: bytes | None, after: bytes | None) -> None:
    if after is None:
        require(managed(host) == before, "配置已更改。 Site modified.")
        SITE.unlink()
    else:
        put(after, replacing=(host, before) if before is not None else None)


def change(host: str, config: bytes | None, *, previous: bytes | None = None) -> None:
    before = managed(host) if SITE.exists() or SITE.is_symlink() else None
    if config is not None:
        probe(host)
        if before == config:
            probe(host, tls=True)
            return
        require(before == previous, "请先检查现有配置。 Existing site differs.")
    else:
        require(before is not None, "找不到受管配置。 Managed site not found.")
    command([*NGINX, "-t"], syntax=True)
    replace_site(host, before, config)
    try:
        reload_site()
        if config is not None:
            wait_tls(host)
    except BaseException:  # noqa: BLE001 - restore even after an interrupt, never expose config
        try:
            replace_site(host, config, before)
            reload_site()
        except BaseException as rollback:
            raise Invalid("恢复未完成，请检查 Nginx。 Rollback incomplete. Check Nginx.") from rollback
        raise Invalid("操作失败，已恢复原配置。 Failed. Previous configuration restored.") from None


def main(args: list[str]) -> None:
    if args in ([], ["-h"], ["--help"]):
        print(USAGE)
        return
    if len(args) < 2:
        raise Invalid(USAGE)
    action, name, *paths = args
    host = domain(name)
    if action == "show" and len(paths) == 2:
        print(render(host, *paths).decode("ascii"), end="")
        return
    if action in ("check", "verify") and not paths:
        probe(host, tls=action == "verify")
    elif (action == "install" and len(paths) == 2) or (action == "disable" and not paths):
        require(os.geteuid() == 0, "修改站点需要管理员权限。 Administrator privileges required.")
        change(host, render(host, *paths) if action == "install" else None)
    else:
        raise Invalid(USAGE)
    print("检查通过。 Checks passed.")


if __name__ == "__main__":
    os.umask(0o077)
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    try:
        main(sys.argv[1:])
    except Invalid as exc:
        sys.exit(str(exc))
    except (ValueError, OSError, HTTPException, subprocess.SubprocessError):
        sys.exit("操作失败，请检查隧道、证书与 Nginx。 Check the tunnel, TLS certificate and Nginx.")
