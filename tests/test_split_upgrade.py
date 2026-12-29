"""Existing extraction spans and parent evidence survive boundary storage upgrades."""

import sqlite3
from copy import deepcopy

import pytest
from test_backup import PHRASE, contents, memory_db
from test_backup_parents import _rows, _seed, _write
from test_context_control import NOW, Branch
from test_practice_upgrade import _eligible, _old_prompt, _score

from shiwen import backup, learning, retrieval
from shiwen.db import PRACTICE_VIEW_MARKER, SCHEMA_VERSION, Problem, initialize_connection, val


def _prior_column(db, version):
    db.execute("ALTER TABLE messages DROP COLUMN split_version")
    if version >= 15:
        db.execute(
            "ALTER TABLE messages ADD COLUMN split_version INTEGER NOT NULL DEFAULT 1 "
            "CHECK(split_version IN (1,2))"
        )
        db.execute("UPDATE messages SET split_version=2 WHERE role<>'user'")
    db.execute(f"PRAGMA user_version={version}")


def _locations(db):
    return [tuple(r) for r in db.execute("SELECT rowid,id,head FROM messages ORDER BY rowid")]


def _strict_values(db):
    for value in (0, -1, 4, "3", 3.0, 1.5, b"3", None):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE messages SET split_version=? WHERE id='a'", (value,))
    for value in (1, 2, 3):
        db.execute("UPDATE messages SET split_version=? WHERE id='a'", (value,))
        assert val(db, "SELECT split_version FROM messages WHERE id='a'") == value


@pytest.mark.parametrize("version", [14, 15, 16])
def test_column_upgrade_keeps_order_links_and_integer_storage(version):
    with memory_db() as db:
        _seed(db)
        _prior_column(db, version)
        db.execute("UPDATE messages SET rowid=101 WHERE id='q'")
        prior = _locations(db), _rows(db)
        initialize_connection(db)
        assert val(db, "PRAGMA user_version") == SCHEMA_VERSION
        assert (_locations(db), _rows(db)) == prior
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert val(db, "PRAGMA integrity_check") == "ok"
        for role, split in db.execute("SELECT role,split_version FROM messages"):
            assert split == (1 if version < 15 or role == "user" else 2)
        assert not val(db, "SELECT 1 FROM current_parent_edges WHERE child_id='a'")
        for (name,) in db.execute("SELECT name FROM sqlite_schema WHERE type='view'"):
            db.execute(f'SELECT * FROM "{name}" LIMIT 0')
        _strict_values(db)
        cookie = val(db, "PRAGMA schema_version")
        initialize_connection(db)
        assert val(db, "PRAGMA schema_version") == cookie
        assert val(db, "SELECT split_version FROM messages WHERE id='a'") == 3


def test_interrupt_after_column_swap_rolls_everything_back(monkeypatch):
    with memory_db() as db:
        _seed(db)
        _prior_column(db, 16)
        prior = _locations(db), _rows(db)
        sql = "SELECT sql FROM sqlite_schema WHERE name='messages'"
        original = val(db, sql)

        def stop(db):
            _strict_values(db)
            raise RuntimeError("interrupted")

        with monkeypatch.context() as patch:
            patch.setattr(retrieval, "init_schema", stop)
            with pytest.raises(RuntimeError, match="interrupted"):
                initialize_connection(db)
        assert not db.in_transaction
        assert val(db, sql) == original and val(db, "PRAGMA user_version") == 16
        assert (_locations(db), _rows(db)) == prior
        assert val(db, "SELECT split_version FROM messages WHERE id='a'") == 2
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE messages SET split_version=3 WHERE id='a'")
        initialize_connection(db)
        _strict_values(db)


def test_impossible_legacy_value_cannot_gain_authority_during_upgrade():
    with memory_db() as db:
        _seed(db)
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("ALTER TABLE messages ADD COLUMN split_version INTEGER NOT NULL DEFAULT 3")
        db.execute("PRAGMA user_version=16")
        with pytest.raises(Problem, match="invalid_schema"):
            initialize_connection(db)
        assert not db.in_transaction and val(db, "PRAGMA user_version") == 16
        assert val(db, "SELECT count(*) FROM messages WHERE split_version=3") == 5


