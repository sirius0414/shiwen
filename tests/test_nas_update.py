"""Exercise container handover and interrupted operation recovery without a daemon."""

from __future__ import annotations

import hashlib
import json
import os
import runpy
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parents[1] / "server" / "nas"
A, B = "1" * 64, "2" * 64
I, J = "sha256:" + "3" * 64, "sha256:" + "4" * 64
OLD, NEW = "5" * 64, "6" * 64
BACKUP = "shiwen-20000101T010101Z.backup"
DIGEST = "a" * 64


class Engine:
    """Small state machine implementing only the Docker CLI calls made by update.py."""

    def __init__(self, tool):
        self.module = tool
        self.operations = []
        self.names = {tool.ACTIVE: OLD}
        self.active = {OLD: "running", NEW: "created"}
        self.stamped = A
        self.extra = False
        self.incompatible = False
        self.predecessor = OLD
        self.issue = ""
        self.armed = ""
        self.inputs = []

    def fail(self, where):
        if self.armed == where:
            self.armed = ""
            raise self.module.Failed(where)

    def metadata(self, cid):
        m = self.module
        labels = {m.OWNER: m.MARKER, m.RELEASE: A if cid == OLD else B}
        if cid == NEW:
            labels[m.PREDECESSOR] = self.predecessor
        return {
            "Labels": labels,
            "User": "65532:65532",
            "Env": [],
            "Entrypoint": list(m.RUNNER),
            "Cmd": ["serve"],
        }

    def details(self, kind, name):
        m = self.module
        if kind == "volume":
            assert name == m.VOLUME
            info = {
                "Driver": "local",
                "Name": name,
                "Options": None,
                "Labels": {m.OWNER: m.MARKER, m.RELEASE: A},
            }
            if self.issue == "other-volume":
                info["Labels"][m.OWNER] = "unknown"
            if self.issue == "external":
                info["Options"] = {"type": "nfs"}
            return info
        if kind == "image":
            assert name in {I, J}
            return {"Id": name, "Config": self.metadata(OLD if name == I else NEW)}
        assert kind == "container"
        cid = self.names[name]
        info = {
            "Id": cid,
            "Name": "/" + name,
            "Image": I if cid == OLD else J,
            "Config": self.metadata(cid),
            "Mounts": [{"Type": "volume", "Name": m.VOLUME, "Destination": "/state", "RW": True}],
            "State": {"Status": self.active[cid], "Running": self.active[cid] == "running"},
            "HostConfig": {
                "NetworkMode": "host",
                "RestartPolicy": {"Name": "unless-stopped"},
                "ReadonlyRootfs": True,
                "Privileged": False,
                "PortBindings": None,
                "CapAdd": None,
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges"],
                "Tmpfs": {"/tmp": "rw,nosuid,nodev,noexec,size=128m"},
                "Mounts": [
                    {
                        "Type": "volume",
                        "Source": m.VOLUME,
                        "Target": "/state",
                        "VolumeOptions": {"NoCopy": cid == NEW},
                    }
                ],
            },
        }
        if self.issue == "wrong-user":
            info["Config"]["User"] = "different"
        if self.issue == "owner":
            info["Config"]["Labels"][m.OWNER] = "unmanaged"
        if self.issue == "entry":
            info["Config"]["Cmd"] = ["custom"]
        if self.issue == "env":
            info["Config"]["Env"] = ["custom=true"]
        if self.issue == "ports":
            info["HostConfig"]["PortBindings"] = {"changed": None}
        if self.issue == "network":
            info["HostConfig"]["NetworkMode"] = "bridge"
        if self.issue == "readonly":
            info["Mounts"][0]["RW"] = False
        if self.issue == "mount":
            info["Mounts"].append({"Type": "bind", "Destination": "/other"})
        host = info["HostConfig"]
        if self.issue == "subpath":
            host["Mounts"][0]["VolumeOptions"]["Subpath"] = "other"
        if self.issue == "tmpfs":
            host["Tmpfs"]["/other"] = "rw"
        if self.issue == "inherited":
            host["VolumesFrom"] = ["other"]
        if self.issue == "bind":
            host["Binds"] = ["other:/state"]
        if self.issue == "source":
            host["Mounts"][0]["Source"] = "other"
        if self.issue == "extra-declaration":
            host["Mounts"].append({"Type": "volume"})
        if self.issue == "tmpfs-options":
            host["Tmpfs"]["/tmp"] = "rw"
        return info

    def __call__(self, *args, wait=30):
        m = self.module
        self.inputs.append(args)
        op = args[0]
        if args[1] == "inspect":
            return json.dumps([self.details(op, args[2])])
        if op == "container" and args[1] == "ls":
            if "--filter" in args:
                assert "--no-trunc" in args and args[-1] == "volume=" + m.VOLUME
                return "\n".join(self.names.values()) + ("\nunknown" if self.extra else "")
            return "\n".join(self.names)
        if op == "inspect":
            assert args[2] == "{{.State.Status}}"
            return self.active[args[-1]]
        if op == "exec":
            if args[-1] == "health":
                assert self.active[args[1]] == "running"
                if args[1] == NEW and self.armed in {"readiness", "restart"}:
                    self.active[NEW] = "restarting" if self.armed == "restart" else "exited"
                    self.fail(self.armed)
                return ""
            if m.CHECK_RELEASE in args:
                assert args[-2:] == (A, A)
                self.fail("marker")
                return ""
            assert args[-2:] == (m.CHECK_BACKUP, BACKUP) and args[1] == OLD and wait >= 60
            self.fail("backup")
            return DIGEST
        if op == "run":
            assert args[args.index("--network") + 1] == "none"
            if "--entrypoint" in args:
                assert args[-1] == m.CONTRACT and "--mount" not in args
                return A if self.incompatible and J in args else B
            mount = args[args.index("--mount") + 1]
            assert mount.startswith("type=volume,src=shiwen-library,dst=/state,volume-nocopy")
            if args[-1] == "validate":
                assert mount.endswith(",readonly") and self.active[OLD] == "exited"
                self.fail("validate")
                return ""
            assert args[-2] == "set-release" and J in args
            self.fail("mark")
            self.stamped = args[-1]
            return ""
        if op == "create":
            self.fail("create")
            assert self.active[OLD] == "running" and args[-1] == J
            assert args[args.index("--name") + 1] == m.NEXT and m.NEXT not in self.names
            assert (
                args[args.index("--mount") + 1]
                == "type=volume,src=shiwen-library,dst=/state,volume-nocopy"
            )
            assert args[args.index("--network") + 1] == "host"
            assert f"{m.PREDECESSOR}={OLD}" in args
            self.names[m.NEXT] = NEW
            self.operations.append(op)
            return NEW
        cid = args[1]
        assert cid in self.names.values()
        source = next(k for k, v in self.names.items() if v == cid)
        if op == "stop":
            self.fail("stop")
            self.active[cid] = "exited"
        elif op == "rename":
            assert args[2] not in self.names
            self.fail("rename_old" if cid == OLD else "rename_new")
            self.names[args[2]] = self.names.pop(source)
        elif op == "start":
            self.fail("start")
            assert source == m.ACTIVE and all(v != "running" for v in self.active.values())
            self.active[cid] = "running"
        else:
            assert op == "rm" and len(args) == 2 and self.active[cid] != "running"
            self.fail("remove")
            del self.names[source]
        self.operations.append(op)
        return ""


