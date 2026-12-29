"""Do not mistake an unavailable volume for failed archive authentication."""

import getpass
import sqlite3
from contextlib import closing

import pytest
from test_backup import PHRASE, MemoryVault, memory_db
from test_service import NOW, browser, password

from shiwen import backup
from shiwen.backup import BackupError, schedule, snapshot
from shiwen.backup.__main__ import main
from shiwen.db import Database, val


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    vault = MemoryVault()
    monkeypatch.setattr(schedule, "_backend", lambda: vault)
    monkeypatch.setattr(getpass, "getpass", lambda _: PHRASE)


@pytest.fixture()
def archive(tmp_path):
    path = tmp_path / "sample.swb"
    with memory_db() as source:
        source.executescript("""
            INSERT INTO scopes(id,kind,label,account,workspace,project,first_at,retention)
            VALUES ('s','codex','Lab','Demo','Study','Cards',0,'body');
            INSERT INTO messages(id,scope_id,thread_id,external_id,branch,turn_id,
                                 role,title,received_at,precision,head)
            VALUES ('m','s','thread','q','','','user','Sample',1,'unknown','r');
            INSERT INTO revisions VALUES ('r','m',1,printf('%080000d',1),1,1);
        """)
        backup.create_backup(source, path, PHRASE)
    return path


def _cap(db):
    used = val(db, "PRAGMA page_count")
    assert val(db, f"PRAGMA max_page_count={used}") == used


def _failure(code):
    def fail(*args, **kwargs):
        error = sqlite3.OperationalError("sensitive-provider-detail SELECT example FROM sample")
        error.sqlite_errorcode = code
        raise error

    return fail


def test_full_destination_remains_empty_and_the_same_archive_can_be_retried(archive):
    expected = backup.verify_backup(None, archive, PHRASE)
    with memory_db() as db:
        previous = val(db, "PRAGMA max_page_count")
        _cap(db)
        with pytest.raises(BackupError, match="^backup_io$") as exc:
            backup.restore_backup(db, archive, PHRASE)
        assert exc.value.__context__.sqlite_errorcode == sqlite3.SQLITE_FULL
        assert not db.in_transaction and not val(db, "SELECT 1 FROM messages")
        assert not val(db, "SELECT 1 FROM scopes")
        assert val(db, "PRAGMA integrity_check") == "ok"
        db.execute(f"PRAGMA max_page_count={previous}")
        assert backup.restore_backup(db, archive, PHRASE) == expected
        assert val(db, "SELECT count(*) FROM messages") == 1


def test_read_only_destination_cannot_be_mistaken_for_bad_data(archive, tmp_path):
    path = tmp_path / "blank.db"
    Database(path).initialize()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(BackupError, match="^backup_io$") as exc:
            backup.restore_backup(db, archive, PHRASE)
        assert exc.value.__context__.sqlite_errorcode & 0xFF == sqlite3.SQLITE_READONLY
        assert not db.in_transaction and not val(db, "SELECT 1 FROM messages")


@pytest.mark.parametrize("lang,message", [("en", "available disk space"), ("zh-CN", "可用磁盘空间")])
def test_cli_full_and_corrupt_are_distinct(archive, tmp_path, monkeypatch, capsys, lang, message):
    path = tmp_path / "blank.db"
    Database(path).initialize()
    connect = Database.connect

    def limited(store):
        db = connect(store)
        _cap(db)
        return db

    with monkeypatch.context() as patch:
        patch.setattr(Database, "connect", limited)
        assert main(["--lang", lang, "--db", str(path), "restore", str(archive)]) == 1
    output = capsys.readouterr()
    assert message in output.err
    assert all(
        text not in output.err + output.out for text in (PHRASE, str(tmp_path), "SQLITE", "SELECT")
    )
    archive.write_bytes(archive.read_bytes()[:-5])
    with pytest.raises(BackupError, match="^backup_invalid$"):
        backup.verify_backup(None, archive, PHRASE)
    assert main(["--lang", lang, "verify", str(archive)]) == 1
    output = capsys.readouterr()
    assert message not in output.err
    assert ("damaged backup" if lang == "en" else "备份已损坏") in output.err
    assert PHRASE not in output.err and str(archive) not in output.err


def test_extended_errors_while_checking_scratch_or_reading_the_source(archive, tmp_path, monkeypatch):
    private = tmp_path / "rehearse"
    private.mkdir(mode=0o700)
    with monkeypatch.context() as patch:
        patch.setattr(snapshot, "_consume", _failure(sqlite3.SQLITE_IOERR_WRITE))
        for scratch in (None, private):
            with pytest.raises(BackupError, match="^backup_io$"):
                backup.verify_backup(None, archive, PHRASE, scratch_dir=scratch)
            assert not list(private.iterdir())
    with memory_db() as db:
        with monkeypatch.context() as patch:
            patch.setattr(snapshot, "validate_schema", _failure(sqlite3.SQLITE_IOERR_READ))
            with pytest.raises(BackupError, match="^backup_io$"):
                backup.verify_backup(db, archive, PHRASE)
            with pytest.raises(BackupError, match="^backup_io$"):
                backup.create_backup(db, tmp_path / "out.swb", PHRASE)
        assert not db.in_transaction and set(tmp_path.iterdir()) == {private, archive}
        with monkeypatch.context() as patch:
            patch.setattr(snapshot, "_check", _failure(sqlite3.SQLITE_CORRUPT))
            with pytest.raises(BackupError, match="^backup_data$"):
                backup.restore_backup(db, archive, PHRASE)
        assert not val(db, "SELECT 1 FROM messages")