@pytest.mark.parametrize("marker", ["v4", "v5"])
def test_upgrade_refreshes_old_practice_rules_without_rewriting_grades(marker):
    with memory_db() as db:
        db.execute("BEGIN IMMEDIATE")
        kid, vid = _old_prompt(Branch(db))
        saved = _score(db, kid)
        open_attempt = learning.practice(db, kid, NOW + 2)["id"]
        db.commit()
        _prior_column(db, 16)
        prior = val(db, "SELECT sql FROM sqlite_schema WHERE type='view' AND name='visible_versions'")
        assert PRACTICE_VIEW_MARKER in prior
        db.execute("DROP VIEW visible_versions")
        db.execute(prior.replace(PRACTICE_VIEW_MARKER, f"/* practice-rules-{marker} */"))
        for _ in range(2):
            initialize_connection(db)
            assert not _eligible(db, vid)
            assert val(db, "SELECT status FROM versions WHERE id=?", (vid,)) == "confirmed"
            assert val(db, "SELECT grade FROM review_attempts WHERE id=?", (saved,)) == "independent"
            assert val(db, "SELECT invalidated_at FROM review_attempts WHERE id=?", (open_attempt,))


def test_boundary_header_does_not_upgrade_an_old_archive_implicitly(tmp_path):
    file = tmp_path / "test.swb"
    with memory_db() as db:
        _seed(db)
        _strict_values(db)
        db.execute("UPDATE messages SET split_version=2 WHERE id='q'")
        issued = backup.create_backup(db, file, PHRASE)
    frames = contents(file)
    assert frames[0][1][3] == 3
    with memory_db() as dest:
        assert backup.restore_backup(dest, file, PHRASE) == issued
        assert dict(dest.execute("SELECT id,split_version FROM messages")) == {
            "q": 2,
            "a": 3,
            "t": 1,
            "c": 1,
            "o": 1,
        }
    with memory_db() as dest:
        for marker in (None, True, 2, "3", 3.0, 4):
            bad = deepcopy(frames)
            bad[0][1][3] = marker
            _write(file, bad)
            with pytest.raises(backup.BackupError, match="backup_format"):
                backup.restore_backup(dest, file, PHRASE)
            assert not dest.in_transaction and not val(dest, "SELECT 1 FROM messages")
        shorter = deepcopy(frames)
        shape = shorter[0][1][2]
        assert shape.pop()[0] == "revision_parents"
        shorter[-1][1].pop()
        shorter = [(tag, item) for tag, item in shorter if tag != b"R" or item[0] < len(shape)]
        for error in ("backup_format", "backup_data"):
            _write(file, shorter)
            with pytest.raises(backup.BackupError, match=error):
                backup.restore_backup(dest, file, PHRASE)
            assert not dest.in_transaction and not val(dest, "SELECT 1 FROM messages")
            if error == "backup_format":
                assert shorter[0][1].pop() == 3
        legacy = deepcopy(frames)
        legacy[0][1].pop()
        _write(file, legacy)
        for reader in (backup.verify_backup, backup.restore_backup):
            with pytest.raises(backup.BackupError, match="backup_data"):
                reader(dest, file, PHRASE)
            assert not dest.in_transaction and not val(dest, "SELECT 1 FROM messages")
        shape = legacy[0][1][2]
        idx = next(i for i, t in enumerate(shape) if t[0] == "messages")
        field = shape[idx][1].index("split_version")
        for kind, payload in legacy:
            if kind == b"R" and payload[0] == idx:
                for row in payload[1]:
                    if row[field] == 3:
                        row[field] = 2
        _write(file, legacy)
        assert backup.verify_backup(None, file, PHRASE) == backup.restore_backup(dest, file, PHRASE)
        assert val(dest, "SELECT split_version FROM messages WHERE id='a'") == 2
        assert _rows(dest)
