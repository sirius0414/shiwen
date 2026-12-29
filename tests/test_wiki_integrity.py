"""A study link needs the exact quoted source at read time and on rebuild."""

import pytest
import test_wiki
from test_wiki import _add, _read

from shiwen import wiki
from shiwen.backup.tables import BackupError, _check_quotes
from shiwen.db import val

db = test_wiki.db


def _linked(db, warm):
    _add(db, "practice", "How do I arrange type?", "First understand line spacing.")
    vid = _add(
        db, "meaning", "What is Line Spacing?", "The distance between the baselines of two lines."
    )
    if warm:
        wiki.refresh(db)
    page = _read(db)
    assert not page["gaps"] and len(page["relations"]) == 1
    _check_quotes(db)
    return vid


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize(
    "fault",
    [
        "UPDATE evidence SET start=start+1 WHERE version_id=? AND usage='support'",
        "UPDATE evidence SET end=end-0.5 WHERE version_id=? AND usage='question'",
        "UPDATE evidence SET usage='context' WHERE version_id=? AND usage='support'",
        "DELETE FROM evidence WHERE version_id=? AND usage='support'",
        "UPDATE versions SET answer='Different words.' WHERE id=?",
        "UPDATE versions SET anchor_id='practice-user-v1' WHERE id=?",
        "UPDATE revisions SET text=replace(text,'two','ten') WHERE id='meaning-assistant-v1'",
        "UPDATE messages SET role='tool' WHERE id='meaning-assistant'",
        "UPDATE revisions SET complete=0 WHERE id='meaning-assistant-v1'",
    ],
)
def test_displaced_definition_cannot_suppress_a_prompt(db, warm, fault):
    vid = _linked(db, warm)
    assert db.execute(fault, (vid,) if "?" in fault else ()).rowcount == 1
    if "complete=0" not in fault:
        with pytest.raises(BackupError):
            _check_quotes(db)
    db.execute("PRAGMA query_only=ON")
    for state in ("read", "refresh", "rebuild"):
        if state != "read":
            db.execute("PRAGMA query_only=OFF")
            wiki.refresh(db, force=state == "rebuild")
        page = _read(db)
        assert not page["relations"]
        [prompt] = page["gaps"]
        assert prompt["target"] == "line spacing"
        assert wiki.gaps(db, 800, "en") == [prompt]
        assert {kid for topic in page["topics"] for kid in topic["knowledge_ids"]} == {"practice"}
    assert val(db, "SELECT count(*) FROM versions") == 2


def test_lost_permission_cannot_be_replaced_by_an_identical_definition_elsewhere(db):
    _linked(db, True)
    _add(
        db,
        "another",
        "What is Line Spacing?",
        "The distance between the baselines of two lines.",
        sid="west",
    )
    db.execute("UPDATE revisions SET text='Unrelated.' WHERE id='meaning-assistant-v1'")
    wiki.refresh(db)
    [gap] = wiki.gaps(db, 800, "en")
    assert gap["target"] == "line spacing"
    db.execute("UPDATE scopes SET enabled=0 WHERE id='east'")
    assert wiki.gaps(db, 800, "en") == []
    assert not _read(db, None)["relations"]
