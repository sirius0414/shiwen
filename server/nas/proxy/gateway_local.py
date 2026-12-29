"""Interactive NAS end of the optional gateway bootstrap. Never accept secrets in argv."""

from __future__ import annotations

import getpass
import json
import os
import re
import subprocess
import sys
import warnings
from http.client import HTTPConnection, HTTPException
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 8765
CHANGED = 20


class Stop(Exception):
    pass


def ask(label: str) -> str:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Stop("请使用交互终端。 Interactive terminal required.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(label)


def request(host: str = "", setup: dict | None = None) -> tuple[int, dict]:
    conn = HTTPConnection("127.0.0.1", PORT, timeout=15)
    headers = {"X-Shiwen": "1"}
    if host:
        headers.update({"Host": host, "X-Forwarded-Proto": "https"})
    try:
        if setup is None:
            conn.request("GET", "/api/session", headers=headers)
        else:
            headers["Content-Type"] = "application/json"
            conn.request("POST", "/api/setup", json.dumps(setup).encode("utf-8"), headers)
        response = conn.getresponse()
        body = response.read(4096)
        if response.status == 200:
            value = json.loads(body)
            if (
                not isinstance(value, dict)
                or any(value.get(k) is not False for k in ("demo", "has_demo"))
                or value.get("temporary")
            ):
                raise Stop("服务身份不符。 Unexpected service response.")
            return 200, value
        return response.status, {}
    finally:
        conn.close()


def enroll() -> None:
    code = ask("拾问首次设置码 · Shiwen setup code  ").strip()
    if not 16 <= len(code) <= 256:
        raise Stop("请检查设置码。 Check the setup code.")
    password = ask("新建拾问密码（12–256 个字符） · New Shiwen password (12–256)  ")
    if not 12 <= len(password.strip()) <= len(password) <= 256:
        raise Stop("密码长度不符。 Invalid password length.")
    if ask("重复密码 · Repeat password  ") != password:
        raise Stop("两次密码不一致。 Passwords do not match.")
    status, result = request(setup={"code": code, "password": password})
    if status != 200 or result.get("setup") is not False or result.get("authenticated") is not True:
        raise Stop("设密失败。请核对设置码和服务状态。 Check the setup code and service.")
    print("拾问已设密。下次将跳过此步。 Password set. Setup will be skipped on the next run.")


def deploy(*args: str) -> None:
    result = subprocess.run(["sudo", "./deploy.sh", *args], cwd=HERE, check=False)
    if result.returncode:
        raise Stop("请在 NAS 检查部署状态。 Check deployment status on the NAS.")


def switch(action: str, host: str) -> int:
    if action not in ("enable", "local") or not re.fullmatch(
        r"(?=.{3,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*", host
    ):
        raise Stop("入口参数无效。 Invalid gateway arguments.")
    # Require an installed, healthy managed container before collecting any user input.
    print("正在核对 NAS 服务。可能需要 NAS 的 sudo 密码。 Checking the NAS service.", flush=True)
    deploy("status")
    status, session = request()
    if status != 200:
        if status not in (400, 403):
            raise Stop("服务不可用。 Service unavailable.")
        code, secure = request(host)
        if code != 200 or secure.get("setup") is not False:
            raise Stop("现有反代使用其他域名或不可用，已保留。 Existing proxy mismatch. Preserved.")
        if action == "local":
            deploy("local")
            return CHANGED
        return 0
    if action == "local":
        return 0
    if session.get("setup") is True and session.get("code_required") is True:
        enroll()
    elif session.get("setup") is not False:
        raise Stop("缺少设置码保护。 Setup code protection required.")
    deploy("proxy", host)
    return CHANGED


if __name__ == "__main__":
    os.umask(0o077)
    os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    if len(sys.argv) != 3 or not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("请从网关交互启动。 Start from the gateway terminal.")
    try:
        sys.exit(switch(*sys.argv[1:]))
    except Stop as exc:
        sys.exit(str(exc))
    except (EOFError, KeyboardInterrupt, OSError, ValueError, HTTPException, getpass.GetPassWarning):
        sys.exit("未完成。请检查 NAS 服务状态后重试。 Check service status and retry.")
