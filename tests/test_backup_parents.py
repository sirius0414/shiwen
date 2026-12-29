"""Portable backups preserve what each revision observed, including late parents."""

from copy import deepcopy

import pytest
from test_backup import PHRASE, contents, memory_db

from shiwen import backup
from shiwen.backup.codec import Writer, encode
from shiwen.db import val

PARENTS = [
    ("9", 1, 1),
    ("tool-1", 7, 0),
    ("tool-1", 7, 1),
    ("tool-1", 10, 1),
    ("chosen-1", 4, 1),
    ("older-1", 2, 1),
]


def _seed(db):
    db.executescript("""
        INSERT INTO scopes(id,kind,label,account,workspace,project,first_at,retention,lookup)
        VALUES ('live','codex','Lab','Study','Drafts','Blue',0,'body',1),
               ('file','snapshot','Archive','Study','Drafts','Gold',0,'body',0);
        INSERT INTO messages(id,scope_id,thread_id,external_id,branch,turn_id,parent_id,
                             role,title,received_at,sent_at,precision,head,status)
        VALUES ('q','live','l','question','','',NULL,'user','',1,1,'message','q2','done'),
               ('a','live','l','answer','','','question','assistant','',2,2,'message','9','stored'),
               ('t','live','l','tool','','','later','tool','',3,3,'message','tool-1','stored'),
               ('c','file','f','chosen','previous','','previous','user','',4,4,'message','chosen-1','done'),
               ('o','file','f','older','prior','',NULL,'user','',5,5,'message','older-2','done');
        INSERT INTO revisions VALUES
          ('q1','q',1,'What color is the west flag?',1,1),
          ('q2','q',2,'What color is the east flag?',1,6),
          ('9','a',1,'The west flag is blue.',1,2),
          ('tool-1','t',1,'Recorded locally.',0,3),
          ('chosen-1','c',1,'Why is that?',1,4),
          ('older-1','o',1,'What about the next one?',1,5),
          ('older-2','o',2,'Which are visible?',1,7);
    """)
    db.executemany("INSERT INTO revision_parents VALUES (?,?,?)", PARENTS)


def _rows(db):
    return [tuple(row) for row in db.execute("SELECT * FROM revision_parents ORDER BY rowid")]


def _write(file, frames):
    with file.open("wb") as stream:
        writer = Writer(stream, PHRASE)
        for kind, frame in frames:
            writer.write(kind, encode(frame))


def test_parent_links_keep_observed_revisions_not_the_current_head(tmp_path):
    file = tmp_path / "lab.swb"
    with memory_db() as db:
        _seed(db)
        info = backup.create_backup(db, file, PHRASE)
    assert contents(file)[0][1][2][-1] == [
        "revision_parents",
        ["revision_id", "parent_revision", "parent_complete"],
    ]
    for round_trip in range(2):
        with memory_db() as restored:
            assert info == backup.verify_backup(None, file, PHRASE)
            assert info["counts"]["revision_parents"] == len(PARENTS)
            assert info == backup.restore_backup(restored, file, PHRASE)
            assert _rows(restored) == PARENTS
            assert val(restored, "SELECT head FROM messages WHERE id='q'") == "q2"
            assert val(restored, "SELECT parent_id FROM messages WHERE id='o'") is None
            assert not val(restored, "SELECT 1 FROM messages WHERE external_id='later'")
            assert not val(restored, "SELECT 1 FROM scopes WHERE enabled OR lookup OR NOT paused")
            assert not restored.execute("PRAGMA foreign_key_check").fetchall()
            if not round_trip:
                file = tmp_path / "copy.swb"
                info = backup.create_backup(restored, file, PHRASE)


