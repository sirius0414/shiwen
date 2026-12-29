#!/usr/bin/python3 -I
"""NAS-only gateway link. Reuse native frpc settings without editing its configuration."""

from __future__ import annotations

import fcntl
import getpass
import hashlib
import json
import os
import re
import resource
import runpy
import socket
import stat
import subprocess
import sys
from http.client import HTTPException
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
SETTINGS = ROOT / "link.json"
CERT = ROOT / "origin.crt"
KEY = ROOT / "origin.key"
FRPC_CONFIG = Path("/etc/frp/frpc.toml")
UNIT = "shiwen-relay.service"
ORIGIN = "origin.shiwen.invalid"
NAME = "shiwen-private"
USAGE = """拾问 NAS · Shiwen NAS
  ./start          本机设密并启动转发 · Finish local setup and enable forwarding
  ./start check    只读预检 · Read-only prerequisites
  ./start status   查看状态 · Check status
  ./start stop     停止转发并恢复本机入口 · Stop forwarding and restore local access
仅在提示时输入首次设置码。 Enter the setup code only at the hidden prompt."""


class Stop(Exception):
    pass


def require(ok: bool, message: str) -> None:
    if not ok:
        raise Stop(message)


def query(*args: str) -> str:
    proc = subprocess.run(args, capture_output=True, timeout=10, check=False, stdin=subprocess.DEVNULL)
    require(proc.returncode == 0, "请检查 frpc 与 systemd 用户会话。 Check frpc and the user manager.")
    return proc.stdout.decode("utf-8", "replace").strip()


def binary() -> Path:
    data = query("systemctl", "show", "frpc", "--property=ExecStart", "--value")
    match = re.search(r"(?:^|\s)path=(/[a-zA-Z0-9_./-]+/frpc)(?:\s|;)", data)
    require(bool(match), "找不到现有 frpc 程序。 Existing frpc executable missing.")
    path = Path(match[1]).resolve(strict=True)
    info = path.stat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and not info.st_mode & 0o022
        and os.access(path, os.X_OK),
        "请核实 frpc 权限。 Check frpc ownership.",
    )
    require(
        str(FRPC_CONFIG) in data and FRPC_CONFIG.is_file() and os.access(FRPC_CONFIG, os.R_OK),
        "请检查现有 frpc 配置及读取权限。 Check frpc configuration access.",
    )
    return path


def settings() -> dict:
    cfg = json.loads(SETTINGS.read_bytes())
    require(
        isinstance(cfg, dict)
        and type(cfg.get("port")) is int
        and 1024 <= cfg["port"] <= 65535
        and re.fullmatch(r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", cfg.get("folder", "")) is not None,
        "中转设置不匹配。 Invalid relay settings.",
    )
    require(
        CERT.is_file()
        and not CERT.is_symlink()
        and hashlib.sha256(CERT.read_bytes()).hexdigest() == cfg.get("pin"),
        "源站证书不匹配。 Unexpected origin certificate.",
    )
    info = KEY.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
        "请核对私钥权限。 Check local key permissions.",
    )
    return cfg


def helper(cfg: dict) -> SimpleNamespace:
    path = Path.home() / cfg["folder"] / "gateway_local.py"
    require(
        path.is_file()
        and not path.is_symlink()
        and hashlib.sha256(path.read_bytes()).hexdigest() == cfg.get("helper_hash"),
        "找不到匹配的 NAS 安装。 NAS helper mismatch.",
    )
    return SimpleNamespace(**runpy.run_path(str(path)))


