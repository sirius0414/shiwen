"""Local binding between an explicitly authorized directory and a personal Codex account."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from .messages import foreign_or_generated
from .protocol import CodexUnavailable, ReadOnly, _remaining, connection

_PERSONAL = frozenset({"free", "go", "plus", "pro", "prolite", "promax"})


def _fingerprint(*fields: str) -> str:
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode("ascii")).hexdigest()


def project_key(directory: Path) -> tuple[Path, str]:
    if not isinstance(directory, Path) or not directory.is_absolute():
        raise CodexUnavailable("codex_project", "denied")
    try:
        root = directory.resolve(strict=True)
        if not root.is_dir() or root.parent == root:
            raise CodexUnavailable("codex_project", "denied")
        info = root.stat()
    except (OSError, RuntimeError, ValueError):
        raise CodexUnavailable("codex_project", "denied") from None
    return root, _fingerprint("directory", os.path.normcase(root), str(info.st_dev), str(info.st_ino))


@dataclass(frozen=True, slots=True)
class CodexIdentity:
    project: str
    account: str

    def __post_init__(self) -> None:
        for field in (self.project, self.account):
            if not isinstance(field, str) or not re.fullmatch("[0-9a-f]{64}", field):
                raise CodexUnavailable("codex_identity", "denied")

    def to_dict(self) -> dict[str, str]:
        return {"project": self.project, "account": self.account}

    @classmethod
    def from_dict(cls, value: dict[str, str]) -> Self:
        if not isinstance(value, dict) or value.keys() != {"project", "account"}:
            raise CodexUnavailable("codex_identity", "denied")
        return cls(project=value["project"], account=value["account"])


def account_key(rpc: ReadOnly, *, timeout: float = 6) -> str:
    response = rpc.call("account/read", {"refreshToken": False}, timeout=timeout)
    account = response.get("account")
    routing = response.get("workspaceRouting")
    user = response.get("userId")
    if (
        not isinstance(account, dict)
        or foreign_or_generated(account)
        or account.get("type") != "chatgpt"
        or not isinstance(account.get("planType"), str)
        or account.get("planType") not in _PERSONAL
        or not isinstance(user, str)
        or not user.strip()
        or not isinstance(routing, dict)
        or foreign_or_generated(routing)
        or not isinstance(routing.get("chatgptAccountId"), str)
        or not routing["chatgptAccountId"].strip()
    ):
        raise CodexUnavailable("codex_identity", "denied")
    return _fingerprint("personal", user, routing["chatgptAccountId"])


def authorize_codex(project_dir: Path, *, timeout: float = 10.0) -> CodexIdentity:
    """Read account metadata only. The caller must obtain permission before calling."""
    deadline = time.monotonic() + timeout
    _, project = project_key(project_dir)
    with connection(deadline=deadline, check_schema=False) as rpc:
        account = account_key(rpc, timeout=_remaining(deadline))
    _remaining(deadline)
    return CodexIdentity(project, account)
