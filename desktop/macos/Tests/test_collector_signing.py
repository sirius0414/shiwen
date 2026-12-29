"""Exercise the collector's ad-hoc framework signing without building an application."""

import importlib.util
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class CollectorSigning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "mac_collector_build", Path(__file__).resolve().parents[3] / "scripts/build_collector.py"
        )
        cls.build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.build)
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        cls.library = cls.base / "thin"
        env = {
            "PATH": os.confstr("CS_PATH"),
            "HOME": tmp.name,
            "TMPDIR": tmp.name,
            "CFFIXED_USER_HOME": tmp.name,
        }
        subprocess.run(
            ["/usr/bin/clang", "-dynamiclib", "-x", "c", "-", "-o", cls.library],
            input=b"int sample(void) {return 0;}",
            env=env,
            check=True,
        )
        subprocess.run(
            ["/usr/bin/codesign", "--force", "--timestamp=none", "--sign", "-", cls.library],
            env=env,
            check=True,
            capture_output=True,
        )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".builder-", dir=self.base)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = self.build._environment(self.root)
        self.internal = self.root / self.build.NAME / "_internal"
        self.internal.mkdir(parents=True)
        self.framework = self.internal / "Python.framework"
        tag = f"{sys.version_info.major}.{sys.version_info.minor}"
        self.version = self.framework / "Versions" / tag
        self.plist = self.version / "Resources/Info.plist"

    def fixture(self):
        self.plist.parent.mkdir(parents=True)
        self.plist.write_bytes(
            plistlib.dumps(
                {
                    "CFBundleIdentifier": "org.example.fixture",
                    "CFBundleExecutable": "Python",
                    "CFBundlePackageType": "FMWK",
                    "CFBundleVersion": "1",
                }
            )
        )
        shutil.copy(self.library, self.version / "Python")
        (self.internal / "Python").symlink_to(f"Python.framework/Versions/{self.version.name}/Python")
        (self.framework / "Python").symlink_to("Versions/Current/Python")
        (self.framework / "Resources").symlink_to("Versions/Current/Resources")
        (self.framework / "Versions/Current").symlink_to(self.version.name)

    def seal(self):
        self.build._seal_python_framework(self.root, self.env)

    def verify(self):
        return subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", self.framework],
            env=self.env,
            capture_output=True,
            check=False,
        ).returncode

    def test_ad_hoc_library_becomes_a_valid_framework_only_once(self):
        self.fixture()
        self.assertNotEqual(self.verify(), 0)
        self.seal()
        self.assertEqual(self.verify(), 0)
        with patch("subprocess.run", wraps=subprocess.run) as run:
            self.seal()
            self.assertEqual([c.args[0][1] for c in run.call_args_list], ["--verify"])
        self.plist.write_bytes(self.plist.read_bytes() + b"\n")
        with self.assertRaises(subprocess.CalledProcessError):
            self.seal()
        self.assertNotEqual(self.verify(), 0)

    def test_standalone_dylib_does_not_invoke_codesign(self):
        shutil.copy(self.library, self.internal / "libpython3.14.dylib")
        with patch("subprocess.run") as run:
            self.seal()
            run.assert_not_called()

    def test_modified_binary_is_never_resigned(self):
        self.fixture()
        (self.version / "Python").write_bytes(b"invalid")
        with (
            patch("subprocess.run", wraps=subprocess.run) as run,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            self.seal()
        self.assertEqual([c.args[0][1] for c in run.call_args_list], ["--verify"])

    def test_no_signing_with_external_identity_or_executable(self):
        self.fixture()
        with patch("subprocess.run") as run:
            run.return_value.stderr = b"Authority=Example\n"
            with self.assertRaises(RuntimeError):
                self.seal()
            self.assertEqual([c.args[0][1] for c in run.call_args_list], ["--verify", "--display"])
            run.reset_mock()
            values = plistlib.loads(self.plist.read_bytes())
            values["CFBundleExecutable"] = "../../../elsewhere"
            self.plist.write_bytes(plistlib.dumps(values))
            with self.assertRaises(RuntimeError):
                self.seal()
            run.assert_not_called()

    def test_failed_build_never_reaches_signing_or_destination(self):
        output = self.root / "output"
        with (
            patch.object(sys, "argv", ["build_collector.py", "--output", str(output)]),
            patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "PyInstaller")),
            patch.object(self.build, "_seal_python_framework") as seal,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            self.build.main()
        seal.assert_not_called()
        self.assertFalse(output.exists())

    def test_external_or_unexpected_entries_fail_before_codesign(self):
        self.fixture()
        with patch("subprocess.run") as run:
            for path in (self.internal.parent, self.internal, self.framework, self.version, self.plist):
                with self.subTest(path=path.name):
                    saved = self.root / "saved"
                    path.rename(saved)
                    path.symlink_to(saved)
                    with self.assertRaises(RuntimeError):
                        self.seal()
                    path.unlink()
                    saved.rename(path)
            current = self.framework / "Versions/Current"
            current.unlink()
            current.symlink_to("../../outside")
            with self.assertRaises(RuntimeError):
                self.seal()
            current.unlink()
            current.symlink_to(self.version.name)
            (self.version / "Python").unlink()
            os.link(self.library, self.version / "Python")
            with self.assertRaises(RuntimeError):
                self.seal()
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
