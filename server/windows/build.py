"""Build an independent Windows x64 server from the release wheel."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from portable_bundle import PROJECT_FILES, install_application, package_path, prepare, source, wheels
from portable_inventory import files, manifest, require, verify_manifest
from windows_runtime import SERVER_SEARCH_PATH, archive, launcher, runtime, x64

sys.path.pop(0)
REQUIRED = {
    "shiwen.exe",
    "SHIWEN-LICENSE.txt",
    "README.md",
    "README.zh-CN.md",
    "WHEEL-SHA256",
    "runtime/LICENSE.txt",
    "runtime/portable_inventory.py",
    "runtime/check_server.py",
    "runtime/shiwen_portable.py",
    "runtime/python314.dll",
    "runtime/python3.dll",
    "runtime/python314.zip",
    "runtime/python314._pth",
    "runtime/_sqlite3.pyd",
    "runtime/sqlite3.dll",
    "runtime/_ssl.pyd",
    "runtime/packages/_argon2_cffi_bindings/_ffi.pyd",
    "runtime/packages/_cffi_backend.cp314-win_amd64.pyd",
    "runtime/packages/certifi/cacert.pem",
    "runtime/packages/cryptography/hazmat/bindings/_rust.pyd",
    "runtime/packages/fastapi/__init__.py",
    "runtime/packages/fsrs/__init__.py",
    "runtime/packages/keyring/backends/Windows.py",
    "runtime/packages/pydantic_core/_pydantic_core.cp314-win_amd64.pyd",
    "runtime/packages/rpds/rpds.cp314-win_amd64.pyd",
    "runtime/packages/tzdata/zoneinfo/Asia/Shanghai",
    "runtime/packages/uvicorn/__init__.py",
    "runtime/packages/win32ctypes/pywin32/win32cred.py",
    *("runtime/" + name for name in PROJECT_FILES),
}


def verify(folder: Path) -> None:
    verify_manifest(folder)
    required = REQUIRED.copy()
    for name, item in files(folder):
        if name in required and item.stat().st_size:
            required.remove(name)
        suffix = item.suffix.casefold()
        if suffix in {".pyd", ".exe", ".dll"}:
            x64(item)
        if suffix == ".exe":
            require(name == "shiwen.exe", "Unexpected executable")
        require(
            suffix not in {".pth", ".pyc", ".db", ".log", ".sqlite3", ".key", ".pdb", ".onnx"},
            "Unexpected package file",
        )
        if name.startswith("runtime/shiwen/"):
            require(
                not name.startswith("runtime/shiwen/client/")
                and package_path(name.removeprefix("runtime/")),
                "Unexpected application module",
            )
    require(not required, "Missing required server files")
    runtime_dir = folder / "runtime"
    require((runtime_dir / "python314._pth").read_bytes() == SERVER_SEARCH_PATH, "Invalid import path")
    require(b"ENABLE_FTS5" in (runtime_dir / "sqlite3.dll").read_bytes(), "Missing SQLite FTS5 flag")
    static = runtime_dir / "shiwen" / "static"
    page = (static / "index.html").read_text(encoding="utf-8")
    assets = re.findall(r'(?:src|href)="\./(assets/[\w.-]+)"', page)
    require({"css", "js"} <= {name.rsplit(".", 1)[-1] for name in assets}, "Missing web assets")
    require(all((static / name).is_file() for name in assets), "Missing referenced asset")
    print("服务端文件、网页资源和目标架构检查通过。 Server files, web assets and target verified.")


def smoke(folder: Path) -> None:
    require(os.name == "nt", "This runtime check needs Windows")
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from build_collector import _environment
    finally:
        sys.path.pop(0)

    with tempfile.TemporaryDirectory(prefix="shiwen-check-") as scratch:
        subprocess.run(
            [folder.absolute() / "shiwen.exe", "--check-installation"],
            env=_environment(Path(scratch)),
            cwd=scratch,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=180,
        )


def build(options: argparse.Namespace) -> None:
    output = options.output.absolute()
    require(not options.offline or options.python_zip, "Offline mode requires the embedded runtime")
    prepare(output, options.zip)
    with tempfile.TemporaryDirectory(prefix=".shiwen-", dir=output.parent) as scratch:
        work = Path(scratch)
        package = work / "portable"
        dependencies = package / "runtime"
        dependencies.mkdir(parents=True)
        install_application(package, options.wheel, options.wheel_sha256)
        runtime(dependencies, options.python_zip, work, server=True)
        wheels(dependencies, work, options.offline, server=True)
        launcher(package / "shiwen.exe", work, server=True)
        for name in ("check_server.py", "portable_inventory.py"):
            source(ROOT / "scripts" / name, dependencies / name)
        source(HERE / "shiwen_portable.py", dependencies / "shiwen_portable.py")
        for name in ("README.md", "README.zh-CN.md"):
            source(HERE / name, package / name)
        (package / "SHA256SUMS").write_bytes(manifest(package))
        verify(package)
        if os.name == "nt":
            smoke(package)
        package.rename(output)
    if options.zip:
        archive(output, options.zip, root="Shiwen-Server")
    if os.name != "nt":
        print("仍需在 Windows 上启动验证。 Startup checks still require Windows.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Windows x64 · 拾问服务端 · Shiwen Server")
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("build", help="构建 · Build")
    create.add_argument("--wheel", type=Path, required=True, help="发行包 · Release wheel")
    create.add_argument("--wheel-sha256", help="核验发行包摘要 · Verify the release wheel hash")
    create.add_argument("--output", type=Path, required=True, help="新目录 · New directory")
    create.add_argument("--zip", type=Path, help="生成压缩包 · Create a ZIP")
    create.add_argument("--python-zip", type=Path, help="本机嵌入包 · Local embedded runtime")
    create.add_argument("--offline", action="store_true", help="仅使用缓存 · Use only cached packages")
    check = commands.add_parser("verify", help="检查 · Verify")
    check.add_argument("directory", type=Path, help="便携目录 · Portable directory")
    check.add_argument("--smoke", action="store_true", help="Windows 运行检查 · Windows startup test")
    opts = parser.parse_args()
    if opts.action == "build":
        build(opts)
    else:
        verify(opts.directory)
        if opts.smoke:
            smoke(opts.directory)
    return 0


if __name__ == "__main__":
    sys.exit(main())