# Only top-level dotted connection directives enter the anonymous file. Existing proxy
# definitions, log paths, admin endpoints and hooks are never copied or reloaded.
COMMON = r"""
/^[ \t]*\[/ {exit}
/^[ \t]*(serverAddr|serverPort|user|tcpMux|authentication_method|loginFailExit)[ \t]*=/ {
    if ($0 !~ /^[ \t]*loginFailExit/) print
    next
}
/^[ \t]*(auth\.(method|token|additionalScopes|tokenSource\.type|tokenSource\.file\.path)|transport\.(protocol|tcpMux|tcpMuxKeepaliveInterval|dialServerTimeout|dialServerKeepalive|heartbeatInterval|heartbeatTimeout|tls\.(enable|disableCustomTLSFirstByte|trustedCaFile|serverName|useSystemCa|certFile|keyFile)))[ \t]*=/ {
    print
    if ($0 ~ /^[ \t]*transport\.tls\.enable[ \t]*=[ \t]*true/) tls=1
    if ($0 ~ /^[ \t]*auth\.(token|tokenSource\.file\.path)[ \t]*=/) auth=1
}
END {if (!tls || !auth) exit 8}
"""


def native_config(fd: int, port: int) -> None:
    result = subprocess.run(
        ["awk", COMMON, str(FRPC_CONFIG)],
        stdout=fd,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        check=False,
        timeout=10,
    )
    require(result.returncode == 0, "不支持现有 frpc 配置。 Unsupported frpc connection settings.")
    payload = f"""
loginFailExit = true
log.to = "console"
log.level = "info"
log.disablePrintColor = true
start = ["{NAME}"]
[[proxies]]
name = "{NAME}"
type = "tcp"
remotePort = {port}
[proxies.plugin]
type = "https2http"
localAddr = "127.0.0.1:8765"
crtPath = {json.dumps(str(CERT), ensure_ascii=False)}
keyPath = {json.dumps(str(KEY), ensure_ascii=False)}
enableHTTP2 = false
""".encode()
    require(os.write(fd, payload) == len(payload), "生成转发配置失败。 Relay configuration failed.")
    os.lseek(fd, 0, 0)


def notify_ready() -> None:
    destination = os.environ.get("NOTIFY_SOCKET")
    if destination:
        if destination.startswith("@"):
            destination = "\0" + destination[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(destination)
            sock.sendall(b"READY=1")


def worker(executable: Path, port: int, *, verify: bool = False) -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    fd = os.memfd_create("shiwen-relay", os.MFD_CLOEXEC)
    try:
        native_config(fd, port)
        args = [str(executable), *(["verify"] if verify else []), "-c", f"/proc/self/fd/{fd}"]
        # Keep all native diagnostics (including configuration errors) off the console and journal.
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            pass_fds=(fd,),
            env={k: v for k, v in os.environ.items() if k != "NOTIFY_SOCKET"},
        )
    finally:
        os.close(fd)
    with process:
        ready = False
        for line in process.stdout:
            if not verify and not ready and b"start proxy success" in line and NAME.encode() in line:
                ready = True
                notify_ready()
            if not verify and not ready and (b"start proxy error" in line or b"start error" in line):
                process.terminate()
                break
        ok = process.wait() == 0
    require(
        verify and ok,
        "中转未启动，请检查端口、连接和 frp 版本。 Relay unavailable. Check port, link and frp version.",
    )


def unit() -> str:
    relative = ROOT.relative_to(Path.home()).as_posix()
    require(re.fullmatch(r"[A-Za-z0-9_./-]+", relative) is not None, "路径不受支持。 Unsupported path.")
    return f"""# Managed by Shiwen frp link v1
[Unit]
Description=Shiwen private HTTPS upstream
StartLimitIntervalSec=0

[Service]
Type=notify
NotifyAccess=main
TimeoutStartSec=35
ExecStart=/usr/bin/python3 -I -B "%h/{relative}/frp_origin.py" worker
Restart=on-failure
RestartSec=15
UMask=0077
NoNewPrivileges=yes
LimitCORE=0
StandardOutput=null
StandardError=null

[Install]
WantedBy=default.target
"""


