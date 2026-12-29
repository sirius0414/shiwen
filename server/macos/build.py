"""Freeze an installed Shiwen wheel in a dedicated macOS arm64 build environment."""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NAME = "shiwen-server-macos-arm64"
sys.path.insert(0, str(ROOT / "scripts"))
from portable_bundle import PROJECT_FILES, install_application
from portable_inventory import require

sys.path.pop(0)
sys.path.insert(0, str(HERE))

from integrity import digest, inventory, manifest, verify
from notices import collect_notices
from validation import validate


def wheel_inputs(wheel: Path, dest: Path, expected_hash: str | None = None) -> tuple[Path, list[str]]:
    """Verify both provenance and bytes, including every static asset and SQL migration."""
    install_application(dest, wheel, expected_hash)
    installed = importlib.metadata.distribution("shiwen")
    package = Path(installed.locate_file("shiwen")).resolve(strict=True)
    origin = importlib.util.find_spec("shiwen")
    require(
        package.is_relative_to(Path(sys.prefix).resolve())
        and origin is not None
        and origin.origin is not None
        and Path(origin.origin).resolve(strict=True) == package / "__init__.py",
        "isolated wheel required",
    )
    expected_root = dest / "runtime"
    expected = {file.relative_to(expected_root) for file in expected_root.rglob("*") if file.is_file()}
    actual = {
        file.relative_to(package.parent)
        for file in package.rglob("*")
        if file.is_file()
        and "__pycache__" not in file.parts
        and not file.is_relative_to(package / "client")
    }
    require(actual == expected, "installed files do not match the wheel")
    for name in expected:
        source = package.parent / name
        require(
            source == source.resolve(strict=True)
            and source.read_bytes() == (expected_root / name).read_bytes(),
            "wheel mismatch",
        )
    data = sorted(name.as_posix() for name in expected if name.suffix != ".py")
    return package.parent, data


def environment(root: Path) -> dict[str, str]:
    home, temp, cache = (root / name for name in ("home", "temp", "cache"))
    for folder in (home, temp, cache):
        folder.mkdir()
    return {
        "HOME": str(home),
        "CFFIXED_USER_HOME": str(home),
        "TMPDIR": str(temp),
        "PATH": os.defpath,
        "PYINSTALLER_CONFIG_DIR": str(cache),
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
    }


def run(command: list[str], folder: Path, env: dict[str, str]) -> None:
    result = subprocess.run(
        command,
        cwd=folder,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=300,
        check=False,
    )
    if result.returncode:
        raise ValueError("command failed: " + Path(command[0]).name)


def freeze(root: Path, env: dict[str, str], install: Path, data: list[str]) -> Path:
    sources = root / "launcher"
    sources.mkdir()
    for source in (HERE / "entry.py", HERE / "integrity.py", ROOT / "scripts/check_server.py"):
        require(not source.is_symlink(), "unexpected launcher link")
        shutil.copyfile(source, sources / source.name)
    arguments = [
        sys.executable,
        "-I",
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--noupx",
        "--target-arch",
        "arm64",
        "--log-level",
        "ERROR",
        "--name",
        "shiwen",
        "--paths",
        str(sources),
        "--copy-metadata",
        "keyring",
        "--hidden-import",
        "keyring.backends.macOS",
        "--hidden-import",
        "tzdata",
        "--collect-submodules",
        "uvicorn",
        "--collect-data",
        "jsonschema_specifications",
    ]
    for module in ("shiwen.client", "mcp", "tkinter", "pytest", "numpy", "onnxruntime", "tokenizers"):
        arguments.extend(["--exclude-module", module])
    for name in data:
        arguments.extend(["--add-data", f"{install / name}{os.pathsep}{PurePosixPath(name).parent}"])
    run([*arguments, str(sources / "entry.py")], root, env)
    bundle = root / "dist" / "shiwen"
    for name in data:
        require((bundle / "_internal" / name).read_bytes() == (install / name).read_bytes(), "asset")
    return bundle


def archive(root: Path, target: Path) -> None:
    # Record only portable permissions, content and relative links. Finder metadata is omitted.
    files, links = inventory(root)
    files["SHA256SUMS"] = root / "SHA256SUMS"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as result:
        for name in sorted(files.keys() | links.keys()):
            info = zipfile.ZipInfo(f"{NAME}/{name}")
            info.create_system = 3
            if name in links:
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                result.writestr(info, links[name].encode("utf-8"))
            else:
                path = files[name]
                info.external_attr = (
                    stat.S_IFREG | (0o755 if os.access(path, os.X_OK) else 0o644)
                ) << 16
                result.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)


def build(wheel: Path, runtime: Path, output: Path, expected_hash: str | None = None) -> Path:
    require(
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and sys.flags.isolated
        and sys.prefix != sys.base_prefix,
        "isolated macOS arm64 virtual environment required",
    )
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"{NAME}.zip"
    require(not target.is_symlink() and (not target.exists() or target.is_file()), "unsafe output")
    with tempfile.TemporaryDirectory(prefix="shiwen-freeze-") as temporary:
        root = Path(temporary).resolve()
        env = environment(root)
        install, data = wheel_inputs(wheel, root, expected_hash)
        bundle = freeze(root, env, install, data)
        for name in ("SHIWEN-LICENSE.txt", "WHEEL-SHA256"):
            shutil.copyfile(root / name, bundle / name)
        for name in ("README.md", "README.zh-CN.md", "Demo.command"):
            shutil.copyfile(HERE / name, bundle / name)
        (bundle / "Demo.command").chmod(0o755)
        collect_notices(bundle, runtime)
        manifest(bundle)
        verify(bundle)
        with tempfile.TemporaryDirectory(prefix=".server-", dir=output) as stage:
            partial = Path(stage) / target.name
            archive(bundle, partial)
            run(["ditto", "-x", "-k", str(partial.resolve()), "unpacked"], root, env)
            unpacked = root / "unpacked" / NAME
            verify(unpacked)
            validate(unpacked, env, PROJECT_FILES)
            run(["./shiwen", "--help"], unpacked, env | {"PYTHONTZPATH": ""})
            partial.replace(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True, help="已安装的 wheel · Installed wheel")
    parser.add_argument("--runtime", type=Path, help="完整运行时归档 · Full runtime archive")
    parser.add_argument(
        "--check-wheel", action="store_true", help="安装前校验 · Check before installation"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "build/server", help="输出目录 · Output")
    parser.add_argument("--wheel-sha256", help="预期的 SHA-256 · Expected SHA-256")
    args = parser.parse_args()
    try:
        if args.check_wheel:
            with tempfile.TemporaryDirectory(prefix="shiwen-preflight-") as temp:
                folder = Path(temp)
                install_application(folder, args.wheel, args.wheel_sha256)
                print((folder / "WHEEL-SHA256").read_text(encoding="ascii").split()[0])
            raise SystemExit(0)
        if not args.runtime:
            parser.error("打包需要 --runtime。 Building requires --runtime.")
        package = build(args.wheel, args.runtime, args.output, args.wheel_sha256)
    except ValueError as exc:
        raise SystemExit(f"构建失败。 Build failed ({exc}).") from None
    except (
        OSError,
        ImportError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
        tarfile.TarError,
    ) as exc:
        raise SystemExit(f"构建失败。 Build failed ({type(exc).__name__}).") from None
    print(f"{digest(package)}  {package.name}")
