"""In-process service contracts. No host accounts, network, or local clients."""

from __future__ import annotations

import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shiwen import auth, db
from shiwen.__main__ import main
from shiwen.api import create_app

HEADERS = {"X-Shiwen": "1"}
NOW = 1_810_000_000


@contextmanager
def browser(path, **options):
    app = create_app(path, worker=False, clock=lambda: NOW, **options)
    with TestClient(app, headers=HEADERS) as client:
        yield client


def password():
    return secrets.token_urlsafe(20)


def test_browser_session_and_logout(tmp_path):
    file = tmp_path / "web.sqlite3"
    setup = password()
    credential = password()
    with browser(file, setup_code=setup) as client:
        info = client.get("/api/session").json()
        assert info["setup"] and info["code_required"] and not info["authenticated"]
        assert client.get("/api/settings").status_code == 401
        assert client.post("/api/setup", json={"password": credential}).status_code == 403
        assert client.post("/api/setup", json={"code": setup, "password": " " * 20}).status_code == 400
        ok = client.post("/api/setup", json={"code": setup, "password": credential})
        assert ok.is_success and ok.json()["authenticated"]
        cookie = ok.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api" in cookie
        assert (
            client.post("/api/setup", json={"code": setup, "password": password()}).status_code == 409
        )
        assert client.post("/api/device/plan", json={}).status_code == 401
        token = client.cookies[auth.COOKIE]
        assert client.post("/api/logout", json={}).is_success
        assert (
            client.get("/api/settings", headers={"cookie": f"{auth.COOKIE}={token}"}).status_code == 401
        )
        assert client.post("/api/login", json={"password": password()}).status_code == 401
        assert client.post("/api/login", json={"password": credential}).json()["authenticated"]
    with browser(file) as client:
        assert not client.get("/api/session").json()["setup"]
        assert client.post("/api/login", json={"password": credential}).is_success
    with sqlite3.connect(file) as conn:
        values = [
            r[0]
            for r in conn.execute("SELECT value FROM local_config UNION SELECT digest FROM sessions")
        ]
        assert all(all(secret not in item for item in values) for secret in (token, credential, setup))


def test_code_expiry_and_session_lifetime(tmp_path):
    timestamp = [NOW]
    app = create_app(tmp_path / "session.db", worker=False, clock=lambda: timestamp[0])
    with TestClient(app, headers=HEADERS) as client:
        assert client.post("/api/setup", json={"password": password()}).is_success
        timestamp[0] += auth.EXPIRY - 1
        assert client.get("/api/settings").is_success
        timestamp[0] += 1
        assert client.get("/api/settings").status_code == 401


