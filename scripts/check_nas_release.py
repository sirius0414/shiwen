"""Exercise a packaged NAS server on a disposable, empty GitHub-hosted Ubuntu runner.

Run from inside the unpacked package. The workflow must verify the archive
and cache its pinned base image first. No repository secrets are needed.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import secrets
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from http.client import HTTPConnection
from pathlib import Path

ENGINE = ("docker", "-H", "unix:///var/run/docker.sock")
NAME = "shiwen-server"
VOLUME = "shiwen-library"
SERVICE = "./deploy.sh"
FILES = {
    "ARCH",
    "Dockerfile",
    "README.md",
    "README.zh-CN.md",
    "deploy.sh",
    "runner.py",
    "server.tar.gz",
    "update.py",
}
QUESTION = "Why does a prism separate colors?"
ANSWER = "The index of refraction depends on wavelength."
PROMPT = b"characters) "


class Refused(Exception):
    """Only static, public diagnostics may be printed in a workflow log."""


def require(condition, reason="Unexpected test result"):
    if not condition:
        raise Refused(reason)


def stage(label):
    print("NAS rehearsal · " + label, flush=True)


def hosted_runner():
    env = os.environ
    require(
        sys.argv[1:] == ["--github-hosted"]
        and sys.platform == "linux"
        and sys.version_info >= (3, 11)
        and os.geteuid() != 0
        and env.get("GITHUB_ACTIONS") == "true"
        and env.get("CI") == "true"
        and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and env.get("RUNNER_OS") == "Linux"
        and env.get("RUNNER_ARCH") in {"X64", "ARM64"}
        and env.get("GITHUB_SERVER_URL") == "https://github.com"
        and env.get("GITHUB_RUN_ID", "").isdigit()
        and env.get("ImageOS", "").startswith("ubuntu")
        and not env.get("ACT")
        and not env.get("DOCKER_HOST")
        and not env.get("DOCKER_CONTEXT"),
        "A disposable GitHub-hosted Ubuntu VM with Python 3.11+ is required",
    )
    import pwd

    user = pwd.getpwuid(os.geteuid())
    root = Path("/home/runner/work")
    scratch = Path(env["RUNNER_TEMP"]).resolve(strict=True)
    workspace = Path(env["GITHUB_WORKSPACE"]).resolve(strict=True)
    require(
        user.pw_name == "runner"
        and user.pw_dir == str(root.parent)
        and scratch == root / "_temp"
        and root in workspace.parents
        and Path(__file__).resolve().is_relative_to(workspace)
        and (scratch in Path.cwd().parents or workspace in Path.cwd().parents),
        "Unexpected workspace or account",
    )
    return scratch


def checksum(folder):
    require({p.name for p in folder.iterdir()} == FILES | {"SHA256SUMS"}, "Unexpected package layout")
    require(all(p.is_file() and not p.is_symlink() for p in folder.iterdir()), "Unsafe package member")
    lines = []
    for name in sorted(FILES):
        with (folder / name).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        lines.append(f"{digest}  {name}\n")
    return "".join(lines).encode("ascii")


def prepare(target, previous):
    manifest = checksum(target)
    require((target / "SHA256SUMS").read_bytes() == manifest, "Invalid package checksums")
    shutil.copytree(target, previous)
    # Same database and program, two genuinely different release and image identities.
    with (previous / "README.md").open("a", encoding="utf-8") as readme:
        readme.write("\nTemporary predecessor for the deployment rehearsal.\n")
    before = checksum(previous)
    (previous / "SHA256SUMS").write_bytes(before)
    require(before != manifest)
    return hashlib.sha256(before).hexdigest(), hashlib.sha256(manifest).hexdigest()


def run(folder, *args, reject=False):
    result = subprocess.run(
        args, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=480, check=False
    )
    if (result.returncode != 0) != reject:
        if args[0] == SERVICE:
            # Only the fixed action name is public. Never log raw stdout or stderr.
            raise Refused(f"deploy.sh {args[1]} returned {result.returncode}")
        raise Refused("Unexpected local Docker command status")
    return result.stdout + (result.stderr if reject else b"")


def docker(*args):
    return run(Path.cwd(), *ENGINE, *args)


def terminal(folder, args, *, prompts=(), phrase=b"", reject=False):
    """Feed only a fresh in-memory passphrase after each hidden-input prompt."""
    import pty

    master, slave = pty.openpty()
    output = bytearray()
    end = time.monotonic() + 120
    try:
        with subprocess.Popen(
            args, cwd=folder, stdin=slave, stdout=slave, stderr=slave, start_new_session=True
        ) as proc:
            os.close(slave)
            slave = None
            cursor = 0
            try:
                while True:
                    available = select.select([master], [], [], max(0, end - time.monotonic()))[0]
                    require(available and time.monotonic() < end, "Interactive command timed out")
                    try:
                        data = os.read(master, 8192)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not data:
                        break
                    output.extend(data)
                    require(len(output) < 131072, "Unexpected terminal output size")
                    if prompts and (pos := output.find(prompts[0], cursor)) >= 0:
                        cursor = pos + len(prompts[0])
                        prompts = prompts[1:]
                        require(phrase and os.write(master, phrase + b"\n") == len(phrase) + 1)
                require(
                    (proc.wait(timeout=10) != 0) == reject and not prompts, "Interactive command failed"
                )
                require(not phrase or phrase not in output, "Terminal unexpectedly echoed input")
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)
    return bytes(output)


def request(path, data=None, *, cookie="", token=""):
    headers = {"X-Shiwen": "1", "Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    if token:
        headers["Authorization"] = "Bearer " + token
    conn = HTTPConnection("127.0.0.1", 8765, timeout=15)
    try:
        body = json.dumps(data).encode() if data is not None else None
        conn.request("GET" if body is None else "POST", path, body, headers)
        response = conn.getresponse()
        require(200 <= response.status < 300, "Loopback HTTP request failed")
        return json.loads(response.read()), response.getheader("Set-Cookie", "").partition(";")[0]
    finally:
        conn.close()


def seed(folder):
    setup = terminal(folder, [SERVICE, "setup-code"]).strip()
    require(re.fullmatch(rb"[A-Za-z0-9_-]{43}", setup), "Unexpected initial setup code format")
    result, cookie = request(
        "/api/setup", {"code": setup.decode(), "password": secrets.token_urlsafe(32)}
    )
    require(result["authenticated"] and cookie)
    stop = int(time.time()) - 1
    start = stop - 300
    scope, _ = request(
        "/api/scopes",
        {
            "personal": True,
            "kind": "codex",
            "account": "Synthetic",
            "workspace": "Science",
            "project": "Optics",
            "label": "Prism",
            "first_at": start,
            "retention": "body",
            "allow_model": False,
        },
        cookie=cookie,
    )
    device, _ = request(
        "/api/devices",
        {"label": "Test device", "permissions": ["sync"], "scope_ids": [scope["id"]]},
        cookie=cookie,
    )
    pair, _ = request("/api/device/pair", {"code": device["code"]})
    common = {"personal": True, "thread_id": "optics"}
    batch = {
        "batch_id": "prism",
        "scope_id": scope["id"],
        "revision": scope["revision"],
        "start": start,
        "stop": stop,
        "status": "success",
        "messages": [
            {**common, "role": "user", "message_id": "q", "text": QUESTION, "sent_at": start + 1},
            {
                **common,
                "role": "assistant",
                "message_id": "a",
                "parent_id": "q",
                "text": ANSWER,
                "sent_at": start + 2,
            },
        ],
    }
    reply, _ = request("/api/device/ingest", batch, token=pair["token"])
    require(reply["accepted"] == 2)
    second, _ = request(
        "/api/devices",
        {"label": "Another device", "permissions": ["sync"], "scope_ids": [scope["id"]]},
        cookie=cookie,
    )
    other, _ = request("/api/device/pair", {"code": second["code"]})
    repeated, _ = request("/api/device/ingest", batch, token=other["token"])
    require(repeated["accepted"] == 0 and repeated["duplicates"] == 2)
    return cookie, pair["token"], batch


def exercise_learning(cookie):
    # Only the browser session is used here. The collector has no review permission.
    deadline = time.monotonic() + 60
    while True:
        rows, _ = request("/api/knowledge", {}, cookie=cookie)
        if rows["total"]:
            break
        require(time.monotonic() < deadline, "Rule extraction timed out")
        time.sleep(0.5)
    require(rows["total"] == 1)
    (item,) = rows["items"]
    kid, version = item["id"], item["version_id"]
    require(item["answer"] == ANSWER and item["source"] == "codex" and item["eligible"])
    detail, _ = request("/api/knowledge/" + kid, cookie=cookie)
    (question,) = detail["questions"]
    require(question["text"] == QUESTION and question["knowledge_ids"] == [kid])
    for locale in ("zh-CN", "en"):
        wiki, _ = request("/api/wiki?locale=" + locale, cookie=cookie)
        require(any(kid in topic["knowledge_ids"] for topic in wiki["topics"]))
    task, _ = request(
        "/api/review/practice", {"knowledge_id": kid, "version_id": version}, cookie=cookie
    )
    require(task["answer"] is None and task["hint"] is None)
    grade, _ = request(
        "/api/review/" + task["id"],
        {"action": "independent", "version": task["version"]},
        cookie=cookie,
    )
    require(grade["grade"] == "independent" and grade["due"] > grade["answered_at"])
    return kid, version, task["id"], grade["due"]


def verify_learning(cookie, expected):
    kid, version, task, due = expected
    history, _ = request("/api/review/" + kid, cookie=cookie)
    require(history["version_id"] == version and history["graded_days"] == 1)
    (attempt,) = history["reviews"]
    require(attempt["id"] == task and attempt["grade"] == "independent" and attempt["due"] == due)
    questions, _ = request("/api/questions", {}, cookie=cookie)
    require(questions["total"] == 1)


RESTORE = """
umask 077
mkdir -m 700 /tmp/restore
/opt/shiwen/shiwen backup --lang en verify /snapshot
/opt/shiwen/shiwen backup --lang en --db /tmp/restore/rehearsal.db restore /snapshot
python3.12 -I -S -B -c "$1" "$2" "$3"
"""
RESTORED = """
import sqlite3, sys
db = sqlite3.connect('file:/tmp/restore/rehearsal.db?mode=ro', uri=True)
def query(sql):
    return db.execute(sql).fetchall()
