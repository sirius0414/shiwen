"""Test the updater against tiny synthetic bundles and temporary user folders."""

import hashlib
import importlib.util
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch


def updater():
    spec = importlib.util.spec_from_file_location(
        "mac_desktop_install", Path(__file__).resolve().parents[1] / "install.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class Installer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = updater()
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.scratch = Path(tmp.name).resolve()
        exe = cls.scratch / "program"
        arch = os.uname().machine
        subprocess.run(
            ["clang", "-target", f"{arch}-apple-macosx13.0", "-x", "c", "-", "-o", exe],
            check=True,
            input=b"int main(void) {return 0;}",
            env={"PATH": os.confstr("CS_PATH"), "HOME": tmp.name, "TMPDIR": tmp.name},
        )
        cls.mod.verify_architecture(exe)
        cls.zips = {}
        for label in ("1", "2", "3", "other", "tampered"):
            app = cls.scratch / cls.mod.NAME
            macos = app / "Contents" / "MacOS"
            helper = app / "Contents" / "Resources" / "collector" / "shiwen-client"
            macos.mkdir(parents=True)
            helper.parent.mkdir(parents=True)
            for path in (macos / "Shiwen", helper):
                shutil.copyfile(exe, path)
                path.chmod(0o700)
                cls.mod.run("codesign", "--force", "--sign", "-", "--timestamp=none", path)
            identifier = "com.example.different" if label == "other" else cls.mod.IDENTIFIER
            info = {
                "CFBundleIdentifier": identifier,
                "CFBundleExecutable": "Shiwen",
                "CFBundlePackageType": "APPL",
                "CFBundleVersion": "1",
            }
            (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
            (app / "Contents" / "Resources" / "version").write_text(label)
            cls.mod.run("codesign", "--force", "--sign", "-", "--timestamp=none", app)
            if label == "tampered":
                helper.write_bytes(b"not executable")
            archive = cls.scratch / (label + ".zip")
            cls.mod.run(
                "ditto", "-c", "-k", "--norsrc", "--noextattr", "--noacl", "--keepParent", app, archive
            )
            cls.zips[label] = archive
            shutil.rmtree(app)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.scratch)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state = self.home / "Library" / "Application Support" / "Shiwen"
        self.state.mkdir(mode=0o700, parents=True)
        (self.state / "device-sentinel").write_text("untouched")
        self.apps = self.home / "Applications"
        self.target = self.apps / self.mod.NAME
        self.previous = self.apps / ".shiwen-rollback" / self.mod.NAME

    def tearDown(self):
        self.assertEqual((self.state / "device-sentinel").read_text(), "untouched")
        if self.apps.is_dir() and not self.apps.is_symlink():
            self.assertFalse(
                any(
                    p.name.startswith(".shiwen-") and p != self.previous.parent
                    for p in self.apps.iterdir()
                )
            )

    def apply(self, label, team=None):
        package = self.zips[label]
        self.mod.install(self.home, team, package, hashlib.sha256(package.read_bytes()).hexdigest())

    def version(self, path):
        return (path / "Contents" / "Resources" / "version").read_text()

    def test_install_update_and_rollback(self):
        self.apply("1")
        self.assertEqual(self.version(self.target), "1")
        self.assertFalse(self.previous.exists())
        self.apply("2")
        self.assertEqual(self.version(self.target), "2")
        self.assertEqual(self.version(self.previous), "1")
        self.apply("3")
        self.mod.install(self.home, None, None, None)
        self.assertEqual(self.version(self.target), "2")
        self.assertEqual(self.version(self.previous), "3")

    def test_exact_architecture_excludes_diagnostics_and_partial_matches(self):
        path = self.scratch / "program"
        native = os.uname().machine.encode()
        other = b"x86_64" if native == b"arm64" else b"arm64"
        for output in (b"", other, native + b"extra"):
            result = subprocess.CompletedProcess([], 0, output, b"diagnostic " + native)
            with (
                patch.object(subprocess, "run", return_value=result),
                self.assertRaises(self.mod.Refused),
            ):
                self.mod.verify_architecture(path)
        both = subprocess.CompletedProcess([], 0, other + b" " + native + b"\n", b"")
        with patch.object(subprocess, "run", return_value=both):
            self.mod.verify_architecture(path)

    def test_reinstall_keeps_previous(self):
        self.apply("1")
        self.apply("2")
        self.apply("2")
        self.assertEqual(self.version(self.previous), "1")

    def test_running_app_holds_the_same_lease(self):
        with self.mod.desktop_lock(self.home), self.assertRaises(self.mod.Refused):
            self.apply("1")
        self.assertFalse(self.target.exists())

    def test_refuse_untrusted_or_invalid(self):
        self.apply("1")
        with self.assertRaises(self.mod.Refused):
            self.mod.install(self.home, None, self.zips["2"], "0" * 64)
        for label in ("other", "tampered"):
            with self.subTest(label=label), self.assertRaises(self.mod.Refused):
                self.apply(label)
        with self.assertRaises(self.mod.Refused):
            self.apply("2", "EXAMPLE001")
        self.assertEqual(self.version(self.target), "1")
        self.assertFalse(self.previous.exists())

    def test_quarantine_is_not_removed(self):
        package = self.home / "download.zip"
        shutil.copyfile(self.zips["1"], package)
        flag = b"0083;00000001;Fixture;"
        self.mod.run("xattr", "-w", self.mod.QUARANTINE, flag, package)
        with self.assertRaises(self.mod.Refused):
            self.mod.install(self.home, None, package, hashlib.sha256(package.read_bytes()).hexdigest())
        self.assertEqual(self.mod.run("xattr", "-p", self.mod.QUARANTINE, package).strip(), flag)
        self.assertFalse(self.target.exists())

    def test_reject_external_paths(self):
        self.apps.symlink_to(self.state, target_is_directory=True)
        with self.assertRaises(self.mod.Refused):
            self.apply("1")
        self.assertFalse(self.target.exists())

    def test_reject_zip_escape(self):
        package = self.home / "invalid.zip"
        with zipfile.ZipFile(package, "w") as z:
            entry = zipfile.ZipInfo("Shiwen.app/../../other")
            entry.external_attr = 0o100600 << 16
            z.writestr(entry, "should not be extracted")
        with self.assertRaises(self.mod.Refused):
            self.mod.install(self.home, None, package, hashlib.sha256(package.read_bytes()).hexdigest())

    def test_failed_swap_keeps_both_versions(self):
        self.apply("1")
        self.apply("2")
        real = self.mod.atomic

        def fail_at_swap(source, target, swap):
            if target == self.target:
                raise PermissionError
            real(source, target, swap)

        with patch.object(self.mod, "atomic", fail_at_swap), self.assertRaises(PermissionError):
            self.apply("3")
        self.assertEqual(self.version(self.target), "2")
        self.assertEqual(self.version(self.previous), "1")

    def test_quarantine_survives_unpack(self):
        package = self.home / "download.zip"
        shutil.copyfile(self.zips["1"], package)
        self.mod.run("xattr", "-w", self.mod.QUARANTINE, b"0083;00000001;Fixture;", package)
        app = self.mod.unpack(
            package, hashlib.sha256(package.read_bytes()).hexdigest(), self.home, local=False
        )
        self.assertTrue(self.mod.quarantined(app))

    def test_reject_unsigned_replacement_and_bad_backup(self):
        self.apply("1")
        self.apply("2")
        self.previous.rename(self.home / "former")
        self.previous.symlink_to(self.home / "former")
        with self.assertRaises(self.mod.Refused):
            self.mod.install(self.home, None, None, None)
        self.assertEqual(self.version(self.target), "2")
        self.previous.unlink()
        (self.target / "Contents" / "Resources" / "version").write_text("edited")
        with self.assertRaises(self.mod.Refused):
            self.apply("3")
        self.assertEqual(self.version(self.target), "edited")

    def test_reject_symbolic_link_in_archive(self):
        package = self.home / "link.zip"
        with zipfile.ZipFile(package, "w") as z:
            entry = zipfile.ZipInfo("Shiwen.app/link")
            entry.external_attr = 0o120700 << 16
            z.writestr(entry, "../../other")
        with self.assertRaises(self.mod.Refused):
            self.mod.install(self.home, None, package, hashlib.sha256(package.read_bytes()).hexdigest())

    def test_cli_arguments_use_isolated_home(self):
        program = Path(__file__).resolve().parents[1] / "install.py"
        package = self.zips["1"]
        args = [sys.executable, "-IB", program, "--local-build", "--archive", package]
        env = {
            "HOME": str(self.home),
            "CFFIXED_USER_HOME": str(self.home),
            "TMPDIR": str(self.home),
            "PATH": os.confstr("CS_PATH"),
        }
        result = subprocess.run(args, check=False, env=env, capture_output=True)
        self.assertEqual(result.returncode, 2)
        args.extend(["--sha256", hashlib.sha256(package.read_bytes()).hexdigest()])
        result = subprocess.run(args, check=False, env=env, capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.version(self.target), "1")

    def framework_zip(self, *, missing=False, escape=False, nested=False, broken=False):
        archive = self.home / "collector.zip"
        links = dict(self.mod.FRAMEWORK_LINKS)
        if missing:
            links.pop(self.mod.RUNTIME + "/Python")
        if escape:
            links[self.mod.FRAMEWORK + "/Versions/Current"] = "../../../../elsewhere"
        with zipfile.ZipFile(archive, "w") as z:

            def add(name, text, mode=0o100600):
                info = zipfile.ZipInfo(self.mod.NAME + "/" + name)
                info.create_system = 3
                info.external_attr = mode << 16
                z.writestr(info, text)

            version = self.mod.FRAMEWORK + "/Versions/3.14/"
            add(version + "Resources/Info.plist", "fixture")
            if not broken:
                add(version + "Python", "fixture")
            for name, value in links.items():
                add(name, value, 0o120700)
            if nested:
                add(self.mod.FRAMEWORK + "/Versions/current/extra", "not copied")

        return archive, hashlib.sha256(archive.read_bytes()).hexdigest()

    def test_fixed_framework_layout(self):
        package, digest = self.framework_zip()
        with self.assertRaises(self.mod.Refused):
            self.mod.unpack(package, digest, self.home, local=False)
        app = self.mod.unpack(package, digest, self.home, local=True)
        self.assertEqual(self.mod.check_tree(app, local=True), self.mod.FRAMEWORK_LINKS)
        with self.assertRaises(self.mod.Refused):
            self.mod.check_tree(app, local=False)
        link = app / self.mod.FRAMEWORK / "Versions" / "Current"
        link.unlink()
        link.symlink_to("../../../other")
        with self.assertRaises(self.mod.Refused):
            self.mod.check_tree(app, local=True)

    def test_incomplete_external_nested_and_dangling_framework_links(self):
        for case in ("missing", "escape", "nested", "broken"):
            with self.subTest(case=case), tempfile.TemporaryDirectory(dir=self.home) as folder:
                package, digest = self.framework_zip(**{case: True})
                with self.assertRaises((self.mod.Refused, FileNotFoundError)):
                    self.mod.unpack(package, digest, Path(folder), local=True)
