"""Stable, content-free diagnostics at the desktop boundary."""

from typing import Any


class ClientError(Exception):
    def __init__(self, code: str, *, status: int = 0, current: dict[str, Any] | None = None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.current = current

    @property
    def temporary(self) -> bool:
        return self.code == "offline" or self.status in (408, 429, 500, 502, 503, 504)
