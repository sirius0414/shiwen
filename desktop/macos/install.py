"""Verify and atomically install the native Shiwen desktop client on this Mac."""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import hashlib
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from contextlib import contextmanager
from pathlib import Path

NAME = "Shiwen.app"
IDENTIFIER = "org.shiwen.desktop"
QUARANTINE = "com.apple.quarantine"
MAX_ZIP = 128 << 20
MAX_TOTAL = 256 << 20
RUNTIME = "Contents/Resources/collector/_internal"
FRAMEWORK = RUNTIME + "/Python.framework"
# A local framework build may contain this complete, fixed layout. No arbitrary
# target, partial layout, or entry reached through a link is accepted.
FRAMEWORK_LINKS = {
    RUNTIME + "/Python": "Python.framework/Versions/3.14/Python",
    FRAMEWORK + "/Python": "Versions/Current/Python",
    FRAMEWORK + "/Resources": "Versions/Current/Resources",
    FRAMEWORK + "/Versions/Current": "3.14",
}
RENAME_SWAP, RENAME_EXCL = 2, 4  # Darwin sys/stdio.h


class Refused(Exception):
    pass


def require(value, message="应用包不符合要求。 Unexpected app bundle."):
    if not value:
        raise Refused(message)


def ensure_folder(folder: Path):
    require(folder.parent.resolve(strict=True) == folder.parent)
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & 0o022
        and folder.resolve(strict=True) == folder,
        "目录不安全。 Unsafe installation directory.",
    )


@contextmanager
def desktop_lock(home: Path):
    # Match InstanceLock in Platform.swift, including first launch during an upgrade.
    folder = home / "Library" / "Application Support" / "Shiwen"
    ensure_folder(folder)
    fd = os.open(
        folder / "desktop.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
    )
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and not info.st_mode & 0o077
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(
                "请先退出拾问并等待更新结束。 Quit Shiwen and wait for other updates."
            ) from None
        yield
    finally:
        os.close(fd)


def atomic(source: Path, target: Path, swap: bool):
    # Both paths are siblings on the same volume. Never copy over the live app.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(os.fsencode(source), os.fsencode(target), RENAME_SWAP if swap else RENAME_EXCL):
        raise OSError(ctypes.get_errno(), "atomic rename")


def run(*args, stdout_only=False):
    result = subprocess.run(
        args,
        check=False,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        env={"PATH": os.confstr("CS_PATH"), "LC_ALL": "C"},
        timeout=120,
    )
    require(
        result.returncode == 0, "归档、签名或系统检查失败。 Archive, signature or system check failed."
    )
    return result.stdout if stdout_only else result.stdout + result.stderr


def verify_architecture(exe: Path):
    # Compare whole Mach-O slices from stdout. Some lipo versions reject a
    # thin executable with -verify_arch even when -archs lists its native CPU.
    arch = os.uname().machine.encode("ascii")
    slices = run("lipo", "-archs", exe, stdout_only=True).split()
    require(arch in (b"arm64", b"x86_64") and arch in slices, "架构不符。 Incompatible architecture.")


def quarantined(path: Path):
    return QUARANTINE.encode() in run("xattr", "-s", path).splitlines()


def signature_hash(app: Path):
    result = re.search(
        rb"^CDHash=([a-f0-9]{40})$", run("codesign", "--display", "-vvv", app), re.MULTILINE
    )
    require(result)
    return result[1]


def unpack(source: Path, digest: str, tmp: Path, *, local: bool) -> Path:
    require(re.fullmatch("[0-9a-fA-F]{64}", digest), "需要 SHA-256。 Expected a SHA-256 digest.")
    require(stat.S_ISREG(source.lstat().st_mode) and source.stat().st_size <= MAX_ZIP)
    flagged = quarantined(source.absolute())
    require(not (local and flagged), "开发包受系统隔离。 Quarantined development archive.")
    archive = tmp / "package.zip"
    # Verify a private copy to avoid reopening the original after the digest check.
    run("ditto", "--qtn", source.absolute(), archive)
    require(flagged == quarantined(archive))
    hasher = hashlib.sha256()
    with archive.open("rb") as src:
        for block in iter(lambda: src.read(1 << 20), b""):
            hasher.update(block)
    require(hasher.hexdigest() == digest.lower(), "校验值不符。 SHA-256 mismatch.")
    with zipfile.ZipFile(archive) as z:
        require(0 < len(z.filelist) <= 10000 and sum(i.file_size for i in z.filelist) <= MAX_TOTAL)
        paths = set()
        links = {}
        for member in z.filelist:
            name = member.filename.removesuffix("/")
            parts = name.split("/")
            mode = member.external_attr >> 16
            key = unicodedata.normalize("NFC", name).casefold()
            if stat.S_ISLNK(mode):
                require(local and not member.is_dir() and member.file_size <= 64)
                links[name.removeprefix(NAME + "/")] = z.read(member).decode("ascii")
            else:
                require(stat.S_ISDIR(mode) if member.is_dir() else stat.S_ISREG(mode))
            require(
                member.filename == member.orig_filename
                and parts[0] == NAME
                and not any(p in ("", ".", "..") for p in parts)
                and not any(c in name for c in ("\\", ":"))
                and key not in paths
                and not mode & 0o7022
            )
            paths.add(key)
        if links:
            require(links == FRAMEWORK_LINKS)
            for link in links:
                prefix = (NAME + "/" + link + "/").casefold()
                require(not any(key.startswith(prefix) for key in paths))
    run("ditto", "-x", "-k", "--qtn", archive, tmp / "new")
    app = tmp / "new" / NAME
    if flagged:
        require(quarantined(app))
    require(check_tree(app, local=local) == links)
    return app