@pytest.fixture
def context(monkeypatch):
    m = SimpleNamespace(**runpy.run_path(str(HERE / "update.py")))
    engine = Engine(m)
    monkeypatch.setitem(m.snapshot.__globals__, "docker", engine)

    def restore(image, cid, name, digest):
        assert (image, cid, name, digest) == (J, OLD, BACKUP, DIGEST)
        assert engine.names == {m.ACTIVE: OLD} and engine.active[OLD] == "running"
        engine.fail("restore")

    monkeypatch.setitem(m.snapshot.__globals__, "rehearse", restore)
    return m, engine


def activate(m):
    m.switch(B, J, A, BACKUP, DIGEST)


def test_update_commits_after_finalize(context):
    m, e = context
    activate(m)
    assert e.names == {m.ACTIVE: NEW, m.OLD: OLD}
    assert e.operations == ["create", "stop", "rename", "rename", "start"]
    assert e.active == {OLD: "exited", NEW: "running"} and e.stamped == A
    with pytest.raises(m.Failed):
        activate(m)
    m.finish(B)
    assert e.names == {m.ACTIVE: NEW} and e.stamped == B
    assert e.operations[-1] == "rm"
    with pytest.raises(m.Failed):
        m.undo(B)


def test_undo_keeps_volume_and_restarts_original(context):
    m, e = context
    activate(m)
    m.undo(B)
    assert e.names == {m.ACTIVE: OLD} and e.active[OLD] == "running" and e.stamped == A
    assert all("init" not in args and "-v" not in args for args in e.inputs)


