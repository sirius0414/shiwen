"""Trusted script entry for source checkouts and isolated desktop runtimes."""

import sys
from pathlib import Path


def launch() -> int:
    root = Path(__file__).resolve().parents[2]
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(root))
    from shiwen.client.cli import main

    return main()


if __name__ == "__main__":
    raise SystemExit(launch())
