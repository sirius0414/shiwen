"""Independent libraries assembled from synthetic values. No host secrets or profiles."""

from __future__ import annotations

import getpass
import json
import os
import sqlite3
import stat
from contextlib import closing, contextmanager

import pytest

from shiwen import backup, devices, learning, wiki
from shiwen.backup import BackupError, schedule, snapshot
from shiwen.backup.__main__ import main
from shiwen.backup.codec import Writer, encode, records
from shiwen.contracts import ScopePatch
from shiwen.db import Database, initialize_connection, prefs, put, val
from shiwen.knowledge import Candidate, Evidence

PHRASE = "for tests only · 星星与月亮"
NOW = 1_740_000_000
DAY = 86_400


class MemoryVault:
    def __init__(self):
        self.saved = {}

    def set_password(self, service, name, phrase):
        self.saved[service, name] = phrase

    def get_password(self, service, name):
        return self.saved.get((service, name))

    def delete_password(self, service, name):
        del self.saved[service, name]


@pytest.fixture(autouse=True)
def vault(monkeypatch):
    fake = MemoryVault()
    monkeypatch.setattr(schedule, "_backend", lambda: fake)
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: PHRASE)
    return fake


@contextmanager
def memory_db():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        initialize_connection(db)
        yield db


@pytest.fixture
def db():
    with memory_db() as connection:
        yield connection


def populate(db):
    """An authorized source, exclusions, evidence, a correction and a pending attempt."""
    put(
        db,
        "prefs",
        {
            "background": True,
            "reminders": True,
            "locale": "zh-CN",
            "future": "omit-me",
            "focus_scene": "Geometry",
            "focus_start": NOW,
            "focus_stop": NOW + DAY,
        },
    )
    put(db, "password", "omit-me")
    db.executescript(
        """
        INSERT INTO sessions VALUES('omit-me',1);
        INSERT INTO scopes VALUES('scope','chat','Shapes','Shapes','Geometry','Angles',0,'body',1,0,1,1,9);
        INSERT INTO exclusions VALUES('excluded','scope','old-thread','');
        INSERT INTO exclusions VALUES('muted','scope','','old-topic');
        INSERT INTO devices VALUES('omit-me','omit-me','[]',1,'omit-me',1,'omit-me',1);
        INSERT INTO access_grants VALUES('omit-me','scope');
        INSERT INTO receipts VALUES('omit-me','batch','scope','x',1,0,1,1,'success','',1,0,0,1);
        INSERT INTO windows VALUES('omit-me','scope',0,1);
        INSERT INTO messages(id,scope_id,thread_id,external_id,branch,turn_id,parent_id,role,title,received_at,
                             sent_at,precision,head,status) VALUES
            ('q','scope','thread','item-1','','turn',NULL,'user','Triangle',1,1,'message','q1','done'),
            ('a','scope','thread','item-2','','turn','item-1','assistant','Triangle',2,2,'message','a1','done'),
            ('q2','scope','thread','item-3','','more',NULL,'user','Circle',3,3,'message','q3','running');
        INSERT INTO revisions VALUES('q1','q',1,'三角形有几条边？',1,1),('a1','a',1,'Three.',1,2),
            ('q3','q2',1,'What is a circle?',1,3);
        INSERT INTO observations VALUES ('q1','omit-me','omit-me',1),('q1','omit-me-too','omit-me-too',2),
            ('a1','omit-me','omit-me',2);
        INSERT INTO jobs(id,task_key,scope_id,message_id,generation,scope_revision,policy,kind,state,
                         attempts,lease,lease_until,next_at,updated_at,reason)
            VALUES('j','omit-me','scope','q2',1,1,1,'x','running',0,1,1,1,1,'');
        INSERT INTO checkpoints VALUES('j','x','omit-me');
        INSERT INTO lookups VALUES('a','scope','omit-me','q',1,'ok');
        INSERT INTO knowledge VALUES('k','scope','shape','Triangle','v','important','角',1,1);
        INSERT INTO knowledge VALUES('k2','scope','circle','Circle','v2','auto','',1,0);
        INSERT INTO versions VALUES(
            'v','k','q1','How many sides?','Three.','','Math','Geometry','','','','',
            'confirmed',1,'{}',1,0,NULL);
        INSERT INTO versions VALUES(
            'v2','k2','q3','What is a circle?','','','Math','Geometry','','','','',
            'missing',0,'{}',3,0,NULL);
        INSERT INTO evidence VALUES('v','a1',0,6,'support'),('v','q1',0,3,'question'),('v2','q3',0,4,'question');
        INSERT INTO parts VALUES('p','q','How many sides?','k','v');
        INSERT INTO relations(id,from_id,to_id,kind,reason,confirmed,hidden,boundary)
            VALUES('edge','k','k2','related','Shapes',1,0,'Euclidean');
        INSERT INTO topic_changes VALUES('t','scope',1,'create','','topic','Shapes',4,5);
        INSERT INTO topic_items VALUES('t','k'),('t','k2');
        INSERT INTO matches VALUES('match','q2','q','related','Shapes','wrong',2);
        INSERT INTO gap_decisions VALUES('gap','k2','later',3);
        INSERT INTO gateway_settings VALUES(1,1,'omit-me','omit-me');
        INSERT INTO gateway_attempts VALUES(1,'omit-me','omit-me','generate',1,1,'x',1,'complete','',1,0,1,2);
        INSERT INTO gateway_pauses VALUES('omit-me',1,'x',1);
        ALTER TABLE messages ADD COLUMN future_private TEXT NOT NULL DEFAULT 'omit-me';
        """
    )
    for row in db.execute("SELECT id,question,answer FROM versions").fetchall():
        candidate = Candidate(
            part_id="p",
            knowledge_key="shape",
            subject="Geometry",
            scope="",
            question=row["question"],
            answer=row["answer"],
            domain="Math",
            scene="Geometry",
            topic="Shapes",
            kind="fact",
            status="ready" if row["answer"] else "missing",
            reviewable=bool(row["answer"]),
            evidence=tuple(
                Evidence(**dict(e))
                for e in db.execute(
                    """SELECT e.revision_id AS ref, m.role, e.start, e.end,
                              substr(r.text,e.start+1,e.end-e.start) AS quote,e.usage FROM evidence e
                       JOIN revisions r ON r.id=e.revision_id JOIN messages m ON m.id=r.message_id
                       WHERE e.version_id=?""",
                    (row["id"],),
                )
            ),
        )
        db.execute(
            "UPDATE versions SET candidate=? WHERE id=?", (candidate.model_dump_json(), row["id"])
        )
    attempt = learning.practice(db, "k", NOW)
    rid = attempt["id"]
    learning.act(db, rid, "miss", NOW)
    learning.act(db, rid, "assisted", NOW + 1, version=1, confirm=True)
    learning.practice(db, "k", NOW + DAY)
    db.execute("INSERT INTO review_notices VALUES(?,1,'codex:omit-me',1)", (attempt["day"],))
    db.execute("INSERT INTO review_notice_items VALUES(?,?)", (attempt["day"], rid))


