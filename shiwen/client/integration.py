"""An opt-in Codex project registration containing no credentials, identifiers or paths."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import sysconfig
from pathlib import Path

from .bindings import binding, enabled, permitted, project_directory, verify_identity
from .codex import CodexUnavailable
from .codex.identity import project_key
from .errors import ClientError
from .plan import Plan
from .state import DeviceState

_COMMAND = {"type": "command", "command": "shiwen-client hook --bound", "timeout": 3}
_HOOKS = {
    "SessionStart": [{"matcher": "startup", "hooks": [_COMMAND]}],
    "UserPromptSubmit": [{"hooks": [_COMMAND]}],
}
# Only the encrypted local device state binds a scope.
_FILES = {
    ".gitignore": b"/.gitignore\n/hooks.json\n/config.toml\n",
    "hooks.json": (json.dumps({"hooks": _HOOKS}, indent=2) + "\n").encode(),
    "config.toml": b'[mcp_servers.shiwen]\ncommand = "shiwen-client"\nargs = ["mcp", "--bound"]\n',
}
_FORMAT = 1


def _files(*, mcp: bool) -> dict[str, bytes]:
    if mcp:
        return _FILES
    return {".gitignore": b"/.gitignore\n/hooks.json\n", "hooks.json": _FILES["hooks.json"]}


def installed_scope(state: DeviceState, project: Path) -> str:
    matches = []
    for sid, record in state.all("integration"):
        if record.get("active") is True and record.get("version") == _FORMAT:
            local = state.get("binding", sid)
            if local and local["target"]["kind"] == "codex" and Path(local["directory"]) == project:
                matches.append(sid)
    if len(matches) != 1:
        raise ClientError("scope_denied")
    return matches[0]


def _program(name: str, project: Path) -> Path:
    location = shutil.which(name)
    if not location or not Path(location).is_absolute():
        raise ClientError("integration_command")
    program = Path(location).resolve(strict=True)
    if program.is_relative_to(project) or not program.is_file():
        raise ClientError("integration_command")
    return program


def _check_command(project: Path) -> None:
    cmd = "shiwen-client"
    executable = _program(cmd, project)
    embedded = (
        os.name == "nt"
        and sys.flags.isolated
        and Path(sys.executable).name.lower() == "shiwen-client.exe"
    )
    candidate = (
        Path(sys.executable)
        if embedded or getattr(sys, "frozen", False)
        else (Path(sysconfig.get_path("scripts")) / (cmd + ".exe" if os.name == "nt" else cmd))
    )
    if not candidate.is_file() or not candidate.samefile(executable):
        raise ClientError("integration_command")
    if any((project / (cmd + ext)).exists() for ext in ("", ".exe", ".cmd", ".com", ".bat", ".ps1")):
        raise ClientError("integration_command")
    for segment in os.get_exec_path():
        component = Path(segment)
        if not component.is_absolute() or component.resolve().is_relative_to(project):
            raise ClientError("integration_command")


def _check_git(project: Path, *, ignored: bool) -> None:
    if not any(os.path.lexists(parent / ".git") for parent in (project, *project.parents)):
        return
    git = _program("git", project)
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP", "PATH") if k in os.environ}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GIT_ALLOW_PROTOCOL="",
    )

    def check(*args: str) -> None:
        try:
            result = subprocess.run(
                [str(git), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, *args],
                check=False,
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ClientError("integration_git") from None
        if result.returncode or result.stdout:
            raise ClientError("integration_git")

    check("ls-files", "-z", "--", ".codex")
    if ignored:
        for name in _FILES:
            if os.path.lexists(project / ".codex" / name):
                check("check-ignore", "--quiet", "--", ".codex/" + name)


def _regular(entry: Path, *, directory: bool) -> bool:
    status = entry.lstat()
    if getattr(status, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    if directory:
        return stat.S_ISDIR(status.st_mode)
    return stat.S_ISREG(status.st_mode) and status.st_nlink == 1


def _identity(folder: Path) -> str:
    if not _regular(folder, directory=True):
        raise ClientError("integration_changed")
    try:
        return project_key(folder)[1]
    except CodexUnavailable:
        raise ClientError("integration_changed") from None


def _check_owned(folder: Path, identity: str) -> None:
    if _identity(folder) != identity:
        raise ClientError("integration_changed")


def _matches(path: Path, contents: bytes) -> bool:
    if not _regular(path, directory=False):
        return False
    with path.open("rb") as stream:
        return stream.read(len(contents) + 1) == contents


def _clear(folder: Path, identity: str, files: dict[str, bytes]) -> None:
    _check_owned(folder, identity)
    names = {entry.name for entry in folder.iterdir()}
    if not names <= files.keys() or any(not _matches(folder / name, files[name]) for name in names):
        raise ClientError("integration_changed")
    for name in reversed(files):
        if name in names:
            _check_owned(folder, identity)
            if not _matches(folder / name, files[name]):
                raise ClientError("integration_changed")
            (folder / name).unlink()
    _check_owned(folder, identity)
    folder.rmdir()


def remove(state: DeviceState, scope_id: str, project: Path) -> None:
    record = state.get("integration", scope_id)
    local = state.get("binding", scope_id)
    if not local or not record or record.get("version") != _FORMAT:
        raise ClientError("integration_changed")
    root = project_directory(project)
    if Path(local["directory"]) != root or _identity(root) != local["identity"]["project"]:
        raise ClientError("invalid_project")
    _check_git(root, ignored=False)
    folder = root / ".codex"
    with state.transaction():
        current = state.get("integration", scope_id)
        if current != record:
            raise ClientError("integration_changed")
        if os.path.lexists(folder):
            _clear(folder, record["folder"], _files(mcp=record.get("mcp", True)))
        state.remove("integration", scope_id)


def install(state: DeviceState, plan: Plan, scope_id: str, project: Path) -> None:
    scope = plan.scope(scope_id)
    local = binding(state, scope)
    mcp = permitted(plan, scope, "lookup") and enabled(state, scope_id)
    review = permitted(plan, scope, "review") and enabled(state, scope_id, "review")
    if not (mcp or review):
        raise ClientError("scope_denied")
    root = project_directory(project)
    if root != Path(local["directory"]):
        raise ClientError("invalid_project")
    verify_identity(local)
    folder = root / ".codex"
    if os.path.lexists(folder) or state.get("integration", scope_id):
        raise ClientError("integration_exists")
    _check_command(root)
    _check_git(root, ignored=False)
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        raise ClientError("integration_exists") from None
    identity = _identity(folder)
    record = {"version": _FORMAT, "folder": identity, "active": False, "mcp": mcp}
    with state.transaction():
        if state.get("integration", scope_id):
            raise ClientError("integration_exists")
        state.put("integration", scope_id, record)
    try:
        files = _files(mcp=mcp)
        for name, body in files.items():
            _check_owned(folder, identity)
            with (folder / name).open("xb") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
        _check_git(root, ignored=True)
        with state.transaction():
            if state.get("integration", scope_id) != record or not enabled(
                state, scope_id, "lookup" if mcp else "review"
            ):
                raise ClientError("grant_changed")
            _check_owned(folder, identity)
            if {entry.name for entry in folder.iterdir()} != files.keys() or any(
                not _matches(folder / name, body) for name, body in files.items()
            ):
                raise ClientError("integration_changed")
            state.put("integration", scope_id, {**record, "active": True})
    except (OSError, ClientError):
        # Retain the inactive record if new user files or changed bytes prevent safe cleanup.
        remove(state, scope_id, root)
        raise
