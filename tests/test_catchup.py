"""Exercise distinct history, delivery and source clocks using isolated libraries."""

from contextlib import closing
from itertools import combinations, permutations

import pytest
from pydantic import ValidationError
from test_backup import PHRASE, memory_db
from test_governance import NOW, QUESTION, Workspace

from shiwen import backup, devices
from shiwen.client.collector import _remaining_windows
from shiwen.contracts import Batch, DeviceCreate, Incoming, Window
from shiwen.db import SCHEMA_VERSION, Problem, uid, val
from shiwen.ingest import ingest


@pytest.fixture
def library(tmp_path):
    ws = Workspace(tmp_path / "library.db")
    with ws.database.session(write=True) as db:
        peer = devices.enroll(
            db, DeviceCreate(label="Peer", scope_ids=[ws.sid], permissions=["sync"]), NOW
        )
        key = devices.pair(db, peer["code"], NOW)["token"]
        ws.peer = devices.authorize(db, "Bearer " + key, NOW, permission="sync")
    try:
        yield ws
    finally:
        ws.client.close()


def _batch(ws, *, stop=NOW, observed=None, updated=None, title="Current", revision=1):
    return Batch(
        batch_id=uid(),
        scope_id=ws.sid,
        revision=1,
        start=NOW - 1000,
        stop=stop,
        observed_at=observed,
        status="success",
        messages=[
            Incoming(
                thread_id="calendar",
                message_id="question",
                personal=True,
                role="user",
                text=QUESTION,
                title=title,
                archived=title == "Current",
                sent_at=NOW - 200,
                thread_updated_at=updated,
                revision=revision,
            )
        ],
    )


def _send(ws, batch, at=NOW, *, peer=False):
    ws.clock = at
    device = ws.peer if peer else ws.devices[ws.sid]
    with ws.database.session(write=True) as db:
        receipt = ingest(db, device, batch, at)
    ws.service.pipeline.drain()
    return receipt


def _metadata(db):
    return tuple(
        db.execute("SELECT title,archived,metadata_at,thread_updated_at FROM messages").fetchone()
    )


def test_subtract_only_the_acknowledged_seconds():
    # Check both ends, interior holes, adjacency and disjoint windows.
    for start, stop, left, right in (
        (a, b, c, d) for a, b in combinations(range(9), 2) for c, d in combinations(range(9), 2)
    ):
        windows = _remaining_windows([Window(start=start, stop=stop)], Window(start=left, stop=right))
        actual = [t for w in windows for t in range(w.start, w.stop)]
        assert sorted(actual) == sorted(set(range(start, stop)) - set(range(left, right)))


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_late_delivery_never_rolls_back_unchanged_text_or_search_aliases(library, order):
    ws = library
    packets = [
        _batch(ws, stop=NOW - 50, title="Original"),
        _batch(ws, stop=NOW - 10, title="Interim"),
        _batch(ws),
    ]
    for offset, i in enumerate(order):
        receipt = _send(ws, packets[i], NOW + offset, peer=i == 2)
        assert receipt["accepted"] == int(offset == 0)
    assert _send(ws, packets[order[0]], NOW + 40, peer=order[0] == 2)["accepted"] == 1
    with ws.database.session() as db:
        assert _metadata(db) == ("Current", 1, NOW, None)
        assert val(db, "SELECT count(*) FROM revisions") == 1
        assert val(db, "SELECT count(*) FROM observations") == 2
        assert val(db, "SELECT count(*) FROM receipts") == 3
        assert val(db, "SELECT count(*) FROM jobs") == 1
        assert "Current" in val(db, "SELECT aliases FROM search_documents WHERE doc_type='message'")


def test_new_text_revision_and_historical_recheck_have_distinct_clocks(library):
    ws = library
    _send(ws, _batch(ws))
    _send(ws, _batch(ws, stop=NOW - 5, title="Old", revision=2), NOW + 1, peer=True)
    with ws.database.session() as db:
        assert _metadata(db) == ("Current", 1, NOW, None)
        assert val(db, "SELECT revision FROM revisions WHERE id=(SELECT head FROM messages)") == 2
    _send(ws, _batch(ws, stop=NOW - 15, observed=NOW + 4, title="New", revision=2), NOW + 9)
    with ws.database.session() as db:
        assert _metadata(db) == ("New", 0, NOW + 4, None)


@pytest.mark.parametrize("update", [None, NOW - 20, NOW + 999])
def test_source_clock_survives_unversioned_or_older_copies_and_backup(library, tmp_path, update):
    ws = library
    _send(ws, _batch(ws, updated=NOW - 1))
    _send(ws, _batch(ws, stop=NOW + 10, updated=update, title="Stale"), NOW + 20, peer=True)
    path = tmp_path / "sample.swb"
    with closing(ws.database.connect()) as db, memory_db() as restored:
        assert _metadata(db) == ("Current", 1, NOW, NOW - 1)
        backup.create_backup(db, path, PHRASE, now=NOW + 25)
        backup.restore_backup(restored, path, PHRASE, now=NOW + 26)
        assert _metadata(restored) == _metadata(db)
    _send(ws, _batch(ws, stop=NOW + 30, updated=NOW - 1, title="Unarchived"), NOW + 30)
    with ws.database.session() as db:
        assert _metadata(db) == ("Unarchived", 0, NOW + 30, NOW - 1)


def test_observation_time_never_bypasses_collection_bounds(library):
    ws = library
    with pytest.raises(ValidationError):
        _batch(ws, observed=NOW - 1)
    for value in (True, "10", -1, 32503680000):
        with pytest.raises(ValidationError):
            _batch(ws, updated=value)
    with pytest.raises(Problem, match="invalid_window"):
        _send(ws, _batch(ws, observed=NOW + 2))
    with ws.database.session() as db:
        assert not val(db, "SELECT 1 FROM receipts")
        assert not val(db, "SELECT 1 FROM messages")