def check_tree(app: Path, *, local: bool) -> dict[str, str]:
    require(not app.is_symlink() and app.is_dir())
    links = {}
    for item in app.rglob("*"):
        mode = item.lstat().st_mode
        if stat.S_ISLNK(mode):
            links[item.relative_to(app).as_posix()] = os.readlink(item)
        else:
            require(stat.S_ISDIR(mode) or stat.S_ISREG(mode))
    if links:
        require(local and links == FRAMEWORK_LINKS)
        for name in links:
            dest = (app / name).resolve(strict=True)
            require(app in dest.parents)
        version = app / FRAMEWORK / "Versions" / "3.14"
        require((version / "Python").is_file() and (version / "Resources").is_dir())
    return links


def verify(app: Path, team: str | None):
    links = check_tree(app, local=team is None)
    contents = app / "Contents"
    with (contents / "Info.plist").open("rb") as f:
        info = plistlib.load(f)
    require(
        isinstance(info, dict)
        and info.get("CFBundleIdentifier") == IDENTIFIER
        and info.get("CFBundleExecutable") == "Shiwen"
        and info.get("CFBundlePackageType") == "APPL"
    )
    collector = contents / "Resources" / "collector"
    helper = collector / "shiwen-client"
    for exe in (contents / "MacOS" / "Shiwen", helper):
        require(exe.is_file() and os.access(exe, os.X_OK))
        verify_architecture(exe)
    run("codesign", "--verify", "--deep", "--strict", app)
    run("codesign", "--verify", "--strict", helper)
    if links:
        run("codesign", "--verify", "--strict", app / FRAMEWORK)
    for file in collector.rglob("*"):
        if file.suffix in (".so", ".dylib") and file.is_file():
            run("codesign", "--verify", "--strict", file)
    if team is None:
        require(not quarantined(app))
        for path in (app, helper):
            require(b"Signature=adhoc" in run("codesign", "--display", "-vv", path).splitlines())
        return
    require(re.fullmatch("[A-Z0-9]{10}", team))
    signer = (
        "anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists "
        "and certificate leaf[field.1.2.840.113635.100.6.1.13] exists "
        f'and certificate leaf[subject.OU] = "{team}"'
    )
    run("codesign", "--verify", "-R=" + signer + f' and identifier "{IDENTIFIER}"', app)
    run("codesign", "--verify", "-R=" + signer, helper)
    if shutil.which("syspolicy_check", path=os.confstr("CS_PATH")):
        run("syspolicy_check", "distribution", app)
    else:
        run("spctl", "--assess", "--type", "execute", app)


def install(home: Path, team: str | None, archive: Path | None, sha256: str | None):
    apps = home / "Applications"
    target = apps / NAME
    history = apps / ".shiwen-rollback"
    backup = history / NAME
    with desktop_lock(home):
        ensure_folder(apps)
        ensure_folder(history)
        require(not target.is_symlink() and not backup.is_symlink())
        if target.exists():
            verify(target, team)
        if backup.exists():
            verify(backup, team)
        if archive is None:
            require(target.exists() and backup.exists(), "没有可回滚的版本。 No rollback available.")
            atomic(backup, target, swap=True)
            return
        with tempfile.TemporaryDirectory(dir=apps, prefix=".shiwen-") as work:
            new = unpack(archive, sha256 or "", Path(work), local=team is None)
            verify(new, team)
            if not target.exists():
                atomic(new, target, swap=False)
                return
            if signature_hash(new) == signature_hash(target):
                return
            # Reserve the backup slot first. If exchanging the live app fails,
            # restore the previous slot and leave the installed app untouched.
            had_backup = backup.exists()
            atomic(new, backup, swap=had_backup)
            try:
                atomic(backup, target, swap=True)
            except OSError:
                atomic(backup, new, swap=had_backup)
                raise


def main() -> int:
    parser = argparse.ArgumentParser(description="安装或回滚拾问。 Install or roll back Shiwen.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--archive", type=Path, help="本地归档 · Local ZIP")
    source.add_argument("--rollback", action="store_true", help="还原旧版 · Restore previous app")
    parser.add_argument("--sha256", help="可信渠道的 SHA-256 · Trusted SHA-256")
    trust = parser.add_mutually_exclusive_group(required=True)
    trust.add_argument("--team", help="Developer ID 团队标识 · Developer ID team")
    trust.add_argument("--local-build", action="store_true", help="仅限本机开发包 · Local builds only")
    args = parser.parse_args()
    if bool(args.archive) != bool(args.sha256):
        parser.error("安装归档时需提供校验值。 Supply --sha256 only with --archive.")
    if sys.platform != "darwin" or os.getuid() == 0:
        parser.error("请用普通用户在 Mac 上运行。 Run without sudo on macOS.")
    try:
        install(Path.home(), args.team, args.archive, args.sha256)
    except Refused as exc:
        print(exc, file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
        plistlib.InvalidFileException,
    ):
        print("安装失败，请检查权限和归档。 Check permissions and the archive.", file=sys.stderr)
        return 1
    print("客户端已就绪。 Desktop client ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
