"""Exercise the NAS release tools with synthetic inputs and no daemon or network."""

from __future__ import annotations

import io
import runpy
import sqlite3
import tarfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parents[1] / "server" / "nas"


def module(name: str) -> SimpleNamespace:
    return SimpleNamespace(**runpy.run_path(str(HERE / name)))


@pytest.mark.parametrize("authenticated", [True, None, "false", 0])
def test_health_requires_an_explicit_anonymous_session(monkeypatch, authenticated):
    runner = module("runner.py")
    data = {"demo": False, "setup": False, "code_required": False}

    def get(path, mode):
        return {"status": "ok"} if path == "/health" else data

    monkeypatch.setitem(runner.healthy.__globals__, "get", get)
    if authenticated is not None:
        data["authenticated"] = authenticated
    with pytest.raises(ValueError):
        runner.healthy("local")
    data["authenticated"] = False
    assert runner.healthy("local") is False


def archive(path: Path, extra: str | None = None) -> None:
    with tarfile.open(path, "w:gz") as tar:
        names = ["runtime/target.json", "runtime/start.py", "shiwen", "SHA256SUMS"]
        if extra is not None:
            names.append(extra)
        for name in names:
            item = tarfile.TarInfo("shiwen-server-linux-x86_64-cp312/" + name)
            item.size = 1
            tar.addfile(item, io.BytesIO(b"x"))


def test_release_is_reproducible_and_closed(tmp_path):
    build = module("build.py")
    source = tmp_path / "source.tar.gz"
    archive(source)
    checksum = build.digest(source.read_bytes())
    (tmp_path / "unrelated").write_text("ignore")
    contents = build.service(source, checksum, "amd64")
    first = build.package(tmp_path, "bundle", contents)
    other = tmp_path / "second"
    other.mkdir()
    second = build.package(other, "bundle", contents)
    assert first.read_bytes() == second.read_bytes()
    with pytest.raises(FileExistsError):
        build.package(tmp_path, "bundle", contents)
    with tarfile.open(first) as package:
        assert set(package.getnames()) == {"bundle", "bundle/SHA256SUMS"} | {
            f"bundle/{name}" for name in (*build.SERVICE, "server.tar.gz", "ARCH")
        }
        for member in package:
            assert member.uid == member.gid == member.mtime == 0
            assert member.mode & 0o077 == 0
        assert package.getmember("bundle/deploy.sh").mode == 0o700
        checks = package.extractfile("bundle/SHA256SUMS").read().decode().splitlines()
        assert checks == [f"{build.digest(body)}  {key}" for key, body in sorted(contents.items())]
    with pytest.raises(ValueError):
        build.service(source, "0" * 64, "amd64")
    with pytest.raises(ValueError):
        build.service(source, checksum, "arm64")


@pytest.mark.parametrize("extra", ["../outside", "runtime/../secret", "/escape", "sHiWen", "a\\b"])
def test_bad_archive_paths_are_rejected(tmp_path, extra):
    build = module("build.py")
    source = tmp_path / "source.tar.gz"
    archive(source, extra)
    with pytest.raises(ValueError):
        build.service(source, build.digest(source.read_bytes()), "amd64")


@pytest.mark.parametrize(
    "host",
    [
        "",
        "localhost",
        "x:443",
        "a..b",
        "127.0.0.1",
        "*.invalid",
        "x.invalid\nx",
        "x.invalid;bad",
        "x.-invalid",
        "a" * 64 + ".invalid",
    ],
)
def test_unsafe_hosts_are_rejected(host):
    runner = module("runner.py")
    site = module("proxy/nginx_site.py")
    with pytest.raises(ValueError):
        runner.route(host)
    with pytest.raises(site.Invalid):
        site.render(host, "/cert", "/key")


