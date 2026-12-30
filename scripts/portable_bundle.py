"""Prepare a portable server from the release wheel and pinned platform packages."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import re
import shutil
import stat
import subprocess
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath

from build_wheel import ASSETS, MODULE
from portable_inventory import files, regular, require

ROOT = Path(__file__).resolve().parent.parent
MAX_WHEEL = 128 * 1024 * 1024
MAX_MEMBERS = 4096
RESERVED = re.compile(r"(?i)(?:com[1-9]|lpt[1-9]|nul|con|aux|prn)(?:\..*)?")
PROJECT_FILES = {
    "shiwen/__init__.py",
    "shiwen/__main__.py",
    "shiwen/api.py",
    "shiwen/db.py",
    "shiwen/ownership.py",
    "shiwen/claim_upgrade.py",
    "shiwen/practice_upgrade.py",
    "shiwen/snapshot_context.py",
    "shiwen/replies.py",
    "shiwen/knowledge/activity.py",
    "shiwen/knowledge/alignment.py",
    "shiwen/knowledge/applicability.py",
    "shiwen/knowledge/concepts.py",
    "shiwen/knowledge/split_compat.py",
    "shiwen/knowledge/premises.py",
    "shiwen/knowledge/quantities.py",
    "shiwen/knowledge/study_terms.py",
    "shiwen/knowledge/study_evidence.py",
    "shiwen/knowledge/study_reports.py",
    "shiwen/knowledge/prerequisites.py",
    "shiwen/knowledge/definitions.py",
    "shiwen/knowledge/distribution.py",
    "shiwen/recheck.py",
    "shiwen/mirrors.py",
    "shiwen/exclusions.py",
    "shiwen/knowledge_exclusion.py",
    "shiwen/lineage.py",
    "shiwen/mirror_backfill.py",
    "shiwen/removal.py",
    "shiwen/schema.sql",
    "shiwen/wiki.sql",
    "shiwen/maintenance.sql",
    "shiwen/distill/__init__.py",
    "shiwen/distill/api.py",
    "shiwen/distill/contract.py",
    "shiwen/distill/engine.py",
    "shiwen/distill/packets.py",
    "shiwen/distill/sampling.py",
    "shiwen/distill/schema.sql",
    "shiwen/distill/session.py",
    "shiwen/distill/validation.py",
    "shiwen/comparisons.sql",
    "shiwen/comparisons.py",
    "shiwen/relationships.py",
    "shiwen/comparison_api.py",
    "shiwen/feedback_api.py",
    "shiwen/answer_check.py",
    "shiwen/answer_check_api.py",
    "shiwen/learning/coaching.py",
    "shiwen/learning/premise.py",
    "shiwen/prompt_context.py",
    "shiwen/learning/guidance.py",
    "shiwen/backup/__main__.py",
    "shiwen/backup/retention.py",
    "shiwen/learning/schema.sql",
    "shiwen/retrieval/schema.sql",
    "shiwen/gateway/__main__.py",
    "shiwen/gateway/connections.py",
    "shiwen/connection_api.py",
    "shiwen/gateway/schema.sql",
    "shiwen/knowledge/__init__.py",
    "shiwen/static/index.html",
    "shiwen/static/mark.svg",
    "shiwen/static/licenses.md",
}


def package_path(name: str) -> bool:
    if not name.startswith("shiwen/"):
        return False
    relative = name.removeprefix("shiwen/")
    if relative.startswith("static/"):
        return bool(ASSETS.fullmatch(relative.removeprefix("static/")))
    return bool(MODULE.fullmatch(relative))


def members(wheel: zipfile.ZipFile, info: str) -> dict[str, bytes]:
    entries = wheel.infolist()
    require(
        0 < len(entries) <= MAX_MEMBERS and sum(i.file_size for i in entries) <= MAX_WHEEL,
        "Unexpected wheel size",
    )
    metadata = {
        f"{info}/{name}"
        for name in ("METADATA", "WHEEL", "RECORD", "entry_points.txt", "licenses/LICENSE")
    }
    content = {}
    seen = set()
    for item in entries:
        name = item.filename.removesuffix("/")
        part = PurePosixPath(name)
        require(
            part.parts
            and not part.is_absolute()
            and part.as_posix() == name
            and ".." not in part.parts
            and all(not RESERVED.fullmatch(p) for p in part.parts)
            and re.fullmatch(r"[a-zA-Z0-9_.\-/]+", name)
            and name.casefold() not in seen
            and not item.flag_bits & 1,
            "Unexpected wheel path",
        )
        seen.add(name.casefold())
        mode = stat.S_IFMT(item.external_attr >> 16)
        if item.is_dir():
            require(
                mode in (0, stat.S_IFDIR) and part.parts[0] in ("shiwen", info), "Unexpected folder"
            )
            continue
        require(mode in (0, stat.S_IFREG), "Unexpected wheel member type")
        require(name in metadata or package_path(name), "Unexpected wheel content")
        content[name] = wheel.read(item)
    require(metadata | PROJECT_FILES <= content.keys(), "Incomplete wheel")
    return content


def validate_record(content: dict[str, bytes], info: str) -> None:
    index = info + "/RECORD"
    seen = set()
    for row in csv.reader(io.StringIO(content[index].decode("utf-8"), newline=""), strict=True):
        require(len(row) == 3, "Invalid wheel record")
        name, checksum, size = row
        require(name in content and name not in seen, "Unexpected wheel record")
        seen.add(name)
        if name == index:
            require(not checksum and not size, "Unexpected record checksum")
            continue
        data = content[name]
        encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
        require(checksum == "sha256=" + encoded and size == str(len(data)), "Wheel hash mismatch")
    require(seen == content.keys(), "Incomplete wheel record")


def install_application(folder: Path, path: Path, expected_hash: str | None) -> None:
    details = regular(path)
    require(stat.S_ISREG(details.st_mode) and 0 < details.st_size <= MAX_WHEEL, "Expected a wheel")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    require(path.name == f"shiwen-{version}-py3-none-any.whl", "Use the matching Shiwen wheel")
    raw = path.read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    require(expected_hash is None or expected_hash == checksum, "Unexpected release wheel hash")
    info = f"shiwen-{version}.dist-info"
    with zipfile.ZipFile(io.BytesIO(raw)) as wheel:
        content = members(wheel, info)
    validate_record(content, info)
    meta = BytesParser().parsebytes(content[info + "/METADATA"], headersonly=True)
    requires = {dep for dep in meta.get_all("Requires-Dist", []) if "extra ==" not in dep}
    require(
        meta["Name"] == "shiwen"
        and meta["Version"] == version
        and meta["Requires-Python"] == project["requires-python"]
        and requires == set(project["dependencies"]),
        "The wheel and dependency lock do not match this release",
    )
    # Only the wheel supplies the application, schema, web assets and project license.
    for name, data in content.items():
        if not name.startswith("shiwen/") or name.startswith("shiwen/client/"):
            continue
        target = folder / "runtime" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
    (folder / "SHIWEN-LICENSE.txt").write_bytes(content[info + "/licenses/LICENSE"])
    (folder / "WHEEL-SHA256").write_bytes(f"{checksum}  {path.name}\n".encode("ascii"))


def source(origin: Path, target: Path) -> None:
    origin = origin.absolute()
    require(origin.resolve() == origin and origin.is_file(), "Unexpected source link")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(origin, target)


def wheels(
    folder: Path,
    work: Path,
    offline: bool,
    *,
    server: bool,
    platform: str = "x86_64-pc-windows-msvc",
    python: str = "3.14",
) -> None:
    requirements = work.absolute() / "packages.txt"
    uv = ["uv", "--no-config", "--no-progress"]
    if offline:
        uv.append("--offline")
    # Portable runtimes use only target dependencies. Exclude build and developer tools.
    selection = (
        ["--no-default-groups"] if server else ["--only-group", "collector", "--prune", "pyinstaller"]
    )
    subprocess.run(
        [
            *uv,
            "export",
            "--frozen",
            *selection,
            "--no-emit-project",
            "--no-header",
            "--output-file",
            requirements,
        ],
        cwd=ROOT,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    deps = folder.absolute() / "packages"
    subprocess.run(
        [
            *uv,
            "pip",
            "install",
            "--target",
            deps,
            "--python-version",
            python,
            "--python-platform",
            platform,
            "--require-hashes",
            "--no-deps",
            "--only-binary=:all:",
            "--link-mode",
            "copy",
            "--index-url",
            "https://pypi.org/simple",
            "--keyring-provider",
            "disabled",
            "-r",
            requirements,
        ],
        cwd=work,
        check=True,
    )
    strip_tools(deps)


def strip_tools(deps: Path) -> None:
    # Discard host-specific launchers and unused Windows components.
    # The optional MAPI extension requires Outlook libraries and a separate C++ runtime.
    folders = ("bin", "Scripts", "pythonwin", "win32comext/mapi")
    extras = ("pywin32.pth", "PyWin32.chm", "win32/pythonservice.exe")
    for name in folders:
        if (deps / name).exists():
            shutil.rmtree(deps / name)
    for name in extras:
        (deps / name).unlink(missing_ok=True)
    # The generated launchers encode the local interpreter in their shebang.
    # Keep RECORD in sync with the installed tree so host-specific digests do not leak.
    included = {name for name, _ in files(deps)}
    for record in deps.glob("*.dist-info/RECORD"):
        with record.open("r", encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(stream))
        kept = []
        for name, checksum, size in rows:
            if name in included:
                kept.append((name, checksum, size))
            else:
                require(
                    any(name.startswith(folder + "/") for folder in folders) or name in extras,
                    "Missing installed dependency file",
                )
        if len(kept) != len(rows):
            with record.open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream, lineterminator="\n").writerows(kept)


def prepare(output: Path, bundle: Path | None) -> None:
    if bundle is not None:
        first, second = output.resolve(), bundle.resolve()
        require(
            not first.is_relative_to(second) and not second.is_relative_to(first),
            "The ZIP and portable directory need separate destinations",
        )
    for target in (output, bundle):
        if target is not None:
            require(not target.exists() and not target.is_symlink(), "Use a new destination")
    for target in (output, bundle):
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