def test_upgrade_preserves_legacy_observations_and_receipt_fingerprint(library):
    ws = library
    current = _batch(ws)
    legacy = current.model_dump()
    assert "observed_at" not in legacy
    assert "thread_updated_at" not in legacy["messages"][0]
    first = _send(ws, current)
    with ws.database.session(write=True) as db:
        db.execute("ALTER TABLE messages DROP COLUMN split_version")
        db.execute("ALTER TABLE messages DROP COLUMN metadata_at")
        db.execute("ALTER TABLE messages DROP COLUMN thread_updated_at")
        db.execute("ALTER TABLE messages DROP COLUMN metadata_revision")
        db.execute("PRAGMA user_version=13")
    ws.database.initialize()
    assert _send(ws, Batch.model_validate(legacy), NOW + 1) == first
    _send(ws, _batch(ws, stop=NOW - 2, title="Stale"), NOW + 2, peer=True)
    with ws.database.session() as db:
        assert val(db, "PRAGMA user_version") == SCHEMA_VERSION
        assert _metadata(db) == ("Current", 1, NOW, None)
        assert val(db, "SELECT split_version FROM messages") == 1
    _send(ws, _batch(ws, stop=NOW + 1, title="Updated"), NOW + 5)
    with ws.database.session() as db:
        assert _metadata(db) == ("Updated", 0, NOW + 1, None)


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize(
    "current,other", [(None, None), (NOW - 1, None), (NOW - 1, NOW - 30), (NOW - 1, NOW - 1)]
)
def test_newer_conversation_observation_and_higher_text_revision_converge(
    library, order, current, other
):
    ws = library
    packets = [
        _batch(ws, updated=current),
        _batch(ws, title="Old", updated=other, stop=NOW - 10, revision=2),
    ]
    for i in order:
        _send(ws, packets[i], NOW + 5, peer=i == 1)
    with ws.database.session() as db:
        assert _metadata(db) == ("Current", 1, NOW, current)
        assert val(db, "SELECT metadata_revision FROM messages") == 1
        assert val(db, "SELECT revision FROM revisions WHERE id=(SELECT head FROM messages)") == 2
        assert "Current" in val(db, "SELECT aliases FROM search_documents WHERE doc_type='message'")


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_conversation_change_refreshes_only_earlier_items_of_the_same_branch(library, order):
    ws = library
    old = _batch(ws, title="Before", updated=NOW - 120, stop=NOW - 100)
    current = _batch(ws, updated=NOW - 1)
    current.messages[0].message_id = "second"
    current.messages[0].sent_at = NOW - 50
    current.start = NOW - 100
    outside = _batch(ws, title="Separate", updated=NOW)
    outside.messages[0].branch = "another"
    _send(ws, outside)
    for i in order:
        _send(ws, (old, current)[i], NOW + 3, peer=bool(i))
    with ws.database.session() as db:
        rows = list(
            db.execute(
                "SELECT m.branch,m.title,m.archived,d.aliases,m.sent_at FROM messages m JOIN search_documents d ON m.id=d.doc_id ORDER BY m.branch,m.sent_at"
            )
        )
        assert len(rows) == 3
        assert [r["sent_at"] for r in rows[:2]] == [NOW - 200, NOW - 50]
        assert all(
            r["archived"]
            and r["title"] == "Current"
            and "Current" in r["aliases"]
            and "Before" not in r["aliases"]
            for r in rows[:2]
        )
        assert rows[2]["title"] == "Separate" and not rows[2]["archived"]
        assert val(db, "SELECT count(*) FROM revisions") == 3


@pytest.mark.parametrize("missing", ["sent", "source", "observation", "both"])
@pytest.mark.parametrize("unarchive", [False, True])
def test_unchanged_label_can_gain_stronger_evidence(library, missing, unarchive):
    ws = library
    old_title, new_title = ("Current", "Open") if unarchive else ("Open", "Current")
    old = _batch(ws, title=old_title, updated=NOW - 20)
    final = _batch(ws, title=new_title, updated=NOW - 10)
    final.messages[0].message_id = "another"
    final.messages[0].text = "What are the phases of the Moon?"
    final.messages[0].sent_at = NOW - 150
    if missing == "observation":
        final.messages[0].thread_updated_at = NOW - 20
        final.observed_at = NOW + 1
    first = final.model_copy(deep=True)
    first.batch_id = uid()
    first.observed_at = None
    if missing in {"source", "both"}:
        first.messages[0].thread_updated_at = NOW - 20
    if missing in {"sent", "both"}:
        first.messages[0].sent_at = None
        first.messages[0].precision = "unknown"
    _send(ws, old)
    _send(ws, first, peer=True)
    receipt = _send(ws, final, NOW + 2, peer=True)
    assert receipt["accepted"] == 0
    with ws.database.session() as db:
        rows = list(
            db.execute(
                "SELECT m.title,m.archived,d.aliases FROM messages m JOIN search_documents d ON m.id=d.doc_id"
            )
        )
        assert len(rows) == 2
        assert all(row["title"] == new_title and row["archived"] != unarchive for row in rows)
        assert all(new_title in row["aliases"] and old_title not in row["aliases"] for row in rows)
        assert val(db, "SELECT count(*) FROM revisions") == 2
        assert (
            val(
                db,
                "SELECT count(*) FROM messages WHERE metadata_at=? AND thread_updated_at=?",
                (NOW, NOW - 20),
            )
            >= 1
        )