def contents(file):
    with file.open("rb") as stream:
        return list(records(stream, PHRASE))


def test_migration_replays_history_without_access_or_secrets(db, tmp_path):
    populate(db)
    db.execute("UPDATE review_attempts SET format_reason='advance' WHERE grade IS NOT NULL")
    wiki.refresh(db)
    assert val(db, "SELECT count(*) FROM wiki_topics")
    backup.configure_backup(db, tmp_path / "auto", PHRASE)
    file = tmp_path / "sample.swb"
    card = dict(db.execute("SELECT * FROM review_cards").fetchone())
    # Derived state is deliberately untrusted. The restored card must come from the ratings.
    db.execute("UPDATE review_cards SET state='omit-me',due=0")
    db.execute("UPDATE review_attempts SET state='omit-me',due=0")
    meta = backup.create_backup(db, file, PHRASE, now=NOW)
    assert meta == backup.verify_backup(db, file, PHRASE)
    assert meta["counts"]["review_changes"] == meta["counts"]["exclusions"] == 2
    assert meta["counts"]["observations"] == 3
    assert b"Triangle" not in file.read_bytes()
    assert PHRASE.encode() not in file.read_bytes()
    plaintext = repr(contents(file))
    assert "Triangle" in plaintext and "omit-me" not in plaintext and PHRASE not in plaintext
    assert val(db, "SELECT enabled FROM scopes") == 1
    assert val(db, "SELECT paused FROM scopes") == 0
    if os.name != "nt":
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    with memory_db() as dest:
        assert backup.restore_backup(dest, file, PHRASE, now=NOW + DAY * 2) == meta
        settings = prefs(dest)
        assert settings.paused and not settings.background and not settings.reminders
        assert settings.locale == "zh-CN" and val(dest, "SELECT count(*) FROM local_config") == 1
        assert (settings.focus_scene, settings.focus_start, settings.focus_stop) == (
            "Geometry",
            NOW,
            NOW + DAY,
        )
        assert val(dest, "SELECT channel FROM review_notices") == "codex"
        assert tuple(
            dest.execute("SELECT enabled,paused,lookup,allow_model,revision FROM scopes").fetchone()
        ) == (0, 1, 0, 0, 10)
        assert val(dest, "SELECT count(*) FROM visible_versions") == 0
        for name in (
            "devices",
            "sessions",
            "access_grants",
            "receipts",
            "windows",
            "jobs",
            "checkpoints",
            "gateway_settings",
            "gateway_attempts",
            "gateway_pauses",
            "lookups",
            "backup_settings",
            "search_documents",
            "search_vectors",
            "wiki_topics",
            "wiki_members",
            "wiki_facts",
            "wiki_suggestions",
        ):
            assert val(dest, f"SELECT count(*) FROM {name}") == 0
        for name in (
            "relations",
            "evidence",
            "matches",
            "gap_decisions",
            "review_changes",
            "exclusions",
            "topic_changes",
            "topic_items",
        ):
            assert [tuple(r) for r in db.execute(f"SELECT * FROM {name}")] == [
                tuple(r) for r in dest.execute(f"SELECT * FROM {name}")
            ]
        assert val(dest, "SELECT count(DISTINCT device_id) FROM observations") == 2
        assert val(dest, "SELECT count(DISTINCT device_label) FROM observations") == 2
        assert val(dest, "SELECT text FROM revisions WHERE id='q1'") == "三角形有几条边？"
        assert val(dest, "SELECT status FROM messages WHERE id='q2' AND dirty=1") == "needs_review"
        assert (
            val(dest, "SELECT invalidated_at FROM review_attempts WHERE grade IS NULL") == NOW + DAY * 2
        )
        assert dict(dest.execute("SELECT * FROM review_cards").fetchone()) == card
        assert val(dest, "SELECT grade FROM review_attempts WHERE grade IS NOT NULL") == "assisted"
        assert (
            val(dest, "SELECT format_reason FROM review_attempts WHERE grade IS NOT NULL") == "advance"
        )
        assert val(dest, "SELECT count(*) FROM review_notice_items") == 1
        # Explicit authorization checks the earlier question boundaries before restoring practice.
        assert val(dest, "SELECT check_prompt FROM practice_checks WHERE version_id='v'") == 1
        with snapshot.transaction(dest, write=True):
            devices.patch_scope(dest, "scope", ScopePatch(enabled=True), NOW + DAY * 2 + 1)
        assert not val(dest, "SELECT 1 FROM practice_checks WHERE version_id='v'")
        wiki.refresh(dest)
        assert val(dest, "SELECT count(*) FROM wiki_topics") == val(
            db, "SELECT count(*) FROM wiki_topics"
        )
        assert val(dest, "SELECT count(*) FROM active_versions") == 2
        assert val(dest, "SELECT count(*) FROM active_versions WHERE eligible") == 1
        assert dest.execute("PRAGMA foreign_key_check").fetchone() is None


def test_bad_data_rolls_back_to_empty(db, tmp_path):
    populate(db)
    file = tmp_path / "copy.swb"
    backup.create_backup(db, file, PHRASE)
    raw = file.read_bytes()
    with memory_db() as dest:
        with pytest.raises(BackupError, match="backup_invalid"):
            backup.restore_backup(dest, file, "a different synthetic phrase")
        for damaged in (raw[:-1], raw + b"unexpected", raw[:-1] + bytes([raw[-1] ^ 1])):
            file.write_bytes(damaged)
            with pytest.raises(BackupError, match="backup_invalid"):
                backup.restore_backup(dest, file, PHRASE)
            assert val(dest, "SELECT count(*) FROM messages") == 0
            assert val(dest, "SELECT count(*) FROM local_config") == 0
            assert not dest.in_transaction
        file.write_bytes(raw)
        backup.restore_backup(dest, file, PHRASE)