checks = (
    query('PRAGMA quick_check') == [('ok',)],
    not query('PRAGMA foreign_key_check'),
    query('SELECT enabled, paused, allow_model FROM scopes') == [(0, 1, 0)],
    not query("SELECT 1 FROM local_config WHERE key='password'"),
    not query('SELECT 1 FROM devices'),
    query("SELECT grade FROM review_attempts WHERE grade IS NOT NULL") == [('independent',)],
    query('SELECT text FROM revisions ORDER BY text') == sorted((x,) for x in sys.argv[1:]),
)
db.close()
raise SystemExit(not all(checks))
"""


def backup_and_restore(folder, scratch, image):
    phrase = secrets.token_urlsafe(32).encode()
    output = terminal(
        folder,
        [SERVICE, "backup"],
        prompts=(PROMPT, b"Repeat the passphrase "),
        phrase=phrase,
    )
    require(b"Encrypted backup saved and checked." in output)
    names = set(re.findall(rb"shiwen-[0-9]{8}T[0-9]{6}Z\.backup", output))
    require(len(names) == 1)
    name = names.pop().decode("ascii")
    snapshot = scratch / "export"
    with snapshot.open("xb") as stream:
        stream.write(docker("exec", NAME, "cat", "/state/private/" + name))
    with snapshot.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    stage("Verify the export and restore into isolated memory-backed storage")
    # Only the exported file is mounted. Use its unprivileged owner for read access.
    output = terminal(
        folder,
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
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,size=128m",
            "--env",
            "HOME=/tmp/restore",
            "--mount",
            f"type=bind,src={snapshot},dst=/snapshot,readonly",
            "--entrypoint",
            "/bin/sh",
            image,
            "-ec",
            RESTORE,
            "check-restore",
            RESTORED,
            QUESTION,
            ANSWER,
        ],
        prompts=(PROMPT, PROMPT),
        phrase=phrase,
    )
    require(b"In-memory restore and integrity checks passed." in output and b"Restored." in output)
    return name, digest, phrase


def active(folder, release, session=None, *, seen=1):
    report = run(folder, SERVICE, "status")
    require(release.encode() in report.splitlines(), "Incorrect active release")
    (info,) = json.loads(docker("container", "inspect", NAME))
    cid = info["Id"]
    require(info["State"]["Running"] and re.fullmatch(r"[0-9a-f]{64}", cid))
    require(info["Config"]["Labels"]["org.shiwen.release"] == release)
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", info["Image"]))
    mounts = [m for m in info["Mounts"] if m["Type"] == "volume"]
    require(len(mounts) == 1 and mounts[0]["Name"] == VOLUME and mounts[0]["Destination"] == "/state")
    require(len(docker("container", "ls", "-aq", "--filter", "volume=" + VOLUME).split()) == seen)
    require(docker("container", "ls", "-q", "--no-trunc").decode().split() == [cid])
    require(request("/health")[0] == {"status": "ok"})
    if session:
        cookie, token, batch, learning = session
        settings, _ = request("/api/settings", cookie=cookie)
        require([s["id"] for s in settings["scopes"]] == [batch["scope_id"]])
        require(settings["scopes"][0]["allow_model"] is False)
        # Replaying the same receipt checks that access and idempotency survive the switch.
        reply, _ = request("/api/device/ingest", batch, token=token)
        require(reply["accepted"] == 2)
        verify_learning(cookie, learning)
    return cid, info["Image"], info["State"]["StartedAt"]


def exercise(scratch):
    target = Path.cwd()
    previous = scratch / "previous"
    before, after = prepare(target, previous)
    stage("Require a clean local engine and a cached base image")
    require(not docker("container", "ls", "-aq").strip(), "Engine contains containers")
    require(not docker("volume", "ls", "-q").strip(), "Engine contains volumes")
    require(not docker("image", "ls", "-q", "shiwen-nas").strip(), "Existing NAS image")
    base = (target / "Dockerfile").read_text().splitlines()[0].removeprefix("FROM ")
    require(re.fullmatch(r"docker.io/library/python:3\.12-slim-bookworm@sha256:[0-9a-f]{64}", base))
    docker("image", "inspect", base)

    stage("Install the synthetic predecessor")
    run(previous, SERVICE, "check")
    run(previous, SERVICE, "install")
    original = active(previous, before)
    stage("Pair two independent devices and deduplicate a conversation")
    cookie, token, batch = seed(previous)
    stage("Check extraction, evidence, bilingual wiki and scheduling in a browser session")
    session = cookie, token, batch, exercise_learning(cookie)
    verify_learning(cookie, session[3])
    stage("Create and export a protected backup")
    name, digest, phrase = backup_and_restore(previous, scratch, original[1])

    stage("Check the candidate and prove a bad backup digest cannot stop the server")
    report = run(target, SERVICE, "update-check")
    require(before.encode() in report and after.encode() in report)
    bad = ("0" if digest[0] != "0" else "1") + digest[1:]
    output = run(target, SERVICE, "update", before, name, bad, reject=True)
    require(b"Backup digest mismatch." in output)
    require(active(previous, before, session) == original)

    stage("Reject an incorrect backup passphrase before stopping the active server")
    switch = (SERVICE, "update", before, name, digest)
    refusal = terminal(
        target, switch, prompts=(PROMPT,), phrase=secrets.token_urlsafe(32).encode(), reject=True
    )
    require(b"Restore check failed. Service unchanged." in refusal)
    require(active(previous, before, session) == original)

    stage("Update and verify service and device access")
    terminal(target, switch, prompts=(PROMPT,), phrase=phrase)
    candidate = active(target, after, session, seen=2)
    require(candidate[0] != original[0] and candidate[1] != original[1])
    stage("Undo and verify the original container")
    run(target, SERVICE, "undo-update")
    require(active(previous, before, session)[:2] == original[:2])
    stage("Update again")
    terminal(target, switch, prompts=(PROMPT,), phrase=phrase)
    candidate = active(target, after, session, seen=2)
    stage("Finalize and verify the release marker")
    run(target, SERVICE, "finalize-update")
    require(active(target, after, session) == candidate)
    require(docker("exec", NAME, "cat", "/state/private/current-release").decode() == after)
    run(target, SERVICE, "stop")
    # The disposable runner owns cleanup. Never remove a named volume from this script.
    stage("All checks passed")


def main():
    root = hosted_runner()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=root, prefix="nas-rehearsal-") as tmp:
        # Child processes need no checkout credentials, CI tokens or user Docker config.
        os.environ.clear()
        os.environ.update(HOME=tmp, PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8")
        exercise(Path(tmp))


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        sys.exit(str(exc))
    except Exception as exc:  # noqa: BLE001 - keep process and API details private
        sys.exit(f"NAS rehearsal interrupted ({type(exc).__name__})")