@pytest.mark.parametrize(
    "issue",
    [
        "owner",
        "other-volume",
        "external",
        "ports",
        "mount",
        "subpath",
        "inherited",
        "source",
        "extra-declaration",
        "tmpfs",
        "tmpfs-options",
        "bind",
        "env",
        "wrong-user",
        "entry",
        "network",
        "readonly",
    ],
)
def test_unknown_installation_is_not_replaced(context, issue):
    m, e = context
    e.issue = issue
    with pytest.raises(m.Failed):
        activate(m)
    assert not e.operations


@pytest.mark.parametrize(
    "case",
    ["version", "schema", "marker", "backup", "restore", "checksum", "path", "occupied", "create"],
)
def test_refusal_precedes_stop(context, case):
    m, e = context
    e.extra = case == "occupied"
    e.incompatible = case == "schema"
    e.armed = case
    with pytest.raises(m.Failed):
        m.switch(
            B,
            J,
            B if case == "version" else A,
            "../" + BACKUP if case == "path" else BACKUP,
            A if case == "checksum" else DIGEST,
        )
    assert e.names == {m.ACTIVE: OLD} and e.active[OLD] == "running" and e.operations == []


def test_recheck_export_after_interactive_restore(context, monkeypatch):
    m, e = context

    def change(*_args):
        e.armed = "backup"

    monkeypatch.setitem(m.snapshot.__globals__, "rehearse", change)
    with pytest.raises(m.Failed, match="backup"):
        activate(m)
    assert e.active[OLD] == "running" and not e.operations


