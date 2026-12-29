"""Portable package checks using only temporary directories and synthetic records."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
import runpy
import stat
import sys
import tempfile
import tomllib
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(HERE / "build.py"))
DESKTOP = runpy.run_path(str(BUILD["ROOT"] / "desktop" / "windows" / "build.py"))
ENTRY = runpy.run_path(str(HERE / "shiwen_portable.py"))
INVENTORY = sys.modules["portable_inventory"]
RUNTIME = sys.modules["windows_runtime"]
BUNDLE = sys.modules["portable_bundle"]
PROJECT = tomllib.loads((BUILD["ROOT"] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
VERSION = PROJECT["version"]
INFO = f"shiwen-{VERSION}.dist-info"


def fake_wheel(
    path: Path,
    *,
    extra: str | None = None,
    bad_hash: bool = False,
    missing_record: bool = False,
    link: bool = False,
    old_dependencies: bool = False,
):
    payload = dict.fromkeys(BUILD["PROJECT_FILES"], b"synthetic\n")
    dependencies = [] if old_dependencies else PROJECT["dependencies"]
    metadata = [
        "Name: shiwen",
        "Version: " + VERSION,
        "Requires-Python: " + PROJECT["requires-python"],
        *("Requires-Dist: " + dep for dep in dependencies),
        "Requires-Dist: example ; extra == 'example'",
    ]
    payload.update(
        {
            "shiwen/client/fake.py": b"not shipped",
            INFO + "/licenses/LICENSE": b"fixture license",
            INFO + "/METADATA": "\n".join(metadata).encode(),
            INFO + "/WHEEL": b"test",
            INFO + "/entry_points.txt": b"test",
        }
    )
    if extra:
        payload[extra] = b"fixture"
    record = io.StringIO(newline="")
    rows = csv.writer(record)
    with zipfile.ZipFile(path, "w") as package:
        for name, body in payload.items():
            item = zipfile.ZipInfo(name)
            if link and name == "shiwen/api.py":
                item.external_attr = (stat.S_IFLNK | 0o777) << 16
            package.writestr(item, body)
            if missing_record and name == "shiwen/schema.sql":
                continue
            checksum = (
                base64.urlsafe_b64encode(hashlib.sha256(body).digest()).rstrip(b"=").decode("ascii")
            )
            rows.writerow((name, "sha256=" + ("bad" if bad_hash else checksum), len(body)))
        rows.writerow((INFO + "/RECORD", "", ""))
        package.writestr(INFO + "/RECORD", record.getvalue())


class PortableTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="shiwen-pack-")
        self.addCleanup(temporary.cleanup)
        # The real launcher resolves its executable before checking the runtime.
        self.root = Path(temporary.name).resolve(strict=True)
        self.package = self.root / "portable"
        self.package.mkdir()
        self.wheel = self.root / f"shiwen-{VERSION}-py3-none-any.whl"

    def test_wheel_is_authoritative_and_client_is_absent(self):
        fake_wheel(self.wheel)
        checksum = INVENTORY.digest(self.wheel)
        BUILD["install_application"](self.package, self.wheel, checksum)
        expected = self.package / "runtime" / "shiwen"
        self.assertEqual((expected / "api.py").read_text(), "synthetic\n")
        self.assertEqual((expected / "static/index.html").read_text(), "synthetic\n")
        self.assertEqual((self.package / "SHIWEN-LICENSE.txt").read_bytes(), b"fixture license")
        self.assertFalse((expected / "client").exists())
        self.assertTrue((self.package / "WHEEL-SHA256").read_text().startswith(checksum + "  "))

    def test_wheel_rejects_corruption_before_writing(self):
        fake_wheel(self.wheel)
        with self.assertRaises(ValueError):
            BUILD["install_application"](self.package, self.wheel, "0" * 64)
        for key in ("bad_hash", "missing_record", "link", "old_dependencies"):
            with self.subTest(key):
                fake_wheel(self.wheel, **{key: True})
                with self.assertRaises(ValueError):
                    BUILD["install_application"](self.package, self.wheel, None)
                self.assertFalse(list(self.package.iterdir()))

    def test_rejects_paths_and_private_files(self):
        for name in (
            "../unsafe",
            "shiwen/../unsafe.py",
            "shiwen/API.py",
            "shiwen/aux.py",
            "shiwen/sample.py:hidden",
            "shiwen/static/assets/CON.css",
            "shiwen/notes.db",
            "shiwen/config.local",
            r"shiwen\side.py",
        ):
            with self.subTest(name):
                fake_wheel(self.wheel, extra=name)
                with self.assertRaises(ValueError):
                    BUILD["install_application"](self.package, self.wheel, None)
                self.assertFalse(list(self.package.iterdir()))

    def test_manifest_mismatch_cannot_open_an_unlisted_file(self):
        original = self.package / "shiwen.exe"
        original.write_bytes(b"temporary")
        index = self.package / "SHA256SUMS"
        index.write_bytes(INVENTORY.manifest(self.package))
        INVENTORY.verify_manifest(self.package)
        unrelated = self.package / "other.db"
        unrelated.write_bytes(b"synthetic")
        with (
            patch.object(INVENTORY, "digest", side_effect=AssertionError),
            self.assertRaises(ValueError),
        ):
            INVENTORY.verify_manifest(self.package)
        unrelated.unlink()
        original.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            INVENTORY.verify_manifest(self.package)

    @unittest.skipIf(os.name == "nt", "Windows symlink creation may require elevation")
    def test_manifest_never_follows_links(self):
        (self.package / "linked").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            INVENTORY.manifest(self.package)

    def test_deterministic_archive_and_destination_rules(self):
        (self.package / "server-file").write_bytes(b"temporary")
        (self.package / "SHA256SUMS").write_bytes(INVENTORY.manifest(self.package))
        one, two = self.root / "one.zip", self.root / "two.zip"
        with redirect_stdout(io.StringIO()):
            for target in (one, two):
                RUNTIME.archive(self.package, target, root="Shiwen-Server")
        self.assertEqual(one.read_bytes(), two.read_bytes())
        with self.assertRaises(FileExistsError):
            RUNTIME.archive(self.package, one, root="Shiwen-Server")
        destination = self.root / "other"
        with self.assertRaises(ValueError):
            BUNDLE.prepare(destination, destination / "nested.zip")
        with self.assertRaises(ValueError):
            BUNDLE.prepare(destination, one)
        self.assertFalse(destination.exists())

    def test_tool_removal_discards_only_their_record_rows(self):
        package = self.package / "fixture.dist-info"
        package.mkdir()
        (self.package / "bin").mkdir()
        (self.package / "bin/helper").write_bytes(b"synthetic")
        (self.package / "win32comext/mapi").mkdir(parents=True)
        (self.package / "win32comext/mapi/unused.pyd").write_bytes(b"synthetic")
        (self.package / "module.py").write_bytes(b"synthetic")
        record = package / "RECORD"
        record.write_bytes(
            b"bin/helper,host-dependent,1\nwin32comext/mapi/unused.pyd,unused,9\nmodule.py,stable,9\n"
        )
        BUNDLE.strip_tools(self.package)
        self.assertEqual(record.read_bytes(), b"module.py,stable,9\n")
        self.assertFalse((self.package / "bin").exists())
        self.assertFalse((self.package / "win32comext/mapi").exists())
        record.write_bytes(b"module.py,stable,9\nmissing.py,unexpected,1\n")
        with self.assertRaises(ValueError):
            BUNDLE.strip_tools(self.package)

    def test_only_isolated_search_paths_are_accepted(self):
        runtime = self.package / "runtime"
        entry = runtime / "shiwen_portable.py"
        flags = SimpleNamespace(isolated=1, no_site=1, dont_write_bytecode=1, utf8_mode=1)
        fake = SimpleNamespace(
            executable=str(self.package / "shiwen.exe"),
            path=[str(runtime / "python314.zip"), str(runtime), str(runtime / "packages")],
            platform="win32",
            flags=flags,
        )
        isolated = ENTRY["isolated"]
        with patch.dict(isolated.__globals__, {"sys": fake, "__file__": str(entry)}):
            self.assertTrue(isolated(self.package))
            fake.path.append(str(self.root))
            self.assertFalse(isolated(self.package))
            fake.path.pop()
            flags.isolated = 0
            self.assertFalse(isolated(self.package))

    def test_no_arbitrary_interpreter_commands_or_argument_echo(self):
        for args in (["-c", "synthetic"], ["-m", "synthetic"], ["--check-installation", "synthetic"]):
            with redirect_stderr(io.StringIO()) as output:
                self.assertEqual(ENTRY["dispatch"](args, self.package), 2)
            self.assertNotIn("synthetic", output.getvalue())
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(ENTRY["dispatch"](["--help"], self.package), 0)
        self.assertIn("临时样例", output.getvalue())
        self.assertIn("Temporary", output.getvalue())
        self.assertEqual(output.getvalue().count(r".\shiwen.exe gateway"), 1)
        self.assertEqual(output.getvalue().count(r".\shiwen.exe backup"), 1)

    def test_commands_use_the_wheel_dispatcher_with_the_powershell_name(self):
        entry = SimpleNamespace(main=lambda args, *, prog: (args, prog))
        with patch.dict(sys.modules, {"shiwen.__main__": entry}):
            for name in ("demo", "serve", "init", "gateway", "backup"):
                args = [name, "--help"]
                self.assertEqual(ENTRY["dispatch"](args, self.package), (args, r".\shiwen.exe"))

    def test_missing_component_does_not_disclose_paths(self):
        def incomplete(*args):
            raise ImportError("synthetic-detail")

        action = ENTRY["main"]
        with (
            patch.dict(action.__globals__, {"isolated": lambda root: True, "dispatch": incomplete}),
            redirect_stderr(io.StringIO()) as output,
        ):
            self.assertEqual(action(), 1)
        self.assertNotIn("synthetic-detail", output.getvalue())
        self.assertIn("重新完整解压", output.getvalue())
        self.assertIn("Extract again", output.getvalue())

    def test_windows_checks_only_launch_isolated_probes(self):
        # Intercept subprocesses even on Windows. This checks the invocation contract.
        commands = []
        homes = []

        def record(args, *, env, cwd, check, timeout, **options):
            commands.append((Path(args[0]).relative_to(self.package).as_posix(), args[1:]))
            self.assertTrue(check and 0 < timeout <= 180)
            self.assertTrue(Path(cwd).is_dir())
            for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
                self.assertTrue(Path(env[key]).is_relative_to(cwd))
            homes.append(Path(cwd))
            if args[-1] == "desktop":
                self.assertEqual(options["input"], b'{"action":"status"}\n')
                return SimpleNamespace(stdout=b'{"ok":true,"paired":false}')
            if "mcp" in args:
                self.assertIn(b'"initialize"', options["input"])
                return SimpleNamespace(stdout=b'{"serverInfo":{}}')
            self.assertEqual(args[1:], ["--check-installation"])

        before = sys.path.copy()
        with patch("subprocess.run", side_effect=record), redirect_stdout(io.StringIO()):
            for action in (DESKTOP["smoke"], BUILD["smoke"]):
                with patch.dict(action.__globals__, {"os": SimpleNamespace(name="nt")}):
                    action(self.package)
        self.assertEqual(sys.path, before)
        self.assertEqual(
            [name for name, _ in commands],
            [
                "Shiwen.Tray.exe",
                "collector/shiwen-client.exe",
                "collector/shiwen-client.exe",
                "shiwen.exe",
            ],
        )
        self.assertFalse(any(p.exists() for p in homes))


if __name__ == "__main__":
    unittest.main()