@pytest.mark.parametrize(
    "layout",
    ("initial", "topics", "format", "separations", "relations", "mirrors", "guidance", "exclusions"),
)
def test_restore_prior_layout_into_empty_current_schema(db, tmp_path, layout):
    with_topics = layout != "initial"
    with_formats = layout not in {"initial", "topics"}
    populate(db)
    db.execute("UPDATE review_attempts SET format_reason='retry' WHERE grade IS NOT NULL")
    file = tmp_path / "old.swb"
    backup.create_backup(db, file, PHRASE)
    data = contents(file)
    assert data[0][1].pop() == 3
    shape = data[0][1][2]
    assert shape.pop()[0] == "revision_parents"
    messages = next(i for i, (name, _) in enumerate(shape) if name == "messages")
    assert shape[messages][1].pop() == "split_version"
    assert shape[messages][1][-3:] == ["metadata_at", "thread_updated_at", "metadata_revision"]
    del shape[messages][1][-3:]
    if layout != "exclusions":
        assert shape.pop()[0] == "exclusion_receipts"
    with_guidance = layout in {"guidance", "exclusions"}
    if layout not in {"mirrors", "guidance", "exclusions"}:
        assert shape.pop()[0] == "restored_mirrors"
    if layout not in {"relations", "mirrors", "guidance", "exclusions"}:
        assert shape.pop()[0] == "relation_reviews"
    if layout not in {"separations", "relations", "mirrors", "guidance", "exclusions"}:
        assert shape.pop()[0] == "separations"
        assert [name for name, _ in shape[-2:]] == ["topic_changes", "topic_items"]
    attempts = next(i for i, (name, _) in enumerate(shape) if name == "review_attempts")
    assert shape[attempts][1][-2:] == ["guidance", "hint2_at"]
    if not with_guidance:
        del shape[attempts][1][-2:]
    if not with_formats:
        assert shape[attempts][1].pop() == "format_reason"
    links = next(i for i, (name, _) in enumerate(shape) if name == "relations")
    if not with_topics:
        del shape[-2:]
        assert shape[links][1].pop() == "boundary"
    with file.open("wb") as stream:
        writer = Writer(stream, PHRASE)
        for kind, value in data:
            if kind == b"R":
                index, rows = value
                if index >= len(shape):
                    continue
                if index == messages:
                    for row in rows:
                        del row[-4:]
                if index == attempts and not with_guidance:
                    for row in rows:
                        del row[-2:]
                if (not with_formats and index == attempts) or (not with_topics and index == links):
                    for row in rows:
                        row.pop()
                if not with_topics and shape[index][0] == "local_config":
                    raw = json.loads(rows[0][1])
                    for key in ("focus_scene", "focus_start", "focus_stop"):
                        raw.pop(key)
                    rows[0][1] = json.dumps(raw)
            if kind == b"E":
                value = value[: len(shape)]
            writer.write(kind, encode(value))
    with memory_db() as dest:
        metadata = backup.verify_backup(None, file, PHRASE)
        assert metadata == backup.restore_backup(dest, file, PHRASE)
        assert not val(
            dest,
            "SELECT count(*) FROM messages WHERE metadata_at IS NOT NULL OR thread_updated_at IS NOT NULL OR metadata_revision IS NOT NULL",
        )
        assert not val(dest, "SELECT 1 FROM messages WHERE split_version<>1")
        assert val(dest, "SELECT boundary FROM relations") == ("Euclidean" if with_topics else "")
        assert val(dest, "SELECT count(*) FROM topic_changes") == int(with_topics)
        assert prefs(dest).focus_start == (NOW if with_topics else None)
        assert prefs(dest).focus_scene == ("Geometry" if with_topics else "")
        assert val(dest, "SELECT format_reason FROM review_attempts WHERE grade IS NOT NULL") == (
            "retry" if with_formats else None
        )
        assert bool(val(dest, "SELECT count(*) FROM review_attempts WHERE guidance IS NOT NULL")) == (
            with_guidance
        )
        assert not val(dest, "SELECT count(*) FROM review_attempts WHERE hint2_at IS NOT NULL")
        assert not val(dest, "SELECT count(*) FROM exclusion_receipts")
        assert val(dest, "SELECT count(*) FROM review_cards") == 1
        assert val(dest, "SELECT count(*) FROM restored_messages") == 3
        assert not val(dest, "SELECT 1 FROM jobs")
        assert not val(dest, "SELECT 1 FROM gateway_attempts")


@pytest.mark.parametrize("prior", [True, False])
def test_restore_boundary_versions_keeps_independent_metadata_clocks(db, tmp_path, prior):
    populate(db)
    db.execute("""UPDATE messages SET metadata_at=20,thread_updated_at=10,
                  metadata_revision=1,split_version=2 WHERE id='q'""")
    file = tmp_path / "source.swb"
    backup.create_backup(db, file, PHRASE)
    if prior:
        data = contents(file)
        assert data[0][1].pop() == 3
        shape = data[0][1][2]
        assert shape.pop()[0] == "revision_parents"
        assert data[-1][0] == b"E" and data[-1][1].pop() == 0
        column = next(i for i, (name, _) in enumerate(shape) if name == "messages")
        assert shape[column][1].pop() == "split_version"
        with file.open("wb") as out:
            writer = Writer(out, PHRASE)
            for kind, value in data:
                if kind == b"R" and value[0] == column:
                    for row in value[1]:
                        row.pop()
                writer.write(kind, encode(value))
    with memory_db() as dest:
        assert backup.verify_backup(None, file, PHRASE) == backup.restore_backup(dest, file, PHRASE)
        assert tuple(
            dest.execute("""SELECT metadata_at,thread_updated_at,metadata_revision,
                                 split_version FROM messages WHERE id='q'""").fetchone()
        ) == (20, 10, 1, 1 if prior else 2)
        assert val(dest, "SELECT split_version FROM messages WHERE id='q2'") == 1


def test_topic_history_requires_members(db, tmp_path):
    populate(db)
    db.execute(
        "INSERT INTO topic_changes VALUES('empty','scope',2,'rename','topic','','Renamed',9,NULL)"
    )
    with pytest.raises(BackupError, match="backup_relations"):
        backup.create_backup(db, tmp_path / "invalid.swb", PHRASE)
    assert not list(tmp_path.iterdir())