def test_corrupt_library_is_still_a_validation_failure(archive, tmp_path):
    path = tmp_path / "damaged.db"
    path.write_bytes(b"synthetic invalid database" * 80)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(BackupError, match="^backup_data$") as exc:
            backup.verify_backup(db, archive, PHRASE)
        assert exc.value.__context__.sqlite_errorcode == sqlite3.SQLITE_NOTADB


def test_scheduled_read_failure_reports_safe_code_and_retries(tmp_path, monkeypatch):
    folder = tmp_path / "copies"
    with memory_db() as db:
        backup.configure_backup(db, folder, PHRASE)
        with monkeypatch.context() as patch:
            patch.setattr(snapshot, "_check", _failure(sqlite3.SQLITE_IOERR_READ))
            result = backup.run_scheduled_backup(db, now=NOW)
        assert result["error"] == "backup_io" and result["next_due"] == NOW + 900
        assert not result["running"] and result["last_success"] is None
        assert val(db, "SELECT error FROM backup_settings") == "backup_io"
        assert not db.in_transaction and not list(folder.iterdir())
        result = backup.run_scheduled_backup(db, now=NOW + 900)
        assert not result["error"] and result["last_success"] == NOW + 900
        [file] = folder.iterdir()
        backup.verify_backup(None, file, PHRASE)


def test_scheduled_lease_failure_is_private(monkeypatch):
    with memory_db() as db:
        monkeypatch.setattr(schedule, "_config", _failure(sqlite3.SQLITE_CANTOPEN))
        with pytest.raises(BackupError, match="^backup_io$"):
            backup.run_scheduled_backup(db, now=NOW)


def test_read_failure_during_pruning_preserves_the_earlier_copy(tmp_path, monkeypatch):
    with memory_db() as db:
        backup.configure_backup(db, tmp_path, PHRASE, keep=1)
        backup.run_scheduled_backup(db, now=NOW)
        [first] = tmp_path.iterdir()

        def missing(*args, **kwargs):
            raise BackupError("backup_io")

        monkeypatch.setattr(schedule.retention.Receipts, "verified", missing)
        result = backup.run_scheduled_backup(db, now=NOW + 86400)
        assert result["error"] == "backup_cleanup" and result["last_success"] == NOW + 86400
        assert first.is_file() and len(list(tmp_path.iterdir())) == 2


def test_web_status_only_returns_known_codes_even_after_pause(tmp_path):
    path = tmp_path / "library.db"
    with browser(path) as client:
        assert client.post("/api/setup", json={"password": password()}).is_success
        with closing(Database(path).connect()) as db:
            backup.configure_backup(db, tmp_path / "hidden", PHRASE)
            db.execute("UPDATE backup_settings SET error='backup_io'")
        paused = client.post("/api/backup", json={"enabled": False})
        assert paused.is_success and paused.json()["status"] == "paused"
        assert paused.json()["error"] == "backup_io"
        with closing(Database(path).connect()) as db:
            db.execute("UPDATE backup_settings SET error='private-detail SELECT example FROM sample'")
        for result in (client.get("/api/settings"), client.post("/api/backup", json={"enabled": True})):
            assert result.is_success
            row = result.json()
            assert row.get("backup", row)["error"] == "backup_data"
            assert all(
                token not in result.text
                for token in (str(tmp_path), "private-detail", "SELECT", PHRASE)
            )


def test_exclusive_write_conflict_does_not_consume_a_restore_target(archive, tmp_path):
    target = Database(tmp_path / "restore.db")
    target.initialize()
    with closing(target.connect()) as first, closing(target.connect()) as second:
        first.execute("BEGIN IMMEDIATE")
        second.execute("PRAGMA busy_timeout=0")
        with pytest.raises(BackupError, match="^backup_io$") as exc:
            backup.restore_backup(second, archive, PHRASE)
        assert exc.value.__context__.sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY
        assert first.in_transaction and not second.in_transaction
        first.rollback()
        assert not val(second, "SELECT 1 FROM messages")
        backup.restore_backup(second, archive, PHRASE)
        assert val(second, "SELECT count(*) FROM messages") == 1


def test_api_storage_fault_is_generic_and_does_not_log_driver_details(tmp_path, monkeypatch, caplog):
    with browser(tmp_path / "library.db") as client:
        assert client.post("/api/setup", json={"password": password()}).is_success
        monkeypatch.setattr(backup, "set_backup_enabled", _failure(sqlite3.SQLITE_IOERR_WRITE))
        result = client.post("/api/backup", json={"enabled": True})
        assert result.status_code == 503 and result.json() == {"code": "storage"}
        assert "sensitive-provider-detail" not in caplog.text and "SELECT example" not in caplog.text
