"""Switch one managed NAS container between storage-compatible releases.

Only the program changes. A second stopped container keeps the original volume
attached until the operator has checked the new service. No database is copied,
deleted or restored here. Run through deploy.sh from a verified release.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

ACTIVE = "shiwen-server"
NEXT = ACTIVE + "-next"
OLD = ACTIVE + "-previous"
VOLUME = "shiwen-library"
MOUNT = "/state"
RELEASE = "org.shiwen.release"
PREDECESSOR = "org.shiwen.predecessor"
OWNER = "org.shiwen.nas"
MARKER = "local-v1"
RUNNER = ("python3.12", "-I", "-B", "/opt/runner.py")
ENGINE = ("docker", "-H", "unix:///var/run/docker.sock")
SHA = re.compile(r"[0-9a-f]{64}")

# Compare actual installed migration code and schema files. Even two builds with
# the same user_version can differ in their views, queue format or startup DDL.
CONTRACT = """
from hashlib import sha256
from pathlib import Path
p = Path('/opt/shiwen/runtime/shiwen')
paths = sorted(p.rglob('*.sql')) + [p/'db.py', p/'retrieval/index.py']
if p/'schema.sql' not in paths:
    raise SystemExit(1)
h = sha256()
for item in paths:
    h.update(str(item.relative_to(p)).encode() + b'\\0' + sha256(item.read_bytes()).digest())
print(h.hexdigest())
"""

# The operator supplies the digest of the verified, exported copy. Only read
# a recently created local file with the exact backup naming convention.
CHECK_BACKUP = """
from hashlib import file_digest
from pathlib import Path
import os, stat, sys, time
f = Path('/state/private') / sys.argv[1]
s = f.lstat()
if not (stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size >= 52
        and s.st_uid == os.geteuid() and not s.st_mode & 0o077
        and 0 <= time.time() - s.st_mtime <= 86400):
    raise SystemExit(1)
with f.open('rb') as stream:
    opened = os.fstat(stream.fileno())
    if (opened.st_dev, opened.st_ino) != (s.st_dev, s.st_ino) or stream.read(7) != b'SHIWEN\\x01':
        raise SystemExit(1)
    stream.seek(0)
    value = file_digest(stream, 'sha256').hexdigest()
    last = f.lstat()
    if (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns) != (last.st_dev, last.st_ino, last.st_size, last.st_mtime_ns):
        raise SystemExit(1)
    print(value)
"""


CHECK_RELEASE = """
from pathlib import Path
import sys
f = Path('/state/private/current-release')
if f.is_symlink() or (f.read_text(encoding='ascii') if f.exists() else sys.argv[2]) != sys.argv[1]:
    raise SystemExit(1)
