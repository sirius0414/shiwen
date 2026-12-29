"""Fixed command dispatch for the standalone Windows server."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_HELP = r"""拾问服务端 · Shiwen Server

  .\shiwen.exe demo                  临时样例 · Temporary local sample
  .\shiwen.exe init --db FILE        创建空库 · Create an empty library
  .\shiwen.exe serve --db FILE       启动服务 · Start the server
  .\shiwen.exe backup --help         本机备份与恢复 · Local backup and recovery
  .\shiwen.exe gateway --help        本机模型凭据 · Local model credentials
  .\shiwen.exe --check-installation  校验文件并使用临时库自检 · Verify files and test a temporary library

子命令后可加 --help 查看选项。 Add --help after a command to see its options.
"""


def isolated(root: Path) -> bool:
    runtime = root / "runtime"
    return (
        sys.platform == "win32"
        and Path(sys.executable).name.casefold() == "shiwen.exe"
        and sys.flags.isolated
        and sys.flags.no_site
        and sys.flags.dont_write_bytecode
        and sys.flags.utf8_mode
        and Path(__file__).resolve().parent == runtime
        and [Path(value).resolve() for value in sys.path]
        == [runtime / "python314.zip", runtime, runtime / "packages"]
    )


def verify(root: Path) -> int:
    try:
        from portable_inventory import verify_manifest

        verify_manifest(root)
        # The check creates only temporary libraries, with no access to a credential backend.
        os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
        from check_server import main as check

        check()
    except (Exception, SystemExit):  # noqa: BLE001 - Hide paths and HTTP details at the CLI boundary.
        print(
            "安装检查失败。请核对完整压缩包、目录权限与本机回环连接。"
            " Installation check failed. Check extraction, permissions and loopback access.",
            file=sys.stderr,
        )
        return 1
    return 0


def dispatch(args: list[str], root: Path) -> int:
    if args == ["--check-installation"]:
        return verify(root)
    if not args or args in (["--help"], ["-h"]):
        print(_HELP)
        return 0 if args else 2
    if args[0] in {"demo", "init", "serve", "backup", "gateway"}:
        from shiwen.__main__ import main

        return main(args, prog=r".\shiwen.exe")
    print("参数无效。 Invalid arguments. See --help.", file=sys.stderr)
    return 2


def main() -> int:
    try:
        root = Path(sys.executable).resolve().parent
        if isolated(root):
            return dispatch(sys.argv[1:], root)
    except (ImportError, OSError):
        pass
    except KeyboardInterrupt:
        return 130
    print(
        "无法核验独立运行环境。请重新完整解压。 Cannot verify the embedded runtime. Extract again.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
