"""Build a portable wheel from an allowlist of application sources and compiled web assets."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
ASSETS = re.compile(
    r"(?:index\.html|mark\.svg|licenses?\.md|assets/[a-zA-Z0-9_.-]+\.(?:css|js|svg|woff2))"
)
MODULE = re.compile(r"(?:[a-z_]\w*/)*[a-z_]\w*\.(?:py|sql)")


def _copy(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise ValueError("Unexpected input file")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def stage(directory: Path) -> set[str]:
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        _copy(ROOT / name, directory / name)
    files = set()
    for source in (ROOT / "shiwen").rglob("*"):
        name = source.relative_to(ROOT / "shiwen").as_posix()
        if not MODULE.fullmatch(name):
            continue
        if source.resolve() != source:
            raise ValueError("Unexpected source link")
        _copy(source, directory / "shiwen" / name)
        files.add("shiwen/" + name)
    dist = ROOT / "web" / "dist"
    if not (dist / "index.html").is_file():
        raise SystemExit("请先构建网页。 Build the web app first.")
    for source in dist.rglob("*"):
        if not source.is_file():
            continue
        name = source.relative_to(dist).as_posix()
        if not ASSETS.fullmatch(name) or source.resolve() != source:
            raise SystemExit("网页含未识别文件。 Unexpected web asset.")
        _copy(source, directory / "shiwen" / "static" / name)
        files.add("shiwen/static/" + name)
    return files


def verify(path: Path, expected: set[str]) -> None:
    with zipfile.ZipFile(path) as wheel:
        if wheel.testzip() is not None:
            raise ValueError("Corrupt wheel")
        entries = set()
        for name in wheel.namelist():
            item = PurePosixPath(name)
            if item.is_absolute() or ".." in item.parts:
                raise ValueError("Invalid wheel member")
            if name.startswith("shiwen/") and not name.endswith("/"):
                entries.add(name)
            elif not name.endswith("/") and not item.parts[0].endswith(".dist-info"):
                raise ValueError("Unexpected package")
        if not any(item.endswith(".dist-info/licenses/LICENSE") for item in wheel.namelist()):
            raise ValueError("License missing")
        if entries != expected:
            raise ValueError("Incomplete package")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "build" / "dist")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="shiwen-wheel-") as folder:
        stage_dir = Path(folder)
        expected = stage(stage_dir)
        env = dict(os.environ, UV_NO_PROGRESS="1")
        subprocess.run(
            ["uv", "build", "--no-config", "--wheel", "--out-dir", "out"],
            cwd=stage_dir,
            env=env,
            check=True,
        )
        (wheel,) = (stage_dir / "out").glob("*.whl")
        verify(wheel, expected)
        args.output.mkdir(parents=True, exist_ok=True)
        dest = args.output / wheel.name
        if dest.is_symlink():
            raise ValueError("Unexpected output link")
        shutil.copyfile(wheel, dest)
        print(f"{dest.name} ({len(expected)} files)")


if __name__ == "__main__":
    main()