@pytest.mark.skipif(os.name == "nt", reason="Linux NAS file ownership")
def test_recovery_check_is_interactive_and_read_only(context, monkeypatch):
    m, _ = context
    calls = []
    paths = []
    ciphertext = b"SHIWEN\x01" + b"x" * 64
    digest = hashlib.sha256(ciphertext).hexdigest()

    def probe(args, **opts):
        calls.append(args)
        if "exec" in args:
            assert args[-3:] == [OLD, "cat", "/state/private/" + BACKUP]
            assert opts["stdin"] == subprocess.DEVNULL
            stream = opts["stdout"]
            paths.append(Path(stream.name))
            os.write(stream.fileno(), ciphertext)
            return SimpleNamespace(returncode=0)
        assert opts == {"check": False, "timeout": 3600}
        snapshot = paths[-1]
        assert snapshot.read_bytes() == ciphertext
        assert snapshot.stat().st_mode & 0o777 == 0o400
        assert snapshot.parent.stat().st_mode & 0o777 == 0o700
        assert not args[args.index("--user") + 1].startswith("0:")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(subprocess, "run", probe)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    with pytest.raises(m.Failed, match="terminal"):
        m.rehearse(J, OLD, BACKUP, digest)
    assert not calls
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(
        sys, "stdout", SimpleNamespace(isatty=lambda: True, write=lambda _: None, flush=lambda: None)
    )
    with pytest.raises(m.Failed, match="Snapshot digest mismatch"):
        m.rehearse(J, OLD, BACKUP, DIGEST)
    assert len(calls) == 1 and not paths[0].parent.exists()
    with pytest.raises(m.Failed, match="Restore check failed"):
        m.rehearse(J, OLD, BACKUP, digest)
    assert len(calls) == 3 and not paths[-1].parent.exists()
    cmd = calls[-1]
    assert "--read-only" in cmd and cmd[cmd.index("--network") + 1] == "none"
    assert cmd.count("--mount") == 1 and not any(m.VOLUME in arg for arg in cmd)
    assert cmd[cmd.index("--mount") + 1] == f"type=bind,src={paths[-1]},dst=/snapshot,readonly"
    assert cmd[cmd.index("--entrypoint") + 1 :][:3] == ["/opt/shiwen/shiwen", J, "backup"]
    assert cmd[-2:] == ["verify", "/snapshot"]


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Unix terminal hangup")
@pytest.mark.parametrize("failure", [False, True])
def test_terminal_hangup_is_ignored_only_during_handover(context, monkeypatch, failure):
    m, engine = context
    handler = signal.getsignal(signal.SIGHUP)
    checked = []

    def monitor(*args, **kwargs):
        if args[0] in {"create", "stop", "rename", "start", "rm"}:
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
            checked.append(args[0])
        return engine(*args, **kwargs)

    monkeypatch.setitem(m.snapshot.__globals__, "docker", monitor)
    if failure:
        engine.armed = "start"
        with pytest.raises(m.Failed, match="restored"):
            activate(m)
        assert checked[-1] == "rm"
    else:
        activate(m)
        assert checked[-1] == "start"
    assert signal.getsignal(signal.SIGHUP) == handler


@pytest.mark.parametrize(
    "stage", ["stop", "validate", "rename_old", "rename_new", "start", "readiness", "restart"]
)
def test_switch_failure_returns_to_original(context, stage):
    m, e = context
    e.armed = stage
    with pytest.raises(m.Failed, match="restored"):
        activate(m)
    assert e.names == {m.ACTIVE: OLD} and e.active[OLD] == "running" and e.stamped == A


@pytest.mark.parametrize("stage", ["created", "stopped", "renamed", "replaced", "started"])
def test_interrupted_update_can_be_recovered(context, stage):
    m, e = context
    e.names[m.NEXT] = NEW
    if stage != "created":
        e.active[OLD] = "exited"
    if stage in {"renamed", "replaced", "started"}:
        e.names[m.OLD] = e.names.pop(m.ACTIVE)
    if stage in {"replaced", "started"}:
        e.names[m.ACTIVE] = e.names.pop(m.NEXT)
    if stage == "started":
        e.active[NEW] = "running"
    m.undo(B)
    assert e.names == {m.ACTIVE: OLD} and e.active[OLD] == "running"


@pytest.mark.parametrize("action", ["undo", "finish"])
@pytest.mark.parametrize("problem", ["occupied", "substituted", "other-release", "both-running"])
def test_unknown_pair_is_never_mutated(context, action, problem):
    m, e = context
    activate(m)
    before = e.operations.copy()
    if problem == "occupied":
        e.extra = True
    if problem == "substituted":
        e.predecessor = "0" * 64
    if problem == "both-running":
        e.active[OLD] = "running"
    with pytest.raises(m.Failed):
        getattr(m, action)(A if problem == "other-release" else B)
    assert e.operations == before