def test_gateway_keeps_private_ports_and_headers(tmp_path, monkeypatch):
    site = module("proxy/nginx_site.py")
    path = tmp_path / "site.conf"
    monkeypatch.setitem(site.change.__globals__, "SITE", path)
    host = "library.example.invalid"
    config = site.render(host, "/chain", "/key")
    assert b"proxy_pass http://127.0.0.1:18765;" in config
    assert b"proxy_set_header X-Forwarded-Proto https;" in config
    assert b"access_log off;" in config
    assert b"listen 80" not in config
    with pytest.raises(site.Invalid):
        site.render(host, "/chain", "/test;\ninclude file")
    path.write_bytes(b"unrelated")
    with pytest.raises(site.Invalid):
        site.managed(host)
    with pytest.raises(FileExistsError):
        site.put(config)
    assert path.read_bytes() == b"unrelated"


def test_gateway_failure_restores_previous_state(tmp_path, monkeypatch):
    site = module("proxy/nginx_site.py")
    path = tmp_path / "site.conf"
    calls = []
    host = "library.example.invalid"
    config = site.render(host, "/chain", "/key")
    scope = site.change.__globals__
    monkeypatch.setitem(scope, "SITE", path)
    monkeypatch.setitem(scope, "probe", lambda *args, **kwargs: None)
    monkeypatch.setitem(scope, "command", lambda *args, **kwargs: None)
    monkeypatch.setitem(scope, "reload_site", lambda: calls.append(path.exists()))

    def reject(_):
        raise site.Invalid("invalid test certificate")

    monkeypatch.setitem(scope, "wait_tls", reject)
    with pytest.raises(site.Invalid, match="restored"):
        site.change(host, config)
    assert calls == [True, False] and not path.exists()
    monkeypatch.setitem(scope, "wait_tls", lambda _: None)
    site.change(host, config)
    site.change(host, config)
    assert calls == [True, False, True]
    path.write_bytes(config + b"# change")
    with pytest.raises(site.Invalid):
        site.change(host, None)
    assert path.read_bytes() == config + b"# change"


def test_detached_validation_never_initializes_or_overwrites(tmp_path, monkeypatch):
    runner = module("runner.py")
    private = tmp_path / "state"
    private.mkdir(mode=0o700)
    folder = private / "library"
    folder.mkdir(mode=0o700)
    db = folder / "library.sqlite3"
    route = folder / "route"
    setup = folder / "setup"
    scope = runner.run.__globals__
    for key, value in {
        "PRIVATE": private,
        "LIBRARY": folder,
        "DB": db,
        "ROUTE": route,
        "SETUP": setup,
        "PREVIOUS": folder / "previous",
    }.items():
        monkeypatch.setitem(scope, key, value)
    with pytest.raises(ValueError):
        runner.initialize()
    route.write_text("local")
    setup.write_text("unused in this unit test")
    with closing(sqlite3.connect(db)) as con:
        con.execute("CREATE TABLE local_config(key TEXT PRIMARY KEY,value TEXT)")
        con.commit()
    with pytest.raises(ValueError):
        runner.validate()
    with closing(sqlite3.connect(db)) as con:
        con.execute("PRAGMA application_id=0x5357454E")
    original = db.read_bytes()
    runner.validate()
    route.write_text("library.example.invalid")
    with pytest.raises(ValueError):
        runner.validate()
    assert db.read_bytes() == original


def test_https_ip_accepts_only_pinned_origin_and_private_alias():
    site = module("proxy/nginx_site.py")
    runner = module("runner.py")
    address = "192.0.2.58"
    alias = site.upstream(address)
    assert alias.endswith(".shiwen.invalid")
    assert runner.route(alias) == alias and address not in alias
    assert site.upstream("library.example.invalid") == "library.example.invalid"
    config = site.render(address, "/chain", "/key").decode()
    assert f"server_name {address};" in config
    assert f"proxy_set_header Host {alias};" in config
    assert "proxy_set_header Origin $shiwen_origin;" in config
    assert f'"https://{address}" "https://{alias}";' in config
    assert "default rejected;" in config and "if ($shiwen_origin = rejected)" in config
    assert "if ($shiwen_host_ok = 0)" in config and "if ($shiwen_sni_ok = 0)" in config
    for value in ("0.0.0.0", "127.0.0.1", "224.1.2.3", "169.254.1.1", "192.0.2.888", "192.000.2.1"):
        with pytest.raises(site.Invalid):
            site.render(value, "/cert", "/key")


