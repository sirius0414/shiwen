"""Native package entry point. Application commands always come from the installed wheel."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def _check() -> int:
    from integrity import verify

    try:
        verify(Path(sys.executable).resolve().parent)
    except (OSError, ValueError, RuntimeError):
        print("安装包不完整或已变化。 Package files are missing or changed.", file=sys.stderr)
        return 1
    print("已核对包内文件。 Package contents verified.", flush=True)
    from check_server import main

    try:
        main()
    except Exception:  # noqa: BLE001 - no raw errors from temporary endpoints or credentials
        print(
            "隔离运行检查失败，请检查回环访问。 Check local loopback access and retry.", file=sys.stderr
        )
        return 1
    return 0


def _demo() -> int:
    """A fresh location per double-click. Never inspect the caller's working directory."""
    with tempfile.TemporaryDirectory(prefix="shiwen-demo-") as folder:
        os.chdir(folder)
        os.environ.clear()
        os.environ.update(HOME=folder, CFFIXED_USER_HOME=folder, TMPDIR=folder, PATH=os.defpath)
        tempfile.tempdir = folder
        from shiwen.__main__ import main

        print("临时样例，仅在本机运行。启动后请在浏览器打开下方地址。按 Control-C 停止。")
        print("Temporary local demo. Open the address below in your browser. Press Control-C to stop.")
        return main(["demo", "--port", "0"], prog="./shiwen")


def _run(args: list[str]) -> int:
    if args == ["--check-installation"]:
        return _check()
    if args == ["--isolated-demo"]:
        return _demo()
    from shiwen.__main__ import main

    if not args or args[0] not in ("--help", "-h"):
        return main(args, prog="./shiwen")
    # argparse exits after printing the common help. Add the package-only option.
    try:
        status = main(args, prog="./shiwen")
    except SystemExit as error:
        if error.code != 0:
            raise
        status = 0
    if not status:
        print(
            "\n  --check-installation    核对文件并运行临时样例 · Verify files and run isolated checks"
        )
    return status


if __name__ == "__main__":
    os.umask(0o077)
    try:
        raise SystemExit(_run(sys.argv[1:]))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception:  # noqa: BLE001 - avoid disclosing private paths or user-supplied options
        raise SystemExit(
            "启动失败，请检查安装包和权限。 Check package files and access permissions."
        ) from None