@pytest.mark.parametrize("where", ["mark", "remove"])
def test_interrupted_finalize_is_reversible(context, where):
    m, e = context
    activate(m)
    e.armed = where
    with pytest.raises(m.Failed):
        m.finish(B)
    assert e.names == {m.ACTIVE: NEW, m.OLD: OLD}
    m.undo(B)
    assert e.names == {m.ACTIVE: OLD} and e.stamped == A


@pytest.mark.skipif(os.name == "nt", reason="Linux NAS volume ownership")
def test_detached_check_obeys_current_release_and_preserves_legacy_files(tmp_path, monkeypatch):
    runner = SimpleNamespace(**runpy.run_path(str(HERE / "runner.py")))
    env = runner.run.__globals__
    private = tmp_path / "state"
    private.mkdir(mode=0o700)
    library = private / "library"
    library.mkdir(mode=0o700)
    for key, value in {
        "PRIVATE": private,
        "LIBRARY": library,
        "DB": library / "library.sqlite3",
        "ROUTE": library / "route",
        "PREVIOUS": library / "previous",
        "SETUP": library / "setup",
        "RELEASE": private / "current-release",
    }.items():
        monkeypatch.setitem(env, key, value)
    env["ROUTE"].write_text("library.example.invalid")
    env["PREVIOUS"].write_text("local")
    with closing(sqlite3.connect(env["DB"])) as db:
        db.execute("PRAGMA application_id=0x5357454E")
        db.execute("CREATE TABLE local_config(key TEXT PRIMARY KEY)")
        db.execute("INSERT INTO local_config VALUES('password')")
        db.commit()
    snapshot = {p: p.read_bytes() for p in library.iterdir()}
    runner.run(["validate", A, A])
    with pytest.raises(ValueError):
        runner.run(["validate", B, A])
    runner.run(["set-release", B])
    assert env["RELEASE"].read_text() == B
    with pytest.raises(ValueError):
        runner.run(["validate", A, A])
    runner.run(["validate", B, A])
    assert snapshot == {p: p.read_bytes() for p in library.iterdir()}


def test_storage_contract_is_independent_of_location(context, tmp_path):
    m, _ = context

    def get(path):
        code = m.CONTRACT.replace("'/opt/shiwen/runtime/shiwen'", repr(str(path)))
        return subprocess.check_output([sys.executable, "-I", "-B", "-c", code])

    a, b = tmp_path / "a", tmp_path / "b"
    for p in (a, b):
        (p / "retrieval").mkdir(parents=True)
        for file in ("schema.sql", "db.py", "retrieval/index.py", "retrieval/schema.sql"):
            (p / file).write_text(file)
    assert get(a) == get(b)
    (a / "retrieval/schema.sql").write_text("different")
    assert get(a) != get(b)
    (a / "retrieval/schema.sql").write_text("retrieval/schema.sql")
    (b / "db.py").write_text("other")
    assert get(a) != get(b)


def test_extraction_upgrade_is_directional_and_pinned_to_both_contracts(context, monkeypatch):
    m, engine = context
    before, after = m.EXTEND_17
    assert before != after
    pair = {I: before, J: after}
    monkeypatch.setitem(m.compatible.__globals__, "contract", pair.__getitem__)
    activate(m)
    m.undo(B)
    assert engine.active[OLD] == "running" and engine.names == {m.ACTIVE: OLD}
    for left, right in [(after, before), (before, B), (A, after)]:
        pair.update({I: left, J: right})
        with pytest.raises(m.Failed, match="Storage changes"):
            m.compatible(I, J)


@pytest.mark.skipif(os.name == "nt", reason="Linux release inputs use LF line endings")
def test_extraction_storage_contract_matches_packaged_sources(context):
    m, _ = context
    code = m.CONTRACT.replace("'/opt/shiwen/runtime/shiwen'", repr(str(HERE.parents[1] / "shiwen")))
    actual = subprocess.check_output([sys.executable, "-I", "-B", "-c", code], text=True)
    assert actual.strip() == m.EXTEND_17[1]