def test_nas_entry_refuses_to_enroll_without_code_protection(monkeypatch):
    local = module("proxy/gateway_local.py")
    scope = local.switch.__globals__
    called = []
    monkeypatch.setitem(scope, "deploy", lambda *args: called.append(args))
    monkeypatch.setitem(scope, "request", lambda: (200, {"setup": True, "code_required": False}))
    monkeypatch.setitem(scope, "ask", lambda _: pytest.fail("unexpected credential prompt"))
    with pytest.raises(local.Stop):
        local.switch("enable", "library.example.invalid")
    assert called == [("status",)]


def test_nas_entry_reuses_existing_login_without_a_secret_prompt(monkeypatch):
    local = module("proxy/gateway_local.py")
    scope = local.switch.__globals__
    host = "library.example.invalid"
    called = []
    monkeypatch.setitem(scope, "deploy", lambda *args: called.append(args))
    monkeypatch.setitem(scope, "ask", lambda _: pytest.fail("unexpected prompt"))
    monkeypatch.setitem(scope, "request", lambda: (200, {"setup": False}))
    assert local.switch("enable", host) == local.CHANGED
    assert called == [("status",), ("proxy", host)]
    monkeypatch.setitem(
        scope, "request", lambda name="": (200, {"setup": False}) if name == host else (403, {})
    )
    assert local.switch("enable", host) == 0
    with pytest.raises(local.Stop):
        local.switch("enable", "other.invalid")
    assert local.switch("local", host) == local.CHANGED
    assert called[-1] == ("local",)


def test_gateway_discovery_is_unique_and_never_opens_keys(tmp_path, monkeypatch):
    pytest.importorskip("fcntl")
    tool = module("proxy/start")
    scope = tool.discover.__globals__
    conf = tmp_path / "conf.d"
    conf.mkdir()
    monkeypatch.setitem(scope, "NGINX", tmp_path)
    monkeypatch.setitem(scope, "SITE", conf / "shiwen.conf")
    template = "server_name 192.0.2.44;\nssl_certificate /test/chain;\nssl_certificate_key /test/key;\n"
    (conf / "one.conf").write_text(template)
    (conf / "two.conf").write_text(template)
    (conf / "shiwen.conf").write_text(template.replace("192.0.2.44", "skip.invalid"))
    assert tool.discover() == ("192.0.2.44", "/test/chain", "/test/key")
    (conf / "three.conf").write_text(template.replace("192.0.2.44", "new.invalid"))
    with pytest.raises(tool.Stop):
        tool.discover()


def test_ssh_settings_reject_untrusted_arguments_and_pin_host(tmp_path):
    pytest.importorskip("fcntl")
    tool = module("proxy/start")
    cfg = {"port": 2200, "host_key": "ssh-ed25519 invalid-test-value"}
    with pytest.raises(tool.Stop):
        tool.ssh_base(cfg, tmp_path, "-oFake=x")
    args = tool.ssh_base(cfg, tmp_path, "synthetic")
    assert "StrictHostKeyChecking=yes" in args and "ForwardAgent=no" in args
    assert "ControlPersist=no" in args and "GatewayPorts=no" in args
    assert "HostKeyAlias=shiwen-nas" in args
    assert (tmp_path / "hosts").read_text().strip() == "shiwen-nas " + cfg["host_key"]
    with pytest.raises(tool.Stop):
        tool.main(["unexpected-token-argument"])


def test_frp_uses_only_the_pinned_tls_link(tmp_path):
    site = module("proxy/nginx_site.py")
    host = "192.0.2.44"
    for invalid in [22, 0, 65536, True]:
        with pytest.raises(site.Invalid):
            site.use_tls_relay(invalid, tmp_path / "origin.crt")
    site.use_tls_relay(23856, tmp_path / "origin.crt")
    assert site.upstream(host) == "origin.shiwen.invalid"
    output = site.render(host, "/chain", "/key").decode()
    assert "proxy_pass https://127.0.0.1:23856;" in output
    assert "proxy_ssl_verify on;" in output
    assert "proxy_ssl_server_name on;" in output
    assert "proxy_ssl_name origin.shiwen.invalid;" in output
    assert "proxy_ssl_trusted_certificate " in output
    assert "proxy_pass http://" not in output
    assert "default rejected;" in output