def test_observed_locators_accept_the_wire_alphabet_without_rewriting_unproven_links(tmp_path):
    file = tmp_path / "opaque.swb"
    locator = "Az0_.:@+-".ljust(192, "b")
    with memory_db() as source:
        _seed(source)
        source.execute("UPDATE messages SET parent_id=? WHERE id='t'", (locator,))
        source.execute("UPDATE messages SET branch='-' WHERE id='o'")
        # A row with no parent observation cannot acquire a new link by normalization.
        source.execute("DELETE FROM revision_parents WHERE revision_id='9'")
        source.execute("UPDATE messages SET parent_id='[redacted]',branch='原标记' WHERE id='a'")
        backup.create_backup(source, file, PHRASE)
    with memory_db() as restored:
        backup.restore_backup(restored, file, PHRASE)
        assert val(restored, "SELECT parent_id FROM messages WHERE id='t'") == locator
        assert val(restored, "SELECT branch FROM messages WHERE id='o'") == "-"
        assert val(restored, "SELECT parent_id FROM messages WHERE id='a'") == "[redacted]"
        assert val(restored, "SELECT branch FROM messages WHERE id='a'") == "原标记"
        assert _rows(restored) == PARENTS[1:]


def test_late_parent_matches_only_the_observed_version_and_completeness(tmp_path):
    file = tmp_path / "pending.swb"
    with memory_db() as source:
        _seed(source)
        backup.create_backup(source, file, PHRASE)
    with memory_db() as dest:
        backup.restore_backup(dest, file, PHRASE)
        dest.execute("UPDATE scopes SET enabled=1, paused=0 WHERE id='live'")
        query = "SELECT parent_id FROM current_parent_edges WHERE child_id=?"
        # The west flag answer must not migrate to an edited question about the east.
        assert not val(dest, query, ("a",))
        dest.execute("UPDATE messages SET head='q1' WHERE id='q'")
        assert val(dest, query, ("a",)) == "q"
        dest.execute("UPDATE messages SET head='q2' WHERE id='q'")
        assert not val(dest, query, ("a",))

        assert not val(dest, query, ("t",))
        dest.executescript("""
            INSERT INTO messages(id,scope_id,thread_id,external_id,branch,turn_id,role,title,received_at,
                                 sent_at,precision,head,status)
            VALUES('p','live','l','later','','','user','',8,8,'message','short','done');
            INSERT INTO revisions VALUES
              ('short','p',10,'Which area',0,8),
              ('full','p',10,'Which areas are open?',1,9),
              ('changed','p',11,'How many areas are open?',1,10);
        """)
        assert not val(dest, query, ("t",))
        dest.execute("UPDATE messages SET head='full' WHERE id='p'")
        assert val(dest, query, ("t",)) == "p"
        dest.execute("UPDATE messages SET head='changed' WHERE id='p'")
        assert not val(dest, query, ("t",))


def test_previous_layout_cannot_infer_a_parent_revision(tmp_path):
    file = tmp_path / "previous.swb"
    with memory_db() as db:
        _seed(db)
        db.execute("UPDATE messages SET split_version=2")
        backup.create_backup(db, file, PHRASE)
    frames = contents(file)
    assert frames[0][1].pop() == 3
    shape = frames[0][1][2]
    assert shape.pop()[0] == "revision_parents"
    assert frames[-1][1].pop() == len(PARENTS)
    _write(
        file,
        [(kind, data) for kind, data in frames if kind != b"R" or data[0] < len(shape)],
    )
    with memory_db() as dest:
        info = backup.verify_backup(None, file, PHRASE)
        assert "revision_parents" not in info["counts"]
        assert backup.restore_backup(dest, file, PHRASE) == info
        assert not _rows(dest)
        assert val(dest, "SELECT split_version FROM messages WHERE id='q'") == 2
        assert not val(dest, "SELECT 1 FROM scopes WHERE enabled")