def test_http_boundaries_and_error_minimization(tmp_path):
    with browser(tmp_path / "app.db") as client:
        assert client.get("/api/session", headers={"X-Shiwen": "0"}).status_code == 403
        assert client.get("/api/session", headers={"sec-fetch-site": "cross-site"}).status_code == 403
        assert client.get("/api/session", headers={"origin": "null"}).status_code == 403
        assert (
            client.get("/api/session", headers={"origin": "https://other.invalid"}).status_code == 403
        )
        assert client.get("/api/session", headers={"host": "other.invalid"}).status_code == 400
        assert client.post("/api/login", data={"password": password()}).status_code == 415
        large = iter([b" " * (auth.MAX_BODY // 2), b" " * (auth.MAX_BODY // 2), b"x"])
        assert (
            client.post(
                "/api/login", content=large, headers={"content-type": "application/json"}
            ).status_code
            == 413
        )
        credential = password()
        bad = client.post("/api/login", json={"unexpected": credential})
        assert bad.status_code == 422 and credential not in bad.text
        res = client.get("/api/session")
        assert res.headers["cache-control"] == "no-store"
        assert "frame-ancestors 'none'" in res.headers["content-security-policy"]
        assert not res.headers.get("access-control-allow-origin")
        assert client.get("/openapi.json").status_code == 404


def test_https_only_and_bruteforce_limits(tmp_path):
    app = create_app(tmp_path / "temp.db", worker=False, require_https=True)
    with TestClient(app, headers=HEADERS) as client:
        assert client.get("/api/session").status_code == 403
        assert client.get("/").status_code == 403
    with TestClient(app, headers=HEADERS, base_url="https://testserver") as client:
        ok = client.post("/api/setup", json={"password": password()})
        assert ok.status_code == 200 and "secure" in ok.headers["set-cookie"].lower()
        for _ in range(8):
            assert client.post("/api/device/pair", json={"code": password()}).status_code == 403
        assert client.post("/api/device/pair", json={"code": password()}).status_code == 429


def test_sample_cannot_configure_real_accounts_or_contaminate_owner(tmp_path):
    path = tmp_path / "owner.sqlite3"
    with browser(path, demo=True) as client:
        info = client.get("/demo/api/session").json()
        assert info["authenticated"] and info["demo"]
        assert client.get("/api/settings").status_code == 401
        assert client.get("/demo/api/today").json()["reviews"]
        assert client.get("/demo/api/wiki").json()["topics"]
        assert client.post("/demo/api/setup", json={"password": password()}).status_code == 403
        assert client.put("/demo/api/models", json={"expected_revision": 0}).status_code in {403, 422}
        assert client.post("/api/setup", json={"password": password()}).is_success
        assert not client.post("/api/questions", json={}).json()["total"]
        assert not client.get("/api/settings").json()["scopes"]
        assert not client.get("/api/today").json()["reviews"]
        assert not client.get("/api/wiki").json()["topics"]
    with browser(path) as client:
        assert client.get("/demo/api/session").status_code == 404
        assert not client.get("/api/session").json()["has_demo"]


def test_serve_does_not_initialize_missing_or_empty_libraries(tmp_path):
    path = tmp_path / "unavailable" / "library.db"
    assert main(["serve", "--db", str(path)]) == 2
    assert not path.parent.exists()
    assert main(["init", "--db", str(path)]) == 0
    assert main(["init", "--db", str(path)]) == 2
    assert main(["serve", "--db", str(path), "--host", "0.0.0.0"]) == 2
    empty = tmp_path / "blank.db"
    empty.touch()
    assert main(["serve", "--db", str(empty)]) == 2
    assert not empty.stat().st_size


def test_running_instance_rejects_replaced_files(tmp_path):
    path = tmp_path / "store.db"
    with browser(path) as client:
        assert client.get("/health").is_success
        path.rename(tmp_path / "first.db")
        assert client.get("/health").status_code == 503
        db.Database(path).initialize()
        assert client.get("/health").status_code == 503


@pytest.mark.parametrize("version", [0, 1, db.SCHEMA_VERSION + 1])
def test_unknown_or_future_file_is_unchanged(tmp_path, version):
    path = tmp_path / "unrelated.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE unrelated(value INTEGER)")
        conn.execute(f"PRAGMA user_version={version}")
    original = path.read_bytes()
    with pytest.raises(db.Problem):
        db.Database(path).initialize()
    assert path.read_bytes() == original


def test_legacy_migration_is_idempotent_and_keeps_content(tmp_path):
    path = Path(tmp_path) / "v1.db"
    store = db.Database(path)
    store.initialize()
    with store.session(write=True) as conn:
        conn.execute("PRAGMA user_version=1")
        conn.execute("PRAGMA application_id=0")
        conn.execute("ALTER TABLE relations DROP COLUMN boundary")
        db.put(conn, "prefs", {"locale": "zh-CN"})
    for _ in range(2):
        store.initialize(create=False)
        with store.session() as conn:
            assert db.val(conn, "PRAGMA user_version") == db.SCHEMA_VERSION
            assert db.val(conn, "PRAGMA application_id") == db.APPLICATION_ID
            assert db.val(conn, "PRAGMA integrity_check") == "ok"
            assert db.prefs(conn).locale == "zh-CN"
            assert [r[1] for r in conn.execute("PRAGMA table_info(relations)")].count("boundary") == 1


def test_browser_owner_can_rotate_password_and_other_sessions(tmp_path):
    path = tmp_path / "browser.db"
    app = create_app(path, worker=False, clock=lambda: NOW)
    old, new = password(), password()
    with TestClient(app, headers=HEADERS) as current, TestClient(app, headers=HEADERS) as other:
        change = "/api/account/password"
        revoke = "/api/account/logout-others"
        assert current.post(revoke, json={"password": old}).status_code == 401
        assert current.post("/api/setup", json={"password": old}).is_success
        assert other.post("/api/login", json={"password": old}).is_success
        assert current.get("/api/settings").json()["browser_sessions"] == 2
        assert other.post(revoke, json={"password": password()}).status_code == 403
        assert current.post(change, json={"password": old, "new_password": old}).status_code == 400
        first = current.cookies[auth.COOKIE]
        assert current.post(revoke, json={"password": old}).json() == {"revoked": 1}
        assert current.cookies[auth.COOKIE] != first
        assert current.get("/api/settings").json()["browser_sessions"] == 1
        assert other.get("/api/settings").status_code == 401
        assert other.post("/api/login", json={"password": old}).is_success
        assert current.post(change, json={"password": old, "new_password": new}).json() == {
            "revoked": 1
        }
        assert other.get("/api/settings").status_code == 401
        assert other.post("/api/login", json={"password": old}).status_code == 401
        assert other.post("/api/login", json={"password": new}).is_success
        assert current.get("/api/settings").is_success


def test_browser_auth_body_limits_and_demo_access(tmp_path):
    with browser(tmp_path / "test.db", demo=True) as client:
        data = {"password": password()}
        assert client.post("/demo/api/account/logout-others", json=data).status_code == 403
        for url in ("/api/login", "/demo/api/device/pair", "/api/account/password"):
            body = b" " * auth.SMALL_BODY + b"x"
            assert (
                client.post(url, content=body, headers={"Content-Type": "application/json"}).status_code
                == 413
            )
        assert (
            client.post(
                "/api/questions",
                content=b"x" * (auth.STANDARD_BODY + 1),
                headers={"Content-Type": "application/json"},
            ).status_code
            == 413
        )


def test_upgrade_two_keeps_review_constraints_and_prepares_supplements(tmp_path):
    path = tmp_path / "previous.db"
    store = db.Database(path)
    store.initialize()
    with store.session(write=True) as conn:
        conn.execute("PRAGMA user_version=2")
        conn.execute("ALTER TABLE review_attempts DROP COLUMN format_reason")
        for view in ("active_versions", "visible_versions", "review_holds"):
            conn.execute(f"DROP VIEW {view}")
        for table in ("pending_checks", "job_context"):
            conn.execute(f"DROP TABLE {table}")
        db.put(conn, "prefs", {"locale": "en", "minutes": 9})
    for _ in range(2):
        store.initialize(create=False)
        with store.session() as conn:
            assert db.val(conn, "PRAGMA user_version") == db.SCHEMA_VERSION
            assert db.val(conn, "SELECT count(*) FROM active_versions WHERE eligible") == 0
            assert db.val(conn, "SELECT count(*) FROM review_holds") == 0
            assert db.val(conn, "SELECT count(*) FROM job_context") == 0
            assert db.prefs(conn).minutes == 9
            assert "simplify" in db.val(
                conn, "SELECT sql FROM sqlite_schema WHERE name='review_attempts'"
            )
            assert db.val(conn, "PRAGMA integrity_check") == "ok"


def test_disposable_example_never_invites_owner_setup(tmp_path):
    with browser(tmp_path / "example.db", demo=True, temporary=True) as client:
        status = client.get("/api/session").json()
        assert not status["setup"] and status["temporary"]
        assert client.post("/api/setup", json={"password": password()}).status_code == 403
        assert client.get("/demo/api/session").json()["authenticated"]
        assert client.get("/api/settings").status_code == 401