@pytest.mark.parametrize("host", ["192.0.2.44", "library.example.invalid"])
def test_custom_https_port_matches_only_its_authority(host, tmp_path, monkeypatch):
    site = module("proxy/nginx_site.py")
    cert = tmp_path / "origin.crt"
    site.use_tls_relay(23856, cert)
    old = site.render(host, "/chain", "/key")
    assert f'"{host}" 1;'.encode() in old
    assert f'"https://{host}:443"'.encode() in old
    for port in (80, 22, 65536, 0, True, "18443", 23856):
        with pytest.raises(site.Invalid):
            site.use_tls_relay(23856, cert, https_port=port)
    site.use_tls_relay(23856, cert, https_port=18443)
    assert site.render(host, "/chain", "/key", https_port=443) == old
    new = site.render(host, "/chain", "/key").decode()
    assert "listen 18443 ssl;" in new and "listen 443 " not in new
    assert f'"{host}:18443" 1;' in new and f'"{host}:443"' not in new
    assert f'"https://{host}:18443" "https://origin.shiwen.invalid";' in new
    assert f'"https://{host}"' not in new and f'"https://{host}:443"' not in new
    assert "proxy_pass https://127.0.0.1:23856;" in new
    seen = []

    class Connection:
        def __init__(self, name, timeout):
            assert host == name

        def request(self, method, path, headers):
            assert headers["Host"] == f"{host}:18443"
            self.origin = headers.get("Origin")
            seen.append(self.origin)

        def getresponse(self):
            if self.origin is None:
                return SimpleNamespace(status=200, read=lambda _: b'{"status":"ok"}')
            if self.origin != f"https://{host}:18443":
                return SimpleNamespace(status=403, read=lambda _: b"")
            data = b'{"setup":false,"authenticated":false,"demo":false,"has_demo":false}'
            return SimpleNamespace(status=200, read=lambda _: data)

        def close(self):
            pass

    monkeypatch.setitem(site.request.__globals__, "LocalTLS", Connection)
    monkeypatch.setitem(site.probe.__globals__, "listener", lambda: None)
    site.probe(host, tls=True)
    assert seen == [None, "https://other.invalid", f"https://{host}", f"https://{host}:18443"]


def test_gateway_port_migration_is_atomic_and_reversible(tmp_path, monkeypatch):
    pytest.importorskip("fcntl")
    gateway = module("proxy/frp_gateway.py")
    site = module("proxy/nginx_site.py")
    host = "192.0.2.58"
    site.use_tls_relay(23856, tmp_path / "origin.crt", https_port=18443)
    legacy = site.render(host, "/chain", "/key", https_port=443)
    wanted = site.render(host, "/chain", "/key")
    path = tmp_path / "site.conf"
    path.write_bytes(legacy)
    reloads = []
    busy = {18443}
    for scope in (site.change.__globals__, gateway.publish.__globals__):
        monkeypatch.setitem(scope, "SITE", path)
    monkeypatch.setitem(gateway.publish.__globals__, "ensure_pin", lambda _: False)
    monkeypatch.setitem(gateway.publish.__globals__, "listener", lambda port: port in busy)
    scope = site.change.__globals__
    monkeypatch.setitem(scope, "probe", lambda *args, **kwargs: None)
    monkeypatch.setitem(scope, "command", lambda *args, **kwargs: None)
    monkeypatch.setitem(scope, "reload_site", lambda: reloads.append(path.read_bytes()))

    def migrate():
        gateway.publish(site, host, wanted, disable=False, https_port=18443, legacy=legacy)

    with pytest.raises(gateway.Stop, match="occupied"):
        migrate()
    assert path.read_bytes() == legacy and not reloads
    busy.clear()
    path.write_bytes(site.render(host, "/other", "/key", https_port=443))
    with pytest.raises(gateway.Stop, match="differs"):
        migrate()
    assert not reloads
    path.write_bytes(legacy)

    def reject(_):
        raise site.Invalid("test TLS failure")

    monkeypatch.setitem(scope, "wait_tls", reject)
    with pytest.raises(site.Invalid, match="restored"):
        migrate()
    assert path.read_bytes() == legacy and reloads == [wanted, legacy]
    monkeypatch.setitem(scope, "wait_tls", lambda _: None)
    migrate()
    busy.add(18443)
    migrate()
    assert path.read_bytes() == wanted and reloads == [wanted, legacy, wanted]