def test_invalid_observations_cannot_be_published(tmp_path):
    file = tmp_path / "invalid.swb"
    changes = (
        "UPDATE messages SET parent_id=NULL WHERE id='a'",
        "UPDATE messages SET parent_id=external_id WHERE id='a'",
        "UPDATE messages SET parent_id='' WHERE id='t'",
        "UPDATE messages SET parent_id=char(9) WHERE id='t'",
        "UPDATE messages SET parent_id=char(12288) WHERE id='a'",
        "UPDATE messages SET parent_id='a'||char(0)||'b' WHERE id='t'",
        "UPDATE messages SET branch=char(8203),parent_id=char(8203) WHERE id='c'",
        "UPDATE messages SET branch=printf('%0193d',1) WHERE id='o'",
        "UPDATE messages SET role='user',branch=parent_id WHERE id='a'",
        "UPDATE messages SET parent_id=NULL WHERE id='c'",
        "UPDATE messages SET parent_id='other' WHERE id='o'",
        "UPDATE messages SET branch='',parent_id='' WHERE id='c'",
        "UPDATE messages SET branch=external_id,parent_id=external_id WHERE id='c'",
        "UPDATE revision_parents SET parent_revision=2.5 WHERE revision_id='9'",
    )
    for statement in changes:
        with memory_db() as db:
            _seed(db)
            db.execute(statement)
            with pytest.raises(backup.BackupError, match="backup_relations"):
                backup.create_backup(db, file, PHRASE)
            assert not list(tmp_path.iterdir())


def test_prepublication_read_rejects_a_blank_child_key(tmp_path):
    # A damaged database can satisfy the foreign key with a non-ASCII blank.
    # The archive must pass the same validation during publication and restore.
    with memory_db() as db:
        _seed(db)
        blank = "\u3000"
        db.execute("DELETE FROM revision_parents WHERE revision_id='older-1'")
        db.execute("UPDATE revisions SET id=? WHERE id='older-1'", (blank,))
        db.execute("INSERT INTO revision_parents VALUES(?,2,1)", (blank,))
        with pytest.raises(backup.BackupError, match="backup_data"):
            backup.create_backup(db, tmp_path / "damaged.swb", PHRASE)
        assert not list(tmp_path.iterdir())


def test_restore_rejects_forged_links_and_coercible_values_before_commit(tmp_path):
    file = tmp_path / "records.swb"
    with memory_db() as source:
        _seed(source)
        backup.create_backup(source, file, PHRASE)
    original = contents(file)
    bad = [
        (9, 1, 1),
        ("9", "1", 1),
        ("9", 1.0, 1),
        ("9", 0, 1),
        ("9", 2**63, 1),
        ("9", 1, "1"),
        ("9", 1, 1.0),
        ("9", 1, True),
        ("9", 1, 2),
        ("missing", 1, 1),
        ("q2", 1, 1),
        ("older-2", 1, 1),
        PARENTS[1],
    ]
    with memory_db() as dest:
        for values in bad:
            frames = deepcopy(original)
            index = len(frames[0][1][2]) - 1
            block = next(data[1] for kind, data in frames if kind == b"R" and data[0] == index)
            block[0] = list(values)
            _write(file, frames)
            with pytest.raises(backup.BackupError, match="backup_data|backup_relations"):
                backup.restore_backup(dest, file, PHRASE)
            assert not dest.in_transaction
            for name in (
                "local_config",
                "scopes",
                "messages",
                "revisions",
                "revision_parents",
            ):
                assert not val(dest, f"SELECT 1 FROM {name}")
        # A numeric identifier must never silently bind to a text key via column affinity.
        for column, value, error in (
            ("parent_id", 17, "backup_data"),
            ("branch", 17, "backup_data"),
            ("parent_id", "\u3000", "backup_relations"),
            ("parent_id", "a\x00b", "backup_relations"),
            ("parent_id", "\u200b", "backup_relations"),
            ("parent_id", "a" * 193, "backup_relations"),
        ):
            frames = deepcopy(original)
            shape = frames[0][1][2]
            index = next(i for i, (name, _) in enumerate(shape) if name == "messages")
            block = next(data[1] for kind, data in frames if kind == b"R" and data[0] == index)
            block[1][shape[index][1].index(column)] = value
            _write(file, frames)
            with pytest.raises(backup.BackupError, match=error):
                backup.restore_backup(dest, file, PHRASE)
            assert not dest.in_transaction
            assert not val(dest, "SELECT 1 FROM messages")
        _write(file, original)
        backup.restore_backup(dest, file, PHRASE)
        assert _rows(dest) == PARENTS