"""


INTERRUPTED = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    subprocess.SubprocessError,
    KeyboardInterrupt,
)


class Failed(Exception):
    pass


def check(value, message="部署状态不匹配，已停止。 Unexpected deployment state."):
    if not value:
        raise Failed(message)


def docker(*args: str, wait: int = 30) -> str:
    proc = subprocess.run(
        [*ENGINE, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=wait, check=False
    )
    check(proc.returncode == 0, "本机容器操作失败。 Local container operation failed.")
    return proc.stdout.decode().strip()


def inspect(kind, name):
    (data,) = json.loads(docker(kind, "inspect", name))
    return data


def owned(labels):
    check(
        isinstance(labels, dict)
        and labels.get(OWNER) == MARKER
        and SHA.fullmatch(labels.get(RELEASE, ""))
    )
    return labels[RELEASE]


def image(image_id):
    check(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id))
    details = inspect("image", image_id)
    check(details["Id"] == image_id)
    return details["Config"]


@dataclass(frozen=True)
class Service:
    name: str
    cid: str
    image: str
    release: str
    previous: str
    running: bool


def check_mounts(host, actual):
    # The effective mount list alone omits volume subpaths and inherited
    # mounts on some engines. Validate both configuration and resolved state.
    declared = host.get("Mounts") or []
    check(len(declared) == 1 and not host.get("Binds") and not host.get("VolumesFrom"))
    spec = declared[0]
    options = spec.get("VolumeOptions") or {}
    check(
        spec["Type"] == "volume"
        and spec["Source"] == VOLUME
        and spec["Target"] == MOUNT
        and not spec.get("ReadOnly")
        and not any(value for key, value in options.items() if key != "NoCopy")
    )
    temp = host.get("Tmpfs") or {}
    check(set(temp) == {"/tmp"})
    flags = set(temp["/tmp"].split(","))
    check(
        len(flags) == 5
        and {"rw", "nosuid", "nodev", "noexec"} <= flags
        and flags.intersection({"size=128m", "size=134217728"})
    )
    mounts = [m for m in actual if not (m["Type"] == "tmpfs" and m["Destination"] == "/tmp")]
    check(len(mounts) == 1)
    mount = mounts[0]
    check(
        mount["Type"] == "volume"
        and mount["Name"] == VOLUME
        and mount["Destination"] == MOUNT
        and mount["RW"]
    )


def service(name):
    details = inspect("container", name)
    config = details["Config"]
    labels = config["Labels"]
    release = owned(labels)
    base = image(details["Image"])
    host = details["HostConfig"]
    # Fail closed on a customized service. Never silently drop additional mounts,
    # environment settings, entry points, or port mappings at replacement.
    check(
        details["Name"] == "/" + name
        and SHA.fullmatch(details["Id"])
        and owned(base["Labels"]) == release
        and config["Entrypoint"] == list(RUNNER)
        and config["Cmd"] == ["serve"]
        and config["User"] == "65532:65532"
        and sorted(config["Env"]) == sorted(base["Env"])
        and host["NetworkMode"] == "host"
        and host["RestartPolicy"]["Name"] == "unless-stopped"
        and host["ReadonlyRootfs"]
        and not host["Privileged"]
        and not host["PortBindings"]
        and not host["CapAdd"]
        and set(host["CapDrop"] or ()).intersection({"ALL", "CAP_ALL"})
        and any(
            opt in {"no-new-privileges", "no-new-privileges=true", "no-new-privileges:true"}
            for opt in host["SecurityOpt"] or ()
        )
    )
    check_mounts(host, details["Mounts"])
    state = details["State"]
    check(state["Status"] in {"running", "created", "exited", "restarting"})
    return Service(
        name,
        details["Id"],
        details["Image"],
        release,
        labels.get(PREDECESSOR, ""),
        state["Running"] or state["Status"] == "restarting",
    )


def snapshot():
    volume = inspect("volume", VOLUME)
    owned(volume["Labels"])
    check(volume["Name"] == VOLUME and volume["Driver"] == "local" and not volume["Options"])
    names = set(docker("container", "ls", "-a", "--format", "{{.Names}}").splitlines())
    managed = {name: service(name) for name in (ACTIVE, OLD, NEXT) if name in names}
    attached = set(
        docker("container", "ls", "-aq", "--no-trunc", "--filter", f"volume={VOLUME}").split()
    )
    check({s.cid for s in managed.values()} == attached)
    check(sum(int(s.running) for s in managed.values()) <= 1)
    return managed


def ready(cid):
    for _ in range(45):
        try:
            docker("exec", cid, *RUNNER, "health", wait=10)
            return
        except Failed:
            if docker("inspect", "-f", "{{.State.Status}}", cid) != "running":
                break
            time.sleep(1)
    raise Failed("服务未就绪。 Service not ready.")


def single():
    services = snapshot()
    check(set(services) == {ACTIVE}, "请先检查未完成的更新。 Check the outstanding update first.")
    old = services[ACTIVE]
    check(old.running)
    ready(old.cid)
    origin = owned(inspect("volume", VOLUME)["Labels"])
    docker("exec", old.cid, "python3.12", "-I", "-S", "-B", "-c", CHECK_RELEASE, old.release, origin)
    return old


def contract(image_id):
    value = docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--entrypoint",
        "python3.12",
        image_id,
        "-I",
        "-S",
        "-B",
        "-c",
        CONTRACT,
    )
    check(SHA.fullmatch(value))
    return value


# Reviewed additive change to schema 17. Both digests cover all SQL and startup DDL.
# The old program can reopen the same library. It ignores the new local-only tables.
EXTEND_17 = (
    "851ceb330e650362cf67e7334e408353494e66b40932635b95b0be3968f6ef66",
    "32e251d273766c37a31ece687e73211a58c3ff38dfce5ae0e18691b9102cc9c0",
)


def compatible(first, second):
    prior, candidate = contract(first), contract(second)
    check(
        prior == candidate or (prior, candidate) == EXTEND_17,
        "存储结构或迁移代码变化，需单独迁移。 Storage changes require a separate migration.",
    )


def pair(release):
    services = snapshot()
    check(set(services) in ({ACTIVE, NEXT}, {OLD, NEXT}, {OLD, ACTIVE}))
    prior = services[OLD] if OLD in services else services[ACTIVE]
    candidate = services[NEXT] if NEXT in services else services[ACTIVE]
    check(candidate.release == release and prior.release != release and candidate.previous == prior.cid)
    return prior, candidate


def validate_backup(cid, filename, digest):
    check(re.fullmatch(r"shiwen-[0-9]{8}T[0-9]{6}Z\.backup", filename) and SHA.fullmatch(digest))
    check(
        docker("exec", cid, "python3.12", "-I", "-S", "-B", "-c", CHECK_BACKUP, filename, wait=3600)
        == digest,
        "备份摘要不匹配。 Backup digest mismatch.",
    )


def export_snapshot(cid, filename, digest, path):
    """Make only the verified ciphertext available to the restore container."""
    # The temporary directory stays private to the operator. The container
    # receives a single file, never the directory or the running service's volume.
    check("," not in str(path) and path.is_absolute())
    with path.open("xb+") as stream:
        os.fchmod(stream.fileno(), 0o600)
        result = subprocess.run(
            [*ENGINE, "exec", cid, "cat", "/state/private/" + filename],
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=3600,
        )
        check(result.returncode == 0)
        stream.seek(0)
        checksum = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
        check(checksum.hexdigest() == digest, "副本摘要不匹配。 Snapshot digest mismatch.")
        # The NAS image runs as 65532. A non-root Docker operator can instead
        # bind a private file under their own numeric identity.
        if os.geteuid() == 0:
            os.fchown(stream.fileno(), 65532, 65532)
        os.fchmod(stream.fileno(), 0o400)
        info = os.fstat(stream.fileno())
    check(info.st_uid != 0)
    return f"{info.st_uid}:{info.st_gid}"


def rehearse(image_id, cid, filename, digest):
    """Restore in memory with the candidate before any service interruption."""
    check(
        sys.stdin.isatty() and sys.stdout.isatty(),
        "恢复检查需要交互终端。 Interactive terminal required for restore verification.",
    )
    with tempfile.TemporaryDirectory(prefix="shiwen-verify-") as folder:
        snapshot = Path(folder).resolve() / "snapshot"
        user = export_snapshot(cid, filename, digest, snapshot)
        verify_snapshot(image_id, snapshot, user)


def verify_snapshot(image_id, snapshot, user):
    language = "zh-CN" if os.environ.get("LANG", "").lower().startswith("zh") else "en"
    print("请在本机输入备份密语以测试恢复。 Enter the backup passphrase to test recovery.", flush=True)
    result = subprocess.run(
        [
            *ENGINE,
            "run",
            "--rm",
            "-it",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,size=128m",
            "--user",
            user,
            "--env",
            "HOME=/tmp/restore",
            "--mount",
            f"type=bind,src={snapshot},dst=/snapshot,readonly",
            "--entrypoint",
            "/opt/shiwen/shiwen",
            image_id,
            "backup",
            "--lang",
            language,
            "verify",
            "/snapshot",
        ],
        check=False,
        timeout=3600,
    )
    check(result.returncode == 0, "恢复检查失败，原服务未停。 Restore check failed. Service unchanged.")


def stage(prior, image_id, release):
    return docker(
        "create",
        "--name",
        NEXT,
        "--network",
        "host",
        "--label",
        f"{OWNER}={MARKER}",
        "--label",
        f"{RELEASE}={release}",
        "--label",
        f"{PREDECESSOR}={prior.cid}",
        "--restart",
        "unless-stopped",
        "--stop-timeout",
        "40",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=128m",
        "--mount",
        f"type=volume,src={VOLUME},dst={MOUNT},volume-nocopy",
        "--log-driver",
        "json-file",
        "--log-opt",
        "max-size=4m",
        "--log-opt",
        "max-file=3",
        image_id,
    )


def volume_command(image_id, *args, readonly=False):
    mount = f"type=volume,src={VOLUME},dst={MOUNT},volume-nocopy" + (",readonly" if readonly else "")
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=128m",
        "--mount",
        mount,
        image_id,
        *args,
        wait=3600,
    )


@contextmanager
def during_handover():
    # After the last terminal prompt, losing the SSH session must not strand
    # a stopped container. Keep the deployment lock through health or recovery.
    hangup = getattr(signal, "SIGHUP", None)
    if hangup is None:
        yield
        return
    previous = signal.signal(hangup, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(hangup, previous if previous is not None else signal.SIG_DFL)


@during_handover()
def undo(release, verified=None):
    prior, candidate = pair(release)
    if verified is None:
        compatible(prior.image, candidate.image)
    else:
        check(verified == (prior.cid, prior.image, candidate.cid, candidate.image))
    if candidate.running:
        docker("stop", candidate.cid, wait=90)
    if candidate.name == ACTIVE:
        docker("rename", candidate.cid, NEXT)
    if prior.name != ACTIVE:
        docker("rename", prior.cid, ACTIVE)
    if not prior.running:
        docker("start", prior.cid)
    ready(prior.cid)
    volume_command(candidate.image, "set-release", prior.release)
    old, new = pair(release)
    check(old.cid == prior.cid and old.running and new.cid == candidate.cid and not new.running)
    docker("rm", new.cid)
    print("已恢复原程序，数据卷未替换。 Previous program restored on the same volume.")


@during_handover()
def finish(release):
    prior, candidate = pair(release)
    check(candidate.name == ACTIVE and not prior.running and candidate.running)
    ready(candidate.cid)
    compatible(prior.image, candidate.image)
    volume_command(candidate.image, "set-release", release)
    old, new = pair(release)
    check(old == prior and new == candidate)
    docker("rm", prior.cid)
    print("更新已确认，已移除旧容器。 Update finalized. Previous container removed.")


def switch(release, image_id, expected, filename, digest):
    prior = single()
    check(prior.release == expected and prior.release != release)
    check(owned(image(image_id)["Labels"]) == release)
    compatible(prior.image, image_id)
    validate_backup(prior.cid, filename, digest)
    rehearse(image_id, prior.cid, filename, digest)
    # The interactive restore may have taken time. Require the same file and service again.
    validate_backup(prior.cid, filename, digest)
    check(single() == prior)
    handover(prior, image_id, release)


@during_handover()
def handover(prior, image_id, release):
    staged = stage(prior, image_id, release)
    check(SHA.fullmatch(staged) and staged != prior.cid)
    try:
        old, new = pair(release)
        check(old == prior and new.cid == staged and new.image == image_id and not new.running)
    except (Failed, *INTERRUPTED):
        # The non-forced removal can touch only the container we just created.
        docker("rm", staged)
        raise
    try:
        docker("stop", prior.cid, wait=90)
        volume_command(image_id, "validate", readonly=True)
        docker("rename", prior.cid, OLD)
        docker("rename", staged, ACTIVE)
        docker("start", staged)
        ready(staged)
        old, new = pair(release)
        check(old.cid == prior.cid and not old.running and new.cid == staged and new.running)
    except (Failed, *INTERRUPTED):
        undo(release, verified=(prior.cid, prior.image, staged, image_id))
        raise Failed("更新失败，已恢复原程序。 Update failed. Previous program restored.") from None
    print("更新已就绪，请核对后确认或撤销。 Service ready. Verify, then finalize or undo.")


def main(action, release, image_id="", *params):
    check(hashlib.sha256(Path("SHA256SUMS").read_bytes()).hexdigest() == release)
    if action == "undo-update":
        undo(release)
    elif action == "finalize-update":
        finish(release)
    elif action == "update-check":
        prior = single()
        check(prior.release != release, "已有该版本。 Already on this release.")
        check(owned(image(image_id)["Labels"]) == release)
        compatible(prior.image, image_id)
        print("当前版本 · Active release", prior.release)
        print("目标版本 · Target release", release)
    elif action == "update":
        switch(release, image_id, *params)
    else:
        raise Failed("操作无效。 Unknown action.")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Failed as exc:
        sys.exit(str(exc))
    except INTERRUPTED:
        sys.exit("操作中断，请检查容器状态。 Operation interrupted. Inspect container state.")