def test_authenticated_invalid_payloads_rejected(db, tmp_path):
    populate(db)
    file = tmp_path / "copy.swb"
    backup.create_backup(db, file, PHRASE)
    original = contents(file)
    cases = {
        "columns": "backup_format",
        "settings": "backup_format",
        "counts": "backup_counts",
        "evidence": "backup_relations",
        "head": "backup_relations",
        "split_flag": "backup_data",
        "split_type": "backup_data",
        "split_unknown": "backup_data",
    }
    for case, issue in cases.items():
        data = [(kind, json.loads(encode(value))) for kind, value in original]
        schema = data[0][1][2]
        if case == "columns":
            schema[0][0] = "sessions"
        elif case == "counts":
            data[-1][1][0] += 1
        else:
            table, column, new = {
                "settings": ("local_config", "key", "password"),
                "evidence": ("evidence", "end", 900),
                "head": ("messages", "head", "a1"),
                "split_flag": ("messages", "split_version", True),
                "split_type": ("messages", "split_version", "2"),
                "split_unknown": ("messages", "split_version", 4),
            }[case]
            for kind, value in data:
                if kind == b"R" and schema[value[0]][0] == table:
                    value[1][0][schema[value[0]][1].index(column)] = new
        with file.open("wb") as out:
            writer = Writer(out, PHRASE)
            for kind, value in data:
                writer.write(kind, encode(value))
        with memory_db() as dest:
            with pytest.raises(BackupError, match=issue):
                backup.restore_backup(dest, file, PHRASE)
            assert val(dest, "SELECT count(*) FROM local_config") == 0
            assert not dest.in_transaction


def test_never_replace_file_or_merge_into_existing_database(db, tmp_path, monkeypatch):
    file = tmp_path / "out.swb"
    file.write_bytes(b"existing")
    with pytest.raises(BackupError, match="backup_exists"):
        backup.create_backup(db, file, PHRASE)
    assert file.read_bytes() == b"existing"
    file.unlink()
    real_publish = snapshot.publish

    def competing_owner(temporary, output):
        output.write_bytes(b"existing")
        real_publish(temporary, output)

    with monkeypatch.context() as m, pytest.raises(BackupError, match="backup_exists"):
        m.setattr(snapshot, "publish", competing_owner)
        backup.create_backup(db, file, PHRASE)
    assert file.read_bytes() == b"existing"
    file.unlink()
    backup.create_backup(db, file, PHRASE)
    put(db, "password", "omit-me")
    with pytest.raises(BackupError, match="backup_not_empty"):
        backup.restore_backup(db, file, PHRASE)
    assert val(db, "SELECT count(*) FROM local_config") == 1
    assert list(tmp_path.iterdir()) == [file]


def test_demo_and_inconsistent_data_are_not_published(db, tmp_path, vault):
    put(db, "demo", True)
    with pytest.raises(BackupError, match="backup_demo"):
        backup.configure_backup(db, tmp_path, PHRASE)
    assert not vault.saved
    file = tmp_path / "copy.swb"
    with pytest.raises(BackupError, match="backup_demo"):
        backup.create_backup(db, file, PHRASE)
    db.execute("DELETE FROM local_config")
    populate(db)
    db.execute("UPDATE knowledge SET active_id='v2' WHERE id='k'")
    with pytest.raises(BackupError, match="backup_relations"):
        backup.create_backup(db, file, PHRASE)
    assert not list(tmp_path.iterdir())
    assert not db.in_transaction


def test_batched_rows_and_mirror_order(db, tmp_path):
    populate(db)
    db.execute("UPDATE messages SET mirror_key='same' WHERE id IN ('q','q2')")
    db.executemany(
        "INSERT INTO exclusions VALUES(?,'scope',?,'')",
        [(f"omit-{i}", f"thread-{i}") for i in range(2050)],
    )
    db.execute(
        "UPDATE revisions SET text=? WHERE id='a1'", ("Three." + "example · " * 49_999 + "1234",)
    )
    file = tmp_path / "copy.swb"
    info = backup.create_backup(db, file, PHRASE)
    assert info["counts"]["exclusions"] == 2052
    with memory_db() as dest:
        backup.restore_backup(dest, file, PHRASE)
        dest.execute("UPDATE scopes SET enabled=1")
        assert val(dest, "SELECT id FROM visible_messages WHERE mirror_key='same'") == "q"
        assert val(dest, "SELECT length(text) FROM revisions WHERE id='a1'") == 500_000


def test_schedule_retains_only_own_valid_copies(db, tmp_path, vault):
    assert backup.get_backup_status(db)["status"] == "unconfigured"
    with pytest.raises(BackupError, match="backup_not_configured"):
        backup.set_backup_enabled(db, True)
    backup.configure_backup(db, tmp_path, PHRASE, interval_days=2, keep=2)
    assert PHRASE not in repr(dict(db.execute("SELECT * FROM backup_settings").fetchone()))
    assert list(vault.saved.values()) == [PHRASE]
    result = backup.run_scheduled_backup(db, now=NOW)
    assert result["status"] == "ok" and result["next_due"] == NOW + DAY * 2
    assert PHRASE not in repr(result) and str(tmp_path) not in repr(result)
    (first,) = tmp_path.glob("*.swb")
    assert backup.run_scheduled_backup(db, now=NOW + DAY)["last_at"] == NOW
    assert backup.set_backup_enabled(db, False)["status"] == "paused"
    assert backup.run_scheduled_backup(db, now=NOW + DAY * 2)["last_at"] == NOW
    assert backup.set_backup_enabled(db, True)["enabled"]
    # Damaged and manually created files must neither expire nor displace valid copies.
    bad = tmp_path / first.name.replace(f"{NOW:012d}", f"{NOW + DAY:012d}")
    bad.write_bytes(b"damaged")
    manual = tmp_path / first.name.replace(f"{NOW:012d}", f"{NOW + DAY + 1:012d}")
    backup.create_backup(db, manual, PHRASE, now=NOW + DAY + 1)
    backup.run_scheduled_backup(db, now=NOW + DAY * 2)
    assert first.exists()
    backup.run_scheduled_backup(db, now=NOW + DAY * 4)
    assert not first.exists() and manual.exists() and bad.is_file()
    assert len(list(tmp_path.glob("*.swb"))) == 4
    original = set(tmp_path.iterdir())
    backup.configure_backup(db, tmp_path, PHRASE, keep=1)
    assert list(vault.saved.values()) == [PHRASE]
    backup.run_scheduled_backup(db, now=NOW + DAY * 6)
    assert original < set(tmp_path.iterdir())
    backup.forget_backup(db)
    assert not vault.saved and len(list(tmp_path.glob("*.swb"))) == 5
    assert backup.get_backup_status(db)["status"] == "unconfigured"


