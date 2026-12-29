"""Run a disposable pytest project to check cleanup across process boundaries."""

import os
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

PROBE = """
import os
import sys
import tempfile
from pathlib import Path

def test_probe(tmp_path, tmp_path_factory):
    mode = os.environ["PROBE"]
    (tmp_path / "sample.db").write_bytes(b"synthetic")
    if mode == "explicit":
        (tmp_path_factory.getbasetemp() / "session").touch()
    else:
        root = Path(".shiwen-pytest").resolve()
        run = root / tmp_path.relative_to(root).parts[0]
        scratch = Path(tempfile.gettempdir()).resolve()
        assert scratch.is_relative_to(run)
        (scratch / "scratch").touch()
    Path("ready").touch()
    if mode == "wait":
        sys.stdin.read(1)
        assert (tmp_path / "sample.db").is_file()
    assert mode != "fail"

def test_after_probe(tmp_path_factory):
    if os.environ["PROBE"] != "fail":
        assert not list(tmp_path_factory.getbasetemp().rglob("sample.db"))
"""


@pytest.fixture
def launch(tmp_path):
    for name in ("conftest.py", "pyproject.toml"):
        shutil.copyfile(Path(__file__).resolve().parents[1] / name, tmp_path / name)
    (tmp_path / "test_probe.py").write_text(PROBE)
    ready = tmp_path / "ready"

    @contextmanager
    def start(mode, *options):
        ready.unlink(missing_ok=True)
        caller = tmp_path / f"caller-{time.monotonic_ns()}"
        caller.mkdir()
        sentinel = caller / "keep"
        sentinel.touch()
        env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH"}}
        for key in ("HOME", "USERPROFILE", "CFFIXED_USER_HOME", "TMPDIR", "TEMP", "TMP"):
            env[key] = str(caller)
        env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PROBE=mode, PYTHONNOUSERSITE="1")
        cmd = [sys.executable, "-B", "-m", "pytest", "-s", "-p", "no:cacheprovider", "test_probe.py"]
        with subprocess.Popen([*cmd, *options], cwd=tmp_path, env=env, stdin=subprocess.PIPE) as child:
            try:
                if mode != "invalid":
                    deadline = time.monotonic() + 20
                    while child.poll() is None and not ready.exists():
                        assert time.monotonic() < deadline, "probe did not start"
                        time.sleep(0.02)
                    assert ready.exists()
                yield child
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=10)
        assert sentinel.is_file()

    return start


@pytest.mark.parametrize(("mode", "status"), [("pass", 0), ("fail", 1)])
def test_session_cleanup(tmp_path, launch, mode, status):
    with launch(mode) as child:
        assert child.wait(timeout=20) == status
    assert not list((tmp_path / ".shiwen-pytest").glob("*"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_interrupted_session_cleanup(tmp_path, launch, name):
    signum = getattr(signal, name)
    if signal.getsignal(signum) == signal.SIG_IGN:
        pytest.skip("signal ignored by the caller")
    with launch("wait") as child:
        child.send_signal(signum)
        assert child.wait(timeout=20) != 0
    assert not list((tmp_path / ".shiwen-pytest").glob("*"))


def test_next_session_recovers_only_the_dead_peer(tmp_path, launch):
    root = tmp_path / ".shiwen-pytest"
    root.mkdir(mode=0o700)
    unknown = root / ("run-" + "a" * 24)
    unknown.mkdir(mode=0o700)
    marker = unknown.with_suffix(".lock")
    marker.write_bytes(b"unrelated")
    (unknown / "keep").touch()
    with launch("wait") as live:
        [sample] = root.rglob("sample.db")
        with launch("wait") as dead:
            dead.kill()
            dead.wait(timeout=10)
        assert len(list(root.rglob("sample.db"))) == 2
        with launch("pass") as child:
            assert child.wait(timeout=20) == 0
        assert list(root.rglob("sample.db")) == [sample]
        live.communicate(timeout=20)
        assert live.returncode == 0
    assert set(root.iterdir()) == {unknown, marker}
    assert marker.read_bytes() == b"unrelated"
    assert (unknown / "keep").is_file()


def test_explicit_basetemp_is_left_to_pytest(tmp_path, launch):
    with launch("explicit", "--basetemp=chosen") as child:
        assert child.wait(timeout=20) == 0
    assert (tmp_path / "chosen" / "session").is_file()


@pytest.mark.skipif(os.name != "posix", reason="requires directory symlinks")
def test_managed_root_cannot_be_a_symlink(tmp_path, launch):
    target = tmp_path / "other"
    target.mkdir(mode=0o700)
    (tmp_path / ".shiwen-pytest").symlink_to(target, target_is_directory=True)
    with launch("invalid") as child:
        assert child.wait(timeout=20) == pytest.ExitCode.USAGE_ERROR
    assert not list(target.iterdir())
