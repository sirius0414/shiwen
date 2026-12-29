"""Local package integrity checks with a disposable synthetic folder."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import integrity

sys.path.pop(0)


@unittest.skipUnless(os.name == "posix", "POSIX file modes and links")
class ManifestTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "mock program"
        for name in (
            "shiwen",
            "Demo.command",
            "SHIWEN-LICENSE.txt",
            "WHEEL-SHA256",
            "_internal/shiwen/static/index.html",
        ):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture " + name, encoding="utf-8")
            path.chmod(0o700 if name in ("shiwen", "Demo.command") else 0o600)
        self.listing = self.root / integrity.CHECKSUMS

    def test_metadata_from_finder_is_ignored(self):
        integrity.manifest(self.root)
        (self.root / ".DS_Store").write_bytes(b"fixture")
        (self.root / "_internal/.DS_Store").write_bytes(b"fixture")
        integrity.verify(self.root)

    def test_modified_file_is_rejected(self):
        integrity.manifest(self.root)
        (self.root / "shiwen").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "file changed"):
            integrity.verify(self.root)

    def test_unknown_file_is_never_hashed(self):
        integrity.manifest(self.root)
        (self.root / "extra.txt").write_bytes(b"fixture")
        with (
            patch.object(integrity, "digest", side_effect=AssertionError),
            self.assertRaisesRegex(ValueError, "list changed"),
        ):
            integrity.verify(self.root)

    def test_duplicate_entry_is_rejected(self):
        integrity.manifest(self.root)
        with self.listing.open("ab") as stream:
            stream.write(self.listing.read_bytes().splitlines(keepends=True)[0])
        with self.assertRaisesRegex(ValueError, "invalid manifest"):
            integrity.verify(self.root)

    def test_missing_execute_permission_is_rejected(self):
        integrity.manifest(self.root)
        (self.root / "Demo.command").chmod(0o600)
        with self.assertRaisesRegex(ValueError, "executable"):
            integrity.verify(self.root)

    def test_external_link_is_rejected_before_opening_target(self):
        for target in (self.root.parent / "absent", "../absent"):
            link = self.root / "unexpected"
            link.symlink_to(target)
            with self.assertRaisesRegex(ValueError, "unsafe link"):
                integrity.inventory(self.root)
            link.unlink()

    def test_retargeted_internal_link_is_rejected(self):
        link = self.root / "local"
        link.symlink_to("Demo.command")
        integrity.manifest(self.root)
        integrity.verify(self.root)
        link.unlink()
        link.symlink_to("shiwen")
        with self.assertRaisesRegex(ValueError, "link changed"):
            integrity.verify(self.root)

    def test_preexisting_manifest_link_cannot_overwrite_binary(self):
        self.listing.symlink_to("shiwen")
        original = (self.root / "shiwen").read_bytes()
        with self.assertRaises(FileExistsError):
            integrity.manifest(self.root)
        self.assertEqual((self.root / "shiwen").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