def test_schedule_interruption_cancels_publication(db, tmp_path, monkeypatch):
    backup.configure_backup(db, tmp_path, PHRASE)
    actual_stage = schedule.stage

    @contextmanager
    def paused(*args):
        with actual_stage(*args) as staged:
            assert backup.run_scheduled_backup(db, now=NOW)["running"]
            backup.set_backup_enabled(db, False)
            yield staged

    monkeypatch.setattr(schedule, "stage", paused)
    assert backup.run_scheduled_backup(db, now=NOW)["status"] == "paused"
    assert not list(tmp_path.iterdir())


def test_schedule_failure_is_private_and_retry_is_bounded(db, tmp_path, vault, monkeypatch):
    def locked():
        raise OSError("omit-me")

    with monkeypatch.context() as m, pytest.raises(BackupError, match="^backup_keyring$"):
        m.setattr(schedule, "_backend", locked)
        backup.configure_backup(db, tmp_path, PHRASE)
    assert not vault.saved
    assert not backup.get_backup_status(db)["configured"]
    backup.configure_backup(db, tmp_path, PHRASE)
    with monkeypatch.context() as m:
        m.setattr(schedule, "_backend", locked)
        status = backup.run_scheduled_backup(db, now=NOW)
        assert status["error"] == "backup_keyring" and status["next_due"] == NOW + 900
        assert "omit-me" not in repr(status)
        assert not list(tmp_path.iterdir())
    assert backup.run_scheduled_backup(db, now=NOW + 899)["last_attempt"] == NOW
    assert backup.run_scheduled_backup(db, now=NOW + 900)["status"] == "ok"
    db.execute("UPDATE backup_settings SET lease_id='expired',lease_until=?", (NOW + DAY,))
    assert backup.run_scheduled_backup(db, now=NOW + 2 * DAY)["status"] == "ok"
    assert len(list(tmp_path.iterdir())) == 2


def test_invalid_options_do_not_start_writes(db, tmp_path):
    for phrase in ("", "short", " " * 50, "x" * 257, PHRASE + "\n", PHRASE + "\x00", PHRASE + "\ud800"):
        with pytest.raises(BackupError, match="backup_passphrase"):
            backup.create_backup(db, tmp_path / "copy.swb", phrase)
    for n in (0, True, 366):
        with pytest.raises(BackupError, match="backup_settings"):
            backup.configure_backup(db, tmp_path, PHRASE, interval_days=n)
    db.execute("BEGIN")
    with pytest.raises(BackupError, match="backup_transaction"):
        backup.create_backup(db, tmp_path / "copy.swb", PHRASE)
    assert db.in_transaction
    db.rollback()
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits and symbolic links")
def test_reject_untrusted_destinations(db, tmp_path, vault):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o770)
    symlink = tmp_path / "link"
    symlink.symlink_to(shared, target_is_directory=True)
    for directory in (shared, symlink):
        with pytest.raises(BackupError, match="backup_io"):
            backup.configure_backup(db, directory, PHRASE)
        with pytest.raises(BackupError, match="backup_io"):
            backup.create_backup(db, directory / "copy.swb", PHRASE)
    assert not vault.saved and not list(shared.iterdir())


def test_local_cli(tmp_path, capsys, monkeypatch, vault):
    source = tmp_path / "source"
    target = tmp_path / "target"
    output = str(tmp_path / "copy.swb")
    library = Database(source)
    library.initialize()
    with closing(library.connect()) as db:
        populate(db)
    args = ["--lang", "en", "--db", str(source)]
    restore = ["--lang", "zh-CN", "--db", str(target), "restore", output]
    assert main(["--lang", "zh-CN", "--help"]) == 0
    assert "内存中演练" in capsys.readouterr().out
    assert main([*args, "create", output]) == 0
    assert "saved and checked" in capsys.readouterr().out
    assert main(["--lang", "en", "verify", output]) == 0
    assert "integrity checks passed" in capsys.readouterr().out
    assert main(restore) == 0
    assert "重新授权" in capsys.readouterr().out
    assert main(restore) == 1
    assert "空库" in capsys.readouterr().err
    assert main([*args, "configure", str(tmp_path / "auto"), "--keep", "3"]) == 0
    for command in ("status", "pause", "resume", "run", "forget"):
        assert main([*args, command]) == 0
    assert not vault.saved
    assert main([*args, "create", output, "--passphrase", PHRASE]) == 2
    prompts = iter(["one", "two"])
    monkeypatch.setattr(getpass, "getpass", lambda _: next(prompts))
    assert main([*args, "create", output]) == 1
    out, err = capsys.readouterr()
    assert "Use a passphrase" in err and PHRASE not in out + err and str(tmp_path) not in out + err


@pytest.mark.parametrize("mode", ["normal", "wrong", "interrupted"])
def test_serial_rehearsal_uses_only_the_chosen_directory(db, tmp_path, monkeypatch, mode):
    from pathlib import Path

    populate(db)
    archive = tmp_path / "sample.swb"
    backup.create_backup(db, archive, PHRASE, now=NOW)
    folder = tmp_path / "scratch"
    folder.mkdir(mode=0o700)
    original = snapshot.restore_backup
    active = []

    def observed(conn, path, secret):
        entry = Path(conn.execute("PRAGMA database_list").fetchone()[2])
        assert entry.parent.parent.samefile(folder)
        assert entry.is_file()
        if os.name == "posix":
            assert not entry.stat().st_mode & 0o077
        active.append(entry)
        if mode == "interrupted":
            raise KeyboardInterrupt
        return original(conn, path, secret)

    monkeypatch.setattr(snapshot, "restore_backup", observed)
    if mode == "normal":
        result = backup.verify_backup(None, archive, PHRASE, scratch_dir=folder)
        assert result["created_at"] == NOW and result["counts"]["messages"]
    else:
        with pytest.raises(KeyboardInterrupt if mode == "interrupted" else BackupError):
            backup.verify_backup(None, archive, PHRASE + "x", scratch_dir=folder)
    assert len(active) == 1 and not active[0].exists() and not list(folder.iterdir())