def test_relay_separates_existing_proxies_and_credentials(tmp_path, monkeypatch):
    pytest.importorskip("fcntl")
    client = module("proxy/frp_origin.py")
    scope = client.native_config.__globals__
    config = tmp_path / "synthetic.toml"
    base = (
        'serverAddr = "test.invalid"\nserverPort = 23455\n'
        'auth.token = "synthetic-test-object"\ntransport.tls.enable = true\n'
        'log.to = "unrelated.log"\nwebServer.port = 23020\n'
        '[[proxies]]\nname="unrelated"\nremotePort=28999\n'
    )
    config.write_text(base)
    monkeypatch.setitem(scope, "FRPC_CONFIG", config)
    for name in ("CERT", "KEY"):
        monkeypatch.setitem(scope, name, tmp_path / name)
    with (tmp_path / "generated").open("w+b") as fd:
        client.native_config(fd.fileno(), 23856)
        result = fd.read().decode()
    assert config.read_text() == base
    assert "remotePort = 23856" in result and 'type = "https2http"' in result
    assert result.count("[[proxies]]") == 1
    assert "synthetic-test-object" in result and "transport.tls.enable = true" in result
    assert "unrelated" not in result and "webServer" not in result
    config.write_text(base.replace("enable = true", "enable = false"))
    with (tmp_path / "rejected").open("w+b") as fd, pytest.raises(client.Stop):
        client.native_config(fd.fileno(), 23856)


def test_relay_build_never_collects_private_settings(tmp_path):
    build = module("build.py")
    src = tmp_path / "src"
    src.mkdir()
    for name in (*build.RELAY, "origin.key", "origin.crt", "link.json", "frpc.toml"):
        (src / name).write_text("synthetic")
    files = build.source(src, build.RELAY)
    assert set(files) == {
        "frp_origin.py",
        "frp_gateway.py",
        "nginx_site.py",
        "gateway_local.py",
        "RELAY.md",
        "RELAY.zh-CN.md",
    }
    bundle = build.package(tmp_path, "relay", files)
    with tarfile.open(bundle) as tar:
        assert tar.getmember("relay/frp_origin.py").mode == 0o700
        assert tar.getmember("relay/frp_gateway.py").mode == 0o700


def test_start_failure_restores_only_a_newly_changed_mode(tmp_path, monkeypatch):
    pytest.importorskip("fcntl")
    client = module("proxy/frp_origin.py")
    scope = client.main.__globals__
    switches = []
    for name, func in {
        "settings": lambda: {"port": 23856},
        "binary": lambda: Path("frpc"),
        "worker": lambda *args, **kw: None,
        "query": lambda *args: "0.68.1" if "-v" in args else "active",
        "helper": lambda cfg: SimpleNamespace(
            CHANGED=20, Stop=client.Stop, switch=lambda action, host: switches.append(action) or 20
        ),
        "manager": lambda *args: "show" in args,
        "service_file": lambda: tmp_path / "test.service",
    }.items():
        monkeypatch.setitem(scope, name, func)
    monkeypatch.setattr(scope["os"], "getuid", lambda: 999)
    monkeypatch.setitem(scope, "unit", lambda: "example unit")
    with pytest.raises(client.Stop):
        client.main("start")
    assert switches == ["enable", "local"]