def manager(*args: str) -> bool:
    result = subprocess.run(
        ["systemctl", "--user", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=52,
        check=False,
    )
    return result.returncode == 0


def service_file() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "systemd/user" / UNIT


def own_unit(path: Path) -> bool:
    present = path.exists() or path.is_symlink()
    if present:
        require(
            not path.is_symlink() and path.is_file() and path.read_text() == unit(),
            "已存在不同的同名服务。 A different unit already exists.",
        )
    else:
        require(not manager("cat", UNIT), "已存在同名服务。 Unit name occupied.")
    return present


def install(path: Path, present: bool) -> None:
    if not present:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as file:
            file.write(unit())
    require(
        manager("daemon-reload") and manager("enable", "--now", UNIT) and manager("is-active", UNIT),
        "转发未就绪。请检查 frp 中转端口。 Relay not ready. Check frp availability.",
    )


def stop() -> None:
    require(
        manager("disable", "--now", UNIT) and not manager("is-active", UNIT),
        "转发尚未停止。 Relay still running.",
    )


def main(action: str) -> None:
    require(os.getuid() != 0, "请以 NAS 普通账户运行，不要加 sudo。 Run as the NAS user without sudo.")
    cfg = settings()
    if action == "worker":
        require(
            bool(os.environ.get("NOTIFY_SOCKET")), "仅供用户服务使用。 Run by the user manager only."
        )
        worker(binary(), cfg["port"])
        return
    local = helper(cfg)
    require(
        manager("show", "--property=Version"),
        "当前终端没有 systemd 用户会话。 User manager unavailable.",
    )
    path = service_file()
    present = own_unit(path)
    running = present and manager("is-active", UNIT)
    try:
        if action == "stop":
            if present:
                stop()
            local.switch("local", ORIGIN)
            print("已恢复本机访问。 Local access restored.")
            return
        executable = binary()
        require(
            query(str(executable), "-v").startswith("0.68."), "请核对 frpc 版本。 Expected frpc 0.68.x."
        )
        require(
            query("systemctl", "is-active", "frpc") == "active",
            "原 frpc 服务未运行。 Existing frpc not active.",
        )
        if action == "check":
            print("NAS 文件、服务和权限预检通过。尚未启用。 NAS prerequisites passed. No changes made.")
            return
        if action == "status" or running:
            require(running and local.request(ORIGIN)[0] == 200, "转发未就绪。 Relay not ready.")
        else:
            # Verify the isolated client settings before changing the library's access mode.
            worker(executable, cfg["port"], verify=True)
            changed = local.switch("enable", ORIGIN) == local.CHANGED
            try:
                install(path, present)
            except BaseException:
                try:
                    if own_unit(path) and (manager("is-active", UNIT) or manager("is-enabled", UNIT)):
                        stop()
                finally:
                    if changed:
                        local.switch("local", ORIGIN)
                raise
        print(
            "NAS 已就绪。请在 Aliyun 运行同一条命令。 NAS ready. Run the same command on the gateway."
        )
    except local.Stop as error:
        raise Stop(str(error)) from None


if __name__ == "__main__":
    os.umask(0o077)
    os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    if sys.argv[1:] in (["-h"], ["--help"]):
        print(USAGE)
        sys.exit(0)
    if sys.argv[1:] not in ([], ["check"], ["status"], ["stop"], ["worker"]):
        sys.exit(USAGE)
    try:
        action = sys.argv[1] if len(sys.argv) > 1 else "start"
        if action in ("start", "stop"):
            require(
                sys.stdin.isatty() and sys.stdout.isatty(),
                "请使用交互终端。 Interactive terminal required.",
            )
        with Path(__file__).open("rb") as lock:
            if action != "worker":
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            main(action)
    except Stop as exc:
        sys.exit(str(exc))
    except (
        OSError,
        subprocess.SubprocessError,
        KeyError,
        ValueError,
        HTTPException,
        TypeError,
        EOFError,
        KeyboardInterrupt,
        getpass.GetPassWarning,
    ):
        sys.exit("操作中止，请检查 NAS 服务和用户会话。 Check the NAS service and user session.")