def test_rehearsal_cli_warns_before_disk_use_and_keeps_paths_private(db, tmp_path, capsys):
    populate(db)
    archive = tmp_path / "check.swb"
    backup.create_backup(db, archive, PHRASE)
    private = tmp_path / "checked"
    private.mkdir(mode=0o700)
    args = ["verify", str(archive), "--scratch", str(private)]
    for language, label in (("zh-CN", "未加密"), ("en", "Unencrypted")):
        assert main(["--lang", language, *args]) == 0
        out, err = capsys.readouterr()
        assert label in err and str(tmp_path) not in err + out
        assert not list(private.iterdir())
    assert main(["--db", str(tmp_path / "unused"), "status", "--scratch", str(private)]) == 2
    if os.name == "posix":
        private.chmod(0o750)
        with pytest.raises(BackupError, match="backup_private_directory"):
            backup.verify_backup(None, archive, PHRASE, scratch_dir=private)


@pytest.mark.parametrize("step", ["before", "read", "verify", "publish"])
def test_schedule_shutdown_never_publishes_a_partial_file(db, tmp_path, monkeypatch, step):
    populate(db)
    backup.configure_backup(db, tmp_path, PHRASE)
    stopped = step == "before"
    write = snapshot.Writer.write
    consume = snapshot._consume
    stage = schedule.stage

    def reading(self, kind, payload):
        nonlocal stopped
        write(self, kind, payload)
        if kind == b"R" and step == "read":
            stopped = True

    def recheck(*args, **kwargs):
        nonlocal stopped
        if step == "verify":
            stopped = True
        return consume(*args, **kwargs)

    @contextmanager
    def staged(*args, **kwargs):
        nonlocal stopped
        with stage(*args, **kwargs) as ready:
            if step == "publish":
                stopped = True
            yield ready

    with monkeypatch.context() as m:
        m.setattr(snapshot.Writer, "write", reading)
        m.setattr(snapshot, "_consume", recheck)
        m.setattr(schedule, "stage", staged)
        outcome = backup.run_scheduled_backup(db, now=NOW, stopping=lambda: stopped)
    assert stopped
    assert not list(tmp_path.iterdir())
    assert not outcome["running"] and not outcome["error"] and outcome["last_success"] is None
    assert bool(outcome["last_attempt"]) == (step != "before")
    assert backup.run_scheduled_backup(db, now=NOW + 1)["status"] == "ok"
    assert len(list(tmp_path.iterdir())) == 1


def test_historical_mirror_guards_survive_repeated_restore_within_current_grants(db, tmp_path):
    from shiwen.db import day, digest, uid

    populate(db)
    mid, head = uid(), uid()
    marker = digest("synthetic historical answer")
    db.execute(
        """INSERT INTO messages(id,scope_id,thread_id,external_id,branch,turn_id,parent_id,
           role,title,received_at,sent_at,precision,day,head,status,mirror_key)
           VALUES(?,'scope','a different thread','response','','','not-yet-received','assistant','',
                  ?,?,'message',?,?,'stored',?)""",
        (mid, NOW, NOW, day(NOW), head, marker),
    )
    db.execute("INSERT INTO revisions VALUES(?,?,1,'Water collects in a basin.',1,?)", (head, mid, NOW))
    first = tmp_path / "first.swb"
    assert backup.create_backup(db, first, PHRASE)["counts"]["restored_mirrors"] == 0
    # Losing a mirror before the first transfer protects the destination only.
    db.execute("UPDATE messages SET mirror_key=NULL WHERE id=?", (mid,))
    assert not val(db, "SELECT 1 FROM restored_messages")
    assert val(db, "SELECT mirror_key FROM prior_mirrors WHERE message_id=?", (mid,)) == marker
    migrated = tmp_path / "prior.swb"
    assert backup.create_backup(db, migrated, PHRASE)["counts"]["restored_mirrors"] == 1
    with memory_db() as dest:
        backup.restore_backup(dest, migrated, PHRASE)
        assert val(dest, "SELECT mirror_key FROM restored_mirrors WHERE message_id=?", (mid,)) == marker
        assert not val(dest, "SELECT 1 FROM prior_mirrors")
    db.execute("DELETE FROM messages WHERE id=?", (mid,))
    assert not val(db, "SELECT 1 FROM prior_mirrors")
    next_copy = tmp_path / "next.swb"
    with memory_db() as second:
        backup.restore_backup(second, first, PHRASE)
        second.execute("UPDATE messages SET mirror_key=NULL WHERE id=?", (mid,))
        for name, change in (
            ("off", "UPDATE scopes SET enabled=0"),
            ("date", f"UPDATE scopes SET enabled=1,first_at={NOW + 1}"),
            ("excluded", "UPDATE scopes SET enabled=1,first_at=0"),
        ):
            second.execute(change)
            if name == "excluded":
                # A shared identity follows its owner's reversible thread exclusion.
                second.execute(
                    "INSERT INTO exclusions VALUES('m','scope','old-thread',?)", ("mirror:" + marker,)
                )
            meta = backup.create_backup(second, tmp_path / (name + ".swb"), PHRASE)
            assert meta["counts"]["restored_mirrors"] == 0
        second.execute("DELETE FROM exclusions WHERE id='m'")
        meta = backup.create_backup(second, next_copy, PHRASE)
        assert meta["counts"]["restored_mirrors"] == 1
        second.execute("DELETE FROM messages WHERE id=?", (mid,))
        assert not val(second, "SELECT 1 FROM restored_mirrors")
    with memory_db() as dest:
        assert backup.restore_backup(dest, next_copy, PHRASE) == meta
        assert val(dest, "SELECT mirror_key FROM restored_mirrors WHERE message_id=?", (mid,)) == marker
        assert not val(dest, "SELECT 1 FROM scopes WHERE enabled OR allow_model")
        assert not val(dest, "SELECT 1 FROM jobs")
        assert not dest.execute("PRAGMA foreign_key_check").fetchall()
    frames = contents(next_copy)
    shape = frames[0][1][2]
    mirror_pos = shape.index(["restored_mirrors", ["message_id", "mirror_key"]])
    assert frames[-2] == (b"R", [mirror_pos, [[mid, marker]]])
    broken = tmp_path / "bad.swb"
    for record, reason in (
        (["plain text", marker], "backup_format"),
        ([mid, "not a digest"], "backup_format"),
        ([mid, marker.upper()], "backup_format"),
        ([mid, None], "backup_format"),
        ([uid(), marker], "backup_relations"),
    ):
        frames[-2] = (b"R", [mirror_pos, [record]])
        with broken.open("wb") as stream:
            writer = Writer(stream, PHRASE)
            for kind, value in frames:
                writer.write(kind, encode(value))
        with memory_db() as dest:
            with pytest.raises(BackupError, match=reason):
                backup.restore_backup(dest, broken, PHRASE)
            assert not val(dest, "SELECT 1 FROM restored_messages")
            assert not val(dest, "SELECT 1 FROM messages")


