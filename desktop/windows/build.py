"""Build or validate a portable Windows x64 desktop distribution."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from portable_bundle import prepare, source, wheels
from portable_inventory import digest, files, manifest, require, verify_manifest
from windows_runtime import SEARCH_PATH, archive, launcher, runtime, x64

sys.path.pop(0)
CLIENT_MODULES = (
    "__init__",
    "contracts",
    "privacy",
    "vault",
    "client/__init__",
    "client/__main__",
    "client/bindings",
    "client/cli",
    "client/collector",
    "client/desktop",
    "client/entry",
    "client/errors",
    "client/i18n",
    "client/integration",
    "client/lookup",
    "client/mcp",
    "client/notices",
    "client/outbox",
    "client/plan",
    "client/progress",
    "client/review",
    "client/selection",
    "client/snapshot",
    "client/snapshot_archive",
    "client/sources",
    "client/state",
    "client/transport",
    "client/codex/__init__",
    "client/codex/identity",
    "client/codex/messages",
    "client/codex/protocol",
    "client/codex/reader",
    "client/codex/scan",
)
CLIENT_FILES = tuple(f"collector/shiwen/{name}.py" for name in CLIENT_MODULES)
REQUIRED = (
    "Shiwen.Tray.exe",
    "Shiwen.Tray.dll",
    "Shiwen.Tray.runtimeconfig.json",
    "SHIWEN-LICENSE.txt",
    "README.md",
    "README.zh-CN.md",
    "hostfxr.dll",
    "coreclr.dll",
    "createdump.exe",
    "DOTNET-LICENSE.txt",
    "DOTNET-THIRD-PARTY-NOTICES.txt",
    "WINDOWS-DESKTOP-LICENSE.txt",
    "System.Windows.Forms.dll",
    "System.Security.Cryptography.ProtectedData.dll",
    "collector/shiwen-client.exe",
    "collector/python314.dll",
    "collector/python3.dll",
    "collector/python314.zip",
    "collector/python314._pth",
    "collector/_sqlite3.pyd",
    "collector/_ssl.pyd",
    "collector/LICENSE.txt",
    *CLIENT_FILES,
    "collector/packages/certifi/cacert.pem",
    "collector/packages/cryptography/hazmat/bindings/_rust.pyd",
    "collector/packages/_cffi_backend.cp314-win_amd64.pyd",
    "collector/packages/pydantic_core/_pydantic_core.cp314-win_amd64.pyd",
    "collector/packages/rpds/rpds.cp314-win_amd64.pyd",
    "collector/packages/keyring/backends/Windows.py",
    "collector/packages/win32ctypes/pywin32/win32cred.py",
    "collector/packages/pywin32_system32/pywintypes314.dll",
    "collector/packages/mcp/server/__init__.py",
)


def populate(folder: Path, origin: Path, pattern: str) -> None:
    for file in origin.glob(pattern):
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\.(py|cs)", file.name):
            source(file, folder / file.name)


def collector(folder: Path, work: Path, options: argparse.Namespace) -> None:
    folder.mkdir()
    runtime(folder, options.python_zip, work, server=False)
    wheels(folder, work, options.offline, server=False)
    for name in CLIENT_MODULES:
        module = Path("shiwen") / f"{name}.py"
        source(ROOT / module, folder / module)
    launcher(folder / "shiwen-client.exe", work, server=False)


def tray(folder: Path, work: Path, packages: Path | None) -> None:
    project = work / "tray"
    source(HERE / "Shiwen.Tray.csproj", project / "Shiwen.Tray.csproj")
    populate(project, HERE, "*.cs")
    populate(project / "Core", HERE / "Core", "*.cs")
    # Keep all temporary names and compiler output out of the checkout.
    command = [
        "dotnet",
        "publish",
        "Shiwen.Tray.csproj",
        "-r",
        "win-x64",
        "-c",
        "Release",
        "--self-contained",
        "true",
        "--disable-build-servers",
        "--artifacts-path",
        work / "build",
        "-p:CollectorDir=../collector",
        "-p:EnableSourceControlManagerQueries=false",
        "-p:IncludeSourceRevisionInInformationalVersion=false",
        "-p:PublishRepositoryUrl=false",
        "-o",
        folder,
        "-clp:ErrorsOnly",
    ]
    if packages is not None:
        command.extend(["--source", packages])
    subprocess.run(command, cwd=project, check=True)
    (assets,) = (work / "build" / "obj").rglob("project.assets.json")
    caches = [Path(p) for p in json.loads(assets.read_bytes())["packageFolders"]]
    runtime = json.loads((folder / "Shiwen.Tray.runtimeconfig.json").read_bytes())
    for framework in runtime["runtimeOptions"]["includedFrameworks"]:
        name = framework["name"]
        relative = Path(name.lower() + ".runtime.win-x64") / framework["version"]
        package = next((root / relative for root in caches if (root / relative).is_dir()), None)
        require(package is not None, "Missing runtime pack")
        if name == "Microsoft.NETCore.App":
            source(package / "LICENSE.TXT", folder / "DOTNET-LICENSE.txt")
            source(package / "THIRD-PARTY-NOTICES.TXT", folder / "DOTNET-THIRD-PARTY-NOTICES.txt")
        elif name == "Microsoft.WindowsDesktop.App":
            source(package / "LICENSE", folder / "WINDOWS-DESKTOP-LICENSE.txt")
    for name in ("README.md", "README.zh-CN.md"):
        source(HERE / name, folder / name)
    source(ROOT / "LICENSE", folder / "SHIWEN-LICENSE.txt")
    for item in (work / "collector").rglob("*"):
        if not item.is_file():
            continue
        copy = folder / item.relative_to(work)
        require(copy.is_file() and digest(item) == digest(copy), "Collector copy is incomplete")


def verify(folder: Path) -> None:
    verify_manifest(folder)
    for name in REQUIRED:
        path = folder / name
        require(path.is_file() and path.stat().st_size, f"Missing required component: {name}")
        if path.suffix in {".pyd", ".exe"} or path.name in {"python314.dll", "coreclr.dll"}:
            x64(path)
    require(
        (folder / "collector/python314._pth").read_bytes() == SEARCH_PATH,
        "Invalid embedded import path",
    )
    for name, item in files(folder):
        require(
            item.suffix.lower() not in {".pdb", ".pth", ".pyc", ".sqlite3", ".db", ".key", ".log"},
            "Unexpected package file",
        )
        if name.startswith("collector/shiwen/"):
            require(name in CLIENT_FILES, "Unexpected module in collector")
        if item.suffix.lower() == ".exe":
            require(
                name in {"Shiwen.Tray.exe", "createdump.exe", "collector/shiwen-client.exe"},
                "Unexpected executable",
            )
    print("文件与架构检查通过。 Package structure and hashes verified.")


def smoke(folder: Path) -> None:
    require(os.name == "nt", "This runtime check needs Windows")
    # Reuse the synthetic protocol probes, with an empty HOME and a private temporary state.
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from build_collector import _environment, check
    finally:
        sys.path.pop(0)

    with tempfile.TemporaryDirectory(prefix="shiwen-check-") as scratch:
        temp = Path(scratch)
        env = _environment(temp)
        subprocess.run(
            [folder / "Shiwen.Tray.exe", "--check-installation"],
            env=env,
            cwd=temp,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=150,
        )
        check(folder / "collector" / "shiwen-client.exe", env, temp)
    print("托盘自检与采集器启动测试通过。 Windows tray and collector checks passed.")


def build(options: argparse.Namespace) -> None:
    output = options.output.absolute()
    prepare(output, options.zip)
    if options.offline:
        require(
            options.python_zip and options.nuget_source, "Offline mode requires both runtime sources"
        )
    with tempfile.TemporaryDirectory(prefix=".shiwen-", dir=output.parent) as directory:
        work = Path(directory)
        package = work / "portable"
        collector(work / "collector", work, options)
        tray(package, work, options.nuget_source)
        (package / "SHA256SUMS").write_bytes(manifest(package))
        verify(package)
        if os.name == "nt":
            smoke(package)
        package.rename(output)
    if options.zip:
        archive(output, options.zip, root="Shiwen")


def main() -> int:
    parser = argparse.ArgumentParser(description="Windows x64 · 拾问 Shiwen")
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("build")
    create.add_argument("--output", type=Path, required=True)
    create.add_argument("--zip", type=Path)
    create.add_argument("--python-zip", type=Path)
    create.add_argument("--nuget-source", type=Path)
    create.add_argument("--offline", action="store_true")
    check = commands.add_parser("verify")
    check.add_argument("directory", type=Path)
    check.add_argument("--smoke", action="store_true")
    opts = parser.parse_args()
    if opts.action == "verify":
        verify(opts.directory)
        if opts.smoke:
            smoke(opts.directory.absolute())
    else:
        if opts.nuget_source:
            opts.nuget_source = opts.nuget_source.resolve(strict=True)
        build(opts)
        if os.name != "nt":
            print("需在 Windows 上执行启动测试。 Runtime checks still require Windows.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
