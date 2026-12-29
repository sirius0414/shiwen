"""A second service or restore cannot take over a running synthetic library."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from shiwen.__main__ import main
from shiwen.backup.__main__ import main as backup
from shiwen.db import Database, Problem
from shiwen.ownership import exclusive


def companion(path: Path) -> Path:
    return path.with_name(path.name + ".shiwen-lock")


def test_exclusive_lock_is_content_free_and_released_after_errors(tmp_path):
    db = tmp_path / "试用 library.db"
    with pytest.raises(RuntimeError), exclusive(db, creating=True):
        Database(db).initialize(new_only=True)
        assert companion(db).stat().st_size == 0
        with pytest.raises(Problem, match="library_busy"), exclusive(db):
            pytest.fail("unexpected second owner")
        raise RuntimeError
    with exclusive(db):
        assert companion(db).stat().st_size == 0


def test_active_library_rejects_restore_and_second_start_before_credentials(tmp_path, capsys):
    path = tmp_path / "example.db"
    source = tmp_path / "empty.swb"
    source.touch()
    assert main(["init", "--db", str(path)]) == 0
    with exclusive(path):
        assert backup(["--lang", "en", "--db", str(path), "restore", str(source)]) == 1
        assert "Stop the server" in capsys.readouterr().err
        assert main(["serve", "--db", str(path), "--setup-file", str(tmp_path / "missing")]) == 2
        msg = capsys.readouterr().err
        assert "already in use" in msg and path.name not in msg


def test_never_treat_existing_content_as_lock_or_init_destination(tmp_path):
    path = tmp_path / "library"
    companion(path).write_bytes(b"unrelated")
    assert main(["init", "--db", str(path)]) == 2
    assert not path.exists()
    assert companion(path).read_bytes() == b"unrelated"
    companion(path).unlink()
    path.touch()
    with pytest.raises(Problem, match="already_exists"):
        Database(path).initialize(new_only=True)
    assert not path.stat().st_size


@pytest.mark.parametrize("location", ["database", "lock"])
@pytest.mark.parametrize("link", ["soft", "hard"])
def test_reject_file_aliases(tmp_path, location, link):
    path = tmp_path / "library"
    target = tmp_path / "target"
    target.touch()
    alias = path if location == "database" else companion(path)
    try:
        (os.link if link == "hard" else os.symlink)(target, alias)
    except (OSError, NotImplementedError):
        pytest.skip("host file system cannot create this type of link")
    with pytest.raises(Problem, match="unsafe_path"), exclusive(path, creating=True):
        pytest.fail("unexpected linked file")
    assert not target.stat().st_size