def test_initialize_previous_library_before_exporting_restoration_guards(db, tmp_path):
    from shiwen.db import SCHEMA_VERSION

    populate(db)
    db.executescript("""
        DROP TRIGGER restored_copy;
        DROP TRIGGER restored_identity;
        DROP TRIGGER prior_identity;
        DROP TRIGGER restored_prior;
        DROP TABLE prior_mirrors;
        DROP TABLE restored_mirrors;
        DROP TABLE restored_messages;
        PRAGMA user_version=8;
    """)
    initialize_connection(db)
    assert val(db, "PRAGMA user_version") == SCHEMA_VERSION
    assert not val(db, "SELECT 1 FROM restored_messages")
    assert val(db, "SELECT count(*) FROM messages") == 3
    output = tmp_path / "after-upgrade.swb"
    metadata = backup.create_backup(db, output, PHRASE)
    with memory_db() as restored:
        assert backup.restore_backup(restored, output, PHRASE) == metadata
        assert val(restored, "SELECT count(*) FROM restored_messages") == 3
        assert val(restored, "SELECT count(*) FROM review_changes") == 2
        assert not val(restored, "SELECT 1 FROM gateway_attempts")


def test_retention_checks_all_bytes_and_authenticates_before_expiring(db, tmp_path, monkeypatch):
    from shiwen.backup import retention

    backup.configure_backup(db, tmp_path, PHRASE, keep=3)
    for index in range(3):
        assert backup.run_scheduled_backup(db, now=NOW + index * DAY)["status"] == "ok"
    oldest, good, damaged = sorted(tmp_path.glob("*.swb"))
    timestamp = damaged.stat()
    data = bytearray(damaged.read_bytes())
    data[len(data) // 2] ^= 1
    damaged.write_bytes(data)
    os.utime(damaged, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
    reread, decoded = [], []
    digest, inspect = retention._digest, retention.inspect_archive

    def count(path, stopping):
        reread.append(path)
        return digest(path, stopping)

    def verify(path, *args, **kwargs):
        decoded.append(path)
        return inspect(path, *args, **kwargs)

    monkeypatch.setattr(retention, "_digest", count)
    monkeypatch.setattr(retention, "inspect_archive", verify)
    backup.run_scheduled_backup(db, now=NOW + 3 * DAY)
    assert oldest.exists() and good.exists() and damaged.exists()
    assert set(reread) == {oldest, good, damaged}
    assert not decoded
    backup.run_scheduled_backup(db, now=NOW + 4 * DAY)
    assert not oldest.exists() and good.exists() and damaged.exists()
    assert decoded == [oldest]
    assert len(list(tmp_path.glob("*.swb"))) == 4


def test_prior_process_or_different_phrase_cannot_supply_a_retention_receipt(db, tmp_path, monkeypatch):
    from shiwen.backup import retention

    backup.configure_backup(db, tmp_path, PHRASE, keep=2)
    for index in range(2):
        backup.run_scheduled_backup(db, now=NOW + index * DAY)
    old, new = sorted(tmp_path.glob("*.swb"))
    owner = old.name.split("-")[1]
    bad = PHRASE + "x"
    with pytest.raises(BackupError, match="backup_invalid"):
        retention.Receipts(owner, bad).verified(new, bad, NOW + DAY, retained=True, stopping=None)
    calls = []
    check = retention.inspect_archive

    def counted(path, *args, **kwargs):
        calls.append(path)
        return check(path, *args, **kwargs)

    monkeypatch.setattr(retention, "_KEY", os.urandom(32))
    monkeypatch.setattr(retention, "inspect_archive", counted)
    backup.run_scheduled_backup(db, now=NOW + 2 * DAY)
    assert calls == [new, old]
    assert not old.exists()


def test_moved_retained_archive_stops_cleanup(db, tmp_path, monkeypatch):
    from shiwen.backup import retention

    backup.configure_backup(db, tmp_path, PHRASE, keep=2)
    for index in range(2):
        backup.run_scheduled_backup(db, now=NOW + index * DAY)
    old, counted = sorted(tmp_path.glob("*.swb"))
    verify = retention.inspect_archive

    def move(path, *args, **kwargs):
        result = verify(path, *args, **kwargs)
        if path == old:
            counted.rename(tmp_path / "moved.swb")
        return result

    monkeypatch.setattr(retention, "inspect_archive", move)
    result = backup.run_scheduled_backup(db, now=NOW + 2 * DAY)
    assert result["error"] == "backup_cleanup"
    assert result["last_success"] == NOW + 2 * DAY
    assert old.exists()


def test_second_hint_round_trip_without_fabricating_an_attempt(db, tmp_path):
    populate(db)
    rid = val(db, "SELECT id FROM review_attempts WHERE grade IS NULL")
    first = learning.act(db, rid, "hint", NOW + DAY + 2)
    second = learning.act(db, rid, "hint2", NOW + DAY + 10)
    assert first["has_hint2"] and first["hint2"] is None
    assert second["hint2"] and second["hint2_at"] == NOW + DAY + 10
    assert val(db, "SELECT count(*) FROM review_changes") == 2
    learning.act(db, rid, "assisted", NOW + DAY + 20)
    query = "SELECT id,kind,hint,hint_at,hint2_at,guidance,grade,answered_at,version FROM review_attempts ORDER BY seq"
    before = list(map(tuple, db.execute(query)))
    archive = tmp_path / "hint.swb"
    backup.create_backup(db, archive, PHRASE)
    with memory_db() as dest:
        backup.restore_backup(dest, archive, PHRASE, now=NOW + DAY * 2)
        assert list(map(tuple, dest.execute(query))) == before
        assert val(dest, "SELECT count(*) FROM review_changes") == 3
        assert not val(dest, "SELECT count(*) FROM devices")
        assert not val(dest, "SELECT count(*) FROM history_sweeps")
        assert not val(dest, "SELECT count(*) FROM side_receipts")


def test_invalid_template_or_hint_sequence_rolls_back_the_archive(db, tmp_path):
    populate(db)
    path = tmp_path / "source.swb"
    backup.create_backup(db, path, PHRASE)
    original = contents(path)
    altered = tmp_path / "changed.swb"
    invalid = [
        {"guidance": "unknown"},
        {"guidance": "v1/en/compare/boundary/plain"},
        {"guidance": "v1/en/recall/none/plain", "hint_at": NOW, "hint2_at": NOW},
        {"hint2_at": NOW},
        {"hint_at": NOW, "hint2_at": NOW - 1},
        {"hint_at": NOW, "hint2_at": NOW + 1},
        {"hint_at": NOW, "hint2_at": str(NOW)},
    ]
    for changes in invalid:
        frames = [(kind, json.loads(encode(value))) for kind, value in original]
        tables = frames[0][1][2]
        for kind, value in frames:
            if kind == b"R" and tables[value[0]][0] == "review_attempts":
                cols = tables[value[0]][1]
                first = value[1][0]
                assert first[cols.index("kind")] == "recall"
                assert first[cols.index("answered_at")] == NOW
                for key, field in changes.items():
                    first[cols.index(key)] = field
        with altered.open("wb") as output:
            writer = Writer(output, PHRASE)
            for kind, value in frames:
                writer.write(kind, encode(value))
        with memory_db() as dest:
            with pytest.raises(BackupError, match="backup_data|backup_relations"):
                backup.restore_backup(dest, altered, PHRASE)
            assert val(dest, "SELECT count(*) FROM messages") == 0
            assert val(dest, "SELECT count(*) FROM review_attempts") == 0
            assert not dest.in_transaction


def test_exclusion_receipts_require_a_matching_marker_and_time(db, tmp_path):
    from shiwen.db import uid

    populate(db)
    handle = uid()
    db.execute("UPDATE exclusions SET id=? WHERE id='excluded'", (handle,))
    db.execute("INSERT INTO exclusion_receipts VALUES (?,'thread',?)", (handle, NOW))
    archive = tmp_path / "source.swb"
    backup.create_backup(db, archive, PHRASE)
    with memory_db() as dest:
        backup.restore_backup(dest, archive, PHRASE)
        assert tuple(dest.execute("SELECT * FROM exclusion_receipts").fetchone()) == (
            handle,
            "thread",
            NOW,
        )
        assert not val(dest, "SELECT enabled FROM scopes")
        dest.execute("DELETE FROM exclusions WHERE id=?", (handle,))
        assert not val(dest, "SELECT 1 FROM exclusion_receipts")
    frames = contents(archive)
    shape = frames[0][1][2]
    idx = shape.index(["exclusion_receipts", ["exclusion_id", "kind", "created_at"]])
    assert frames[-2] == (b"R", [idx, [[handle, "thread", NOW]]])
    broken = tmp_path / "bad.swb"
    for record in [
        [uid(), "thread", NOW],
        [handle, "part", NOW],
        [handle, "claim", NOW],
        [handle, "knowledge", NOW],
        [handle, "thread", str(NOW)],
        [handle, "thread", -1],
        [handle, "thread", True],
        [handle, "thread", 10**13],
        [handle, "other", NOW],
        ["muted", "thread", NOW],
    ]:
        frames[-2] = (b"R", [idx, [record]])
        with broken.open("wb") as out:
            writer = Writer(out, PHRASE)
            for kind, value in frames:
                writer.write(kind, encode(value))
        with memory_db() as dest:
            with pytest.raises(BackupError, match="backup_data|backup_relations|backup_format"):
                backup.restore_backup(dest, broken, PHRASE)
            assert val(dest, "SELECT count(*) FROM exclusions") == 0
            assert not dest.in_transaction


def test_backup_hidden_rules_require_a_reversible_owner(db, tmp_path):
    from shiwen.backup.tables import validate_relations
    from shiwen.db import digest, uid

    populate(db)
    db.execute("""INSERT INTO scopes VALUES(
        'other','chat','Different','Different','Art','Shapes',0,'body',1,0,1,1,1)""")
    receipt = uid()
    db.execute("INSERT INTO exclusions VALUES(?,'scope','',?)", (receipt, digest("topic")))
    db.execute("INSERT INTO exclusion_receipts VALUES(?,'knowledge',?)", (receipt, NOW))
    valid = [
        ("old-thread", f"{prefix}:{digest(prefix)}")
        for prefix in ("mirror", "mirror-turn", "mirror-item")
    ] + [
        ("", f"mirror-entry:{digest('entry')}:{receipt}"),
        ("", f"mirror-origin:{digest('origin')}:{receipt}"),
        ("", f"mirror-version:{uid()}:{receipt}"),
        ("", f"mirror-review:{uid()}:{uid()}:{receipt}"),
    ]
    db.executemany(
        "INSERT INTO exclusions VALUES(?,'scope',?,?)",
        [(uid(), thread, rule) for thread, rule in valid],
    )
    path = tmp_path / "source.swb"
    backup.create_backup(db, path, PHRASE)
    with memory_db() as restored:
        backup.restore_backup(restored, path, PHRASE)
        assert val(restored, "SELECT count(*) FROM exclusions") == 3 + len(valid)
    bad = [
        ("other", "", valid[-1][1]),
        ("scope", "elsewhere", valid[0][1]),
        ("scope", "old-thread", valid[-1][1]),
        ("scope", "", "mirror-entry:bad:" + receipt),
        ("scope", "", f"mirror-origin:{digest('origin')}:{uid()}"),
        ("scope", "", f"mirror-review:{uid()}:{receipt}"),
        ("scope", "", f"mirror-unknown:{uid()}:{receipt}"),
        ("scope", "", f"mirror-version:{uid()}:{uid()}"),
        ("scope", "", valid[0][1]),
        ("scope", "", valid[1][1]),
    ]
    for scope, thread, key in bad:
        db.execute("INSERT INTO exclusions VALUES('invalid',?,?,?)", (scope, thread, key))
        with pytest.raises(BackupError, match="backup_relations"):
            validate_relations(db)
        db.execute("DELETE FROM exclusions WHERE id='invalid'")

    frames = contents(path)
    tables = frames[0][1][2]
    for kind, block in frames:
        if kind == b"R" and tables[block[0]][0] == "exclusions":
            row = next(row for row in block[1] if row[-1] == valid[-1][1])
            row[1] = "other"
    bad_archive = tmp_path / "detached.swb"
    with bad_archive.open("wb") as out:
        writer = Writer(out, PHRASE)
        for kind, value in frames:
            writer.write(kind, encode(value))
    with memory_db() as dest:
        with pytest.raises(BackupError, match="backup_relations"):
            backup.restore_backup(dest, bad_archive, PHRASE)
        assert not val(dest, "SELECT 1 FROM exclusions") and not dest.in_transaction
