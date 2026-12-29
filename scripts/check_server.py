"""Exercise an installed server using temporary storage, loopback TLS and synthetic data."""

from __future__ import annotations

import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def _environment(folder: Path) -> dict[str, str]:
    env = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT")
        if key in os.environ
    }
    for key in (
        "HOME",
        "USERPROFILE",
        "CFFIXED_USER_HOME",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LOCALAPPDATA",
        "APPDATA",
    ):
        env[key] = str(folder)
    env["PATH"] = str(Path(sys.executable).parent)
    return env


def _issuer(folder: Path) -> ssl.SSLContext:
    key = ec.generate_private_key(ec.SECP256R1())
    locality = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(locality)
        .issuer_name(locality)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    public = cert.public_bytes(serialization.Encoding.PEM)
    (folder / "server.pem").write_bytes(public)
    (folder / "server.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return ssl.create_default_context(cadata=public.decode("ascii"))


def _command(*args: str, launcher: tuple[str, ...] = ()) -> list[str]:
    if launcher:
        return [*launcher, *args]
    if getattr(sys, "frozen", False) or (
        sys.platform == "win32" and Path(sys.executable).name.casefold() == "shiwen.exe"
    ):
        return [sys.executable, *args]
    return [sys.executable, "-I", "-m", "shiwen", *args]


@contextmanager
def start(folder: Path, context: ssl.SSLContext | None = None, *, launcher: tuple[str, ...] = ()):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    args = ["demo"]
    if context:
        args = [
            "serve",
            "--db",
            "example.db",
            "--public-host",
            "localhost",
            "--cert",
            "server.pem",
            "--key",
            "server.key",
            "--setup-file",
            "initial",
        ]
    args.extend(("--port", str(port)))
    process = subprocess.Popen(
        _command(*args, launcher=launcher),
        cwd=folder,
        env=_environment(folder),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"{'https' if context else 'http'}://localhost:{port}"
    try:
        with httpx.Client(
            base_url=url, verify=context or True, trust_env=False, timeout=10, headers={"X-Shiwen": "1"}
        ) as client:
            deadline = time.monotonic() + 30
            while True:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("Server did not start")
                try:
                    reply = client.get("/health")
                except httpx.ConnectError:
                    time.sleep(0.1)
                    continue
                if reply.status_code != 200:
                    raise RuntimeError("Health check failed")
                break
            yield client
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def _web(client: httpx.Client, prefix: str):
    response = client.get(prefix)
    assert response.status_code == 200
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assets = re.findall(r'(?:src|href)="\./(assets/[A-Za-z0-9._-]+)"', response.text)
    assert {"css", "js"} <= {item.rsplit(".", 1)[-1] for item in assets}
    for name in [*assets, "mark.svg", "licenses.md"]:
        result = client.get(prefix + name)
        assert result.status_code == 200 and result.content


def _demo(folder: Path, launcher: tuple[str, ...] = ()) -> None:
    with start(folder, launcher=launcher) as client:
        _web(client, "/demo/")
        assert client.get("/api/session").json()["temporary"]
        assert client.get("/demo/api/session").json()["demo"]
        assert client.get("/demo/api/wiki").json()["topics"]
        assert client.get("/demo/api/today").json()["reviews"]
        assert (
            client.post("/api/setup", json={"password": secrets.token_urlsafe(20)}).status_code == 403
        )


def _library(folder: Path, launcher: tuple[str, ...] = ()) -> None:
    context = _issuer(folder)
    code, password = secrets.token_urlsafe(22), secrets.token_urlsafe(22)
    (folder / "initial").write_text(code, encoding="ascii")
    init = _command("init", "--db", "example.db", launcher=launcher)
    for result in (0, 2):
        command = subprocess.run(
            init,
            check=False,
            cwd=folder,
            env=_environment(folder),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        assert command.returncode == result
    with start(folder, context, launcher=launcher) as client:
        # A second process must fail before it can start a pipeline or bind a new port.
        blocked = subprocess.run(
            _command(
                "serve", "--db", "example.db", "--port", str(client.base_url.port), launcher=launcher
            ),
            cwd=folder,
            env=_environment(folder),
            check=False,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        assert blocked.returncode == 2 and b"already in use" in blocked.stderr
        _web(client, "/")
        assert client.get("/api/settings").status_code == 401
        assert client.get("/api/session").json()["code_required"]
        assert client.post("/api/setup", json={"password": password}).status_code == 403
        login = client.post("/api/setup", json={"code": code, "password": password})
        assert login.status_code == 200
        cookie = login.headers["set-cookie"].lower()
        assert "secure" in cookie and "httponly" in cookie and "samesite=strict" in cookie
        now = client.get("/api/settings").json()["server_time"]
        sid = client.post(
            "/api/scopes",
            json={
                "kind": "codex",
                "account": "Study",
                "workspace": "Solo",
                "project": "Notebook",
                "label": "Notes",
                "first_at": now - 2 * 86400,
                "retention": "body",
                "personal": True,
            },
        ).json()["id"]
        shared = {"personal": True, "thread_id": "glass"}
        batch = {
            "batch_id": "page",
            "scope_id": sid,
            "revision": 1,
            "status": "success",
            "start": now - 2 * 86400,
            "stop": now,
            "messages": [
                {
                    **shared,
                    "message_id": "q",
                    "role": "user",
                    "sent_at": now - 90000,
                    "text": "Why does a prism separate colors?",
                },
                {
                    **shared,
                    "message_id": "a",
                    "parent_id": "q",
                    "role": "assistant",
                    "sent_at": now - 89999,
                    "text": "A prism bends different wavelengths by different amounts because its refractive index varies with wavelength.",
                },
            ],
        }
        for name in ("First", "Second"):
            offer = client.post(
                "/api/devices", json={"label": name, "scope_ids": [sid], "permissions": ["sync"]}
            ).json()
            pairing = client.post("/api/device/pair", json={"code": offer["code"]}).json()
            with httpx.Client(
                base_url=client.base_url,
                verify=context,
                trust_env=False,
                headers={"X-Shiwen": "1", "Authorization": "Bearer " + pairing["token"]},
            ) as device:
                assert device.get("/api/settings").status_code == 401
                first = device.post("/api/device/ingest", json=batch).json()
                assert first["accepted" if name == "First" else "duplicates"] == 2
                assert first == device.post("/api/device/ingest", json=batch).json()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if client.get("/api/wiki").json()["topics"]:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("Knowledge was not indexed")
        assert client.post("/api/questions", json={"query": "prism"}).json()["total"] == 1
        [attempt] = client.get("/api/today").json()["reviews"]
        assert not attempt["answer"]
        path = "/api/review/" + attempt["id"]
        answer = client.post(path, json={"action": "reveal", "version": attempt["version"]}).json()
        assert "wavelength" in answer["answer"]
        mark = {"action": "independent", "version": answer["version"]}
        assert client.post(path, json=mark).json()["grade"] == "independent"
        assert client.post(path, json=mark).json()["grade"] == "independent"
    (folder / "initial").unlink()
    with start(folder, context, launcher=launcher) as restarted:
        assert not restarted.get("/api/session").json()["setup"]
        assert restarted.post("/api/login", json={"password": password}).status_code == 200
        [saved] = restarted.get("/api/today").json()["reviews"]
        assert saved["grade"] == "independent" and saved["id"] == attempt["id"]
        assert restarted.get("/api/wiki").json()["topics"]


def _catalog(folder: Path, launcher: tuple[str, ...]) -> None:
    file = folder / "routes.json"
    catalog = '{"routes":[{"id":"study","kind":"plan","model":"example","operations":["generate"]}]}'
    for raw, status in ((catalog, 0), ('{"routes":[]}', 1)):
        file.write_text(raw, encoding="utf-8")
        result = subprocess.run(
            _command("gateway", "--config", file.name, "--lang", "en", "check", launcher=launcher),
            cwd=folder,
            env=_environment(folder),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == status
        assert (b"catalog is valid" in result.stdout) == (status == 0)
        assert file.read_text(encoding="utf-8") == raw


def main(launcher: tuple[str, ...] = ()) -> None:
    if not __debug__:
        raise SystemExit("请开启断言。 Enable assertions.")
    with tempfile.TemporaryDirectory(prefix="shiwen-check-") as root:
        _catalog(Path(root), launcher)
        _demo(Path(root), launcher)
        _library(Path(root), launcher)
    print("已验证网页、临时样例、HTTPS、同步、知识、复习和重启恢复。")
    print("Web, demo, HTTPS, sync, knowledge, practice and restart checks passed.")


if __name__ == "__main__":
    main()