@pytest.mark.skipif(os.name == "nt", reason="Linux NAS backup permissions")
def test_export_verification_rejects_stale_invalid_or_substituted_files(context, tmp_path):
    m, _ = context
    code = m.CHECK_BACKUP.replace("'/state/private'", repr(str(tmp_path)))

    def check():
        return subprocess.run(
            [sys.executable, "-I", "-B", "-c", code, BACKUP], capture_output=True, check=False
        )

    file = tmp_path / BACKUP
    file.write_bytes(b"bad" * 100)
    file.chmod(0o600)
    assert check().returncode
    data = b"SHIWEN\x01" + b"x" * 100
    file.write_bytes(data)
    assert check().stdout.strip() == hashlib.sha256(data).hexdigest().encode()
    file.chmod(0o644)
    assert check().returncode
    file.chmod(0o600)
    os.utime(file, (1, 1))
    assert check().returncode
    file.rename(tmp_path / "separate")
    try:
        file.symlink_to(tmp_path / "separate")
    except OSError:
        return
    assert check().returncode


def test_preflight_does_not_launch_or_stop_containers(context, tmp_path, monkeypatch):
    m, e = context
    monkeypatch.chdir(tmp_path)
    Path("SHA256SUMS").write_text("release")
    expected = hashlib.sha256(b"release").hexdigest()
    monkeypatch.setitem(
        m.main.__globals__, "owned", lambda labels: expected if labels[m.RELEASE] == B else A
    )
    m.main("update-check", expected, J)
    assert not e.operations
    with pytest.raises(m.Failed):
        m.main("update-check", B, J)
    assert not e.operations


def test_stage_verification_fails_before_stop(context):
    m, e = context
    e.predecessor = "7" * 64
    with pytest.raises(m.Failed):
        activate(m)
    assert e.names == {m.ACTIVE: OLD} and e.active[OLD] == "running"
    assert e.operations == ["create", "rm"]


def test_recovery_reuses_previously_checked_image_ids(context):
    m, e = context
    e.armed = "validate"
    with pytest.raises(m.Failed, match="restored"):
        activate(m)
    assert sum(m.CONTRACT in cmd for cmd in e.inputs) == 2
    assert e.names == {m.ACTIVE: OLD}


def test_automatic_recovery_refuses_changed_identity(context):
    m, e = context
    activate(m)
    before = e.operations.copy()
    with pytest.raises(m.Failed):
        m.undo(B, verified=(OLD, I, "0" * 64, J))
    assert e.operations == before


def test_current_release_check_uses_label_only_on_legacy_installation(context, tmp_path):
    m, _ = context
    marker = tmp_path / "current-release"
    code = m.CHECK_RELEASE.replace("'/state/private/current-release'", repr(str(marker)))

    def accepts(release):
        return (
            subprocess.run(
                [sys.executable, "-I", "-B", "-c", code, release, A], check=False, capture_output=True
            ).returncode
            == 0
        )

    assert accepts(A) and not accepts(B)
    marker.write_text(B)
    assert not accepts(A) and accepts(B)
    marker.write_text("")
    assert not accepts(A) and not accepts(B)


@pytest.mark.skipif(os.name == "nt", reason="Linux shell entry point")
def test_shell_help_and_invalid_calls_need_no_engine():
    for args, code in (
        (["--help"], 0),
        (["update"], 2),
        (["update", A, BACKUP], 2),
        (["finalize-update", A], 2),
        (["undo-update", A], 2),
    ):
        run = subprocess.run(
            ["/bin/sh", str(HERE / "deploy.sh"), *args],
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            check=False,
        )
        assert run.returncode == code
        if not code:
            for cmd in (
                "update-check",
                "undo-update",
                "finalize-update",
                "update CURRENT BACKUP SHA256",
            ):
                assert cmd.encode() in run.stdout
