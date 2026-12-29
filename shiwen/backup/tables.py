"""Allowlisted portable rows and consistency checks for one archive format."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from itertools import groupby, zip_longest
from operator import itemgetter

from ..contracts import Settings
from ..db import APPLICATION_ID, SCHEMA_VERSION
from ..knowledge import Candidate
from ..learning import guidance, refresh
from .codec import BackupError

_PREFERENCES = {
    "mode",
    "interval_minutes",
    "daily_time",
    "remind_time",
    "limit",
    "minutes",
    "focus",
    "focus_scene",
    "focus_start",
    "focus_stop",
    "confirmed_only",
    "locale",
}


def _check_mirror_keys(message_id: str, mirror_key: str) -> None:
    # Only internal identifiers and full strong mirror digests are portable.
    if (
        not isinstance(message_id, str)
        or not re.fullmatch(r"[0-9a-f]{32}", message_id)
        or not isinstance(mirror_key, str)
        or not re.fullmatch(r"[0-9a-f]{64}", mirror_key)
    ):
        raise BackupError("backup_format")


def _prior_mirrors(db: sqlite3.Connection) -> Iterable:
    # The current mirror is already on the message. An old identity can only
    # prevent implicit dispatch. It grants no access and never merges records.
    # Drive both ordered scans from the sparse history, even on a new library.
    for row in db.execute(
        """SELECT h.message_id,h.mirror_key FROM (
               SELECT mirror_key,message_id FROM restored_mirrors
               UNION ALL SELECT mirror_key,message_id FROM prior_mirrors
           ) h
           CROSS JOIN permitted_messages m ON m.id=h.message_id CROSS JOIN scopes s ON s.id=m.scope_id
           WHERE h.mirror_key IS NOT m.mirror_key AND m.role IN ('user','assistant')
             AND m.sent_at>=s.first_at AND m.precision='message' AND m.day IS NOT NULL
             AND NOT EXISTS (SELECT 1 FROM exclusions x
                 WHERE x.knowledge_key<>'' AND x.knowledge_key='mirror:'||h.mirror_key)
           ORDER BY h.mirror_key,h.message_id"""
    ):
        _check_mirror_keys(*row)
        yield row


def _check_guidance(code: str | None, kind: str, viewed: bool) -> None:
    if not guidance.valid(code, kind) or (viewed and not guidance.hint(code, kind)):
        raise BackupError("backup_data")


def _preferences(value: str) -> str:
    try:
        raw = json.loads(value)
        if not isinstance(raw, dict):
            raise TypeError
        safe = {key: raw[key] for key in _PREFERENCES if key in raw}
        validated = Settings(**safe, paused=True, background=False, reminders=False)
        return validated.model_dump_json(include=_PREFERENCES | {"paused", "background", "reminders"})
    except (ValueError, TypeError, RecursionError):
        raise BackupError("backup_data") from None


@dataclass(frozen=True)
class Table:
    name: str
    fields: str
    fixed: tuple[tuple[str, int], ...] = ()
    order: str = "rowid"

    @cached_property
    def columns(self) -> tuple[str, ...]:
        return tuple(self.fields.split())

    def rows(self, db: sqlite3.Connection) -> Iterable:
        if self.name == "restored_mirrors":
            return _prior_mirrors(db)
        if self.name == "local_config":
            setting = db.execute("SELECT value FROM local_config WHERE key='prefs'").fetchone()
            return [("prefs", _preferences(setting[0] if setting else "{}"))]
        if self.name == "observations":
            # Preserve distinct origins within this file without transferring host identifiers.
            return db.execute(
                """SELECT revision_id,
                          printf('origin-%016d', dense_rank() OVER (ORDER BY device_id)),
                          seen_at
                   FROM observations ORDER BY rowid"""
            )
        if self.name == "review_notices":
            # Delivery history can survive migration. The previous device route cannot.
            return db.execute(
                """SELECT day,claimed_at,substr(channel,1,instr(channel||':',':')-1),delivered_at
                   FROM review_notices ORDER BY rowid"""
            )
        # Visible mirror selection depends on the relative insertion order of messages.
        return db.execute(f"SELECT {','.join(self.columns)} FROM {self.name} ORDER BY {self.order}")

    def check_links(self, rows: list[list], *, split_limit: int) -> None:
        """Validate link fields both on publication and before SQLite can coerce them."""
        if self.name == "revision_parents":
            for revision, parent, complete in rows:
                if (
                    not isinstance(revision, str)
                    or not revision.strip()
                    or type(parent) is not int
                    or not 0 < parent < 2**63
                    or type(complete) is not int
                    or complete not in (0, 1)
                ):
                    raise BackupError("backup_data")
        if self.name == "messages":
            parent = self.columns.index("parent_id")
            branch = self.columns.index("branch")
            split = self.columns.index("split_version") if "split_version" in self.columns else None
            for row in rows:
                if not isinstance(row[branch], str) or (
                    row[parent] is not None and not isinstance(row[parent], str)
                ):
                    raise BackupError("backup_data")
                if split is not None and (
                    type(row[split]) is not int or not 1 <= row[split] <= split_limit
                ):
                    raise BackupError("backup_data")

    def insert(self, db: sqlite3.Connection, rows: list[list]) -> None:
        fields = self.columns + tuple(key for key, _ in self.fixed)
        extra = tuple(value for _, value in self.fixed)
        if self.name == "review_attempts" and "guidance" in self.columns:
            # Check before SQLite integer affinity can coerce a malformed timestamp.
            kind, code, seen = (self.columns.index(k) for k in ("kind", "guidance", "hint2_at"))
            for row in rows:
                if row[seen] is not None and type(row[seen]) is not int:
                    raise BackupError("backup_data")
                _check_guidance(row[code], row[kind], row[seen] is not None)
        if self.name == "exclusion_receipts":
            for identifier, _kind, at in rows:
                if (
                    not isinstance(identifier, str)
                    or not re.fullmatch(r"[0-9a-f]{32}", identifier)
                    or type(at) is not int
                ):
                    raise BackupError("backup_data")
        if self.name == "restored_mirrors":
            for mid, key in rows:
                _check_mirror_keys(mid, key)
                if not db.execute(
                    """SELECT 1 FROM messages m JOIN scopes s ON s.id=m.scope_id
                       WHERE m.id=? AND m.role IN ('user','assistant') AND m.mirror_key IS NOT ?
                         AND m.sent_at>=s.first_at AND m.precision='message' AND m.day IS NOT NULL
                         AND NOT EXISTS (SELECT 1 FROM exclusions x
                             WHERE x.knowledge_key<>'' AND x.knowledge_key='mirror:'||?)""",
                    (mid, key, key),
                ).fetchone():
                    raise BackupError("backup_relations")
            db.executemany(
                "INSERT OR IGNORE INTO restored_messages(message_id) VALUES(?)",
                ((mid,) for mid, _ in rows),
            )
        if self.name == "local_config":
            if len(rows) != 1 or rows[0][0] != "prefs" or not isinstance(rows[0][1], str):
                raise BackupError("backup_format")
            rows[0][1] = _preferences(rows[0][1])
        if self.name == "observations":
            fields += ("device_label",)
            for row in rows:
                if not isinstance(row[1], str) or not re.fullmatch(r"origin-[0-9]{16}", row[1]):
                    raise BackupError("backup_format")
                row.append(f"#{int(row[1][7:])}")
        if self.name == "review_notices":
            for row in rows:
                if not isinstance(row[2], str) or row[2].partition(":")[0] not in {"web", "codex"}:
                    raise BackupError("backup_format")
                row[2] = row[2].partition(":")[0]
        placeholders = ",".join("?" for _ in fields)
        db.executemany(
            f"INSERT INTO {self.name} ({','.join(fields)}) VALUES ({placeholders})",
            ((*row, *extra) for row in rows),
        )


# Column order belongs to the file format. A new database column is never exported by default.
LEGACY_TABLES = (
    Table("local_config", "key value"),
    Table(
        "scopes",
        "id kind label account workspace project first_at retention revision",
        fixed=(("enabled", 0), ("paused", 1), ("lookup", 0), ("allow_model", 0)),
    ),
    Table("exclusions", "id scope_id thread_id knowledge_key"),
    Table(
        "messages",
        "id scope_id thread_id external_id branch turn_id parent_id role title archived received_at "
        "sent_at precision day mirror_key head kind domain scene status manual dirty generation",
    ),
    Table("revisions", "id message_id revision text complete received_at"),
    Table("observations", "revision_id device_id seen_at"),
    Table("knowledge", "id scope_id knowledge_key subject active_id preference note created_at pinned"),
    Table(
        "versions",
        "id knowledge_id anchor_id question answer scope domain scene hint conditions exceptions "
        "reason status reviewable candidate created_at manual supersedes",
    ),
    Table("evidence", "version_id revision_id start end usage"),
    Table("parts", "id message_id question knowledge_id version_id"),
    Table("relations", "id from_id to_id kind reason confirmed hidden"),
    Table("matches", "id current_id previous_id relation reason decision decided_at"),
    Table("gap_decisions", "id knowledge_id decision decided_at"),
    Table(
        "review_attempts",
        "seq id scope_id knowledge_id version_id fingerprint day automatic offered_at kind reason "
        "prompt hint last_at verified model predicted interval_seconds hint_at revealed_at "
        "deferred_at invalidated_at grade answered_at via version",
    ),
    Table("review_changes", "review_id version at via grade", order="review_id, version"),
    Table("review_notices", "day claimed_at channel delivered_at"),
    Table("review_notice_items", "day review_id", order="day, review_id"),
)

# The original layout lacks relation boundaries and manual topic edits. Inserts from
# that layout leave the new boundary at its SQL default and the edit history empty.
TOPIC_TABLES = tuple(
    Table("relations", "id from_id to_id kind reason confirmed hidden boundary")
    if old.name == "relations"
    else old
    for old in LEGACY_TABLES
) + (
    Table(
        "topic_changes",
        "id scope_id ordinal kind source_id target_id title created_at undone_at",
        order="scope_id, ordinal",
    ),
    Table("topic_items", "change_id knowledge_id", order="change_id, knowledge_id"),
)

# Earlier snapshots omitted why an automatic review format was selected. Never
# infer this value from today's scheduling policy when restoring old history.
FORMAT_TABLES = tuple(
    Table(old.name, old.fields + " format_reason") if old.name == "review_attempts" else old
    for old in TOPIC_TABLES
)


SPLIT_TABLES = FORMAT_TABLES + (
    Table(
        "separations",
        "id match_id original_id knowledge_id message_id part_id prior_version_id "
        "created_version_id relation_id decision created_at",
    ),
)


RELATION_TABLES = SPLIT_TABLES + (
    Table("relation_reviews", "relation_id from_version_id to_version_id origin reviewed_at"),
)


MIRROR_TABLES = RELATION_TABLES + (Table("restored_mirrors", "message_id mirror_key"),)


# Earlier attempts keep their original one-stage hint. Never construct a
# historical interaction from the version currently installed.
GUIDANCE_TABLES = tuple(
    Table(old.name, old.fields + " guidance hint2_at") if old.name == "review_attempts" else old
    for old in MIRROR_TABLES
)


EXCLUSION_TABLES = GUIDANCE_TABLES + (Table("exclusion_receipts", "exclusion_id kind created_at"),)


# A restored library must not accept older titles merely because its devices re-pair.
METADATA_TABLES = tuple(
    Table(old.name, old.fields + " metadata_at thread_updated_at metadata_revision")
    if old.name == "messages"
    else old
    for old in EXCLUSION_TABLES
)


# Older layouts omit the boundary version and receive the original grammar by default.
BOUNDARY_TABLES = tuple(
    Table(old.name, old.fields + " split_version") if old.name == "messages" else old
    for old in METADATA_TABLES
)


# Keep every observed parent revision. A missing parent may arrive after migration.
TABLES = BOUNDARY_TABLES + (Table("revision_parents", "revision_id parent_revision parent_complete"),)


def validate_schema(db: sqlite3.Connection) -> None:
    if not db.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise BackupError("backup_data")
    if (
        db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION
        or db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
    ):
        raise BackupError("backup_format")
    for table in TABLES:
        available = {r[1] for r in db.execute(f"PRAGMA table_info({table.name})")}
        if not set(table.columns).issubset(available):
            raise BackupError("backup_format")
    if db.execute("SELECT 1 FROM local_config WHERE key='demo' AND value='true'").fetchone():
        raise BackupError("backup_demo")


def assert_empty(db: sqlite3.Connection) -> None:
    # FTS5 creates metadata even for a brand-new database. The virtual table itself
    # must be empty, as must all real application tables including credentials.
    metadata = {"search_format", "search_terms_config", "search_terms_data", "search_terms_idx"}
    for (name,) in db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
    ):
        if name in metadata:
            continue
        if not re.fullmatch("[a-zA-Z0-9_]+", name):
            raise BackupError("backup_not_empty")
        if db.execute(f'SELECT 1 FROM "{name}" LIMIT 1').fetchone() is not None:
            raise BackupError("backup_not_empty")


def _check_quotes(db: sqlite3.Connection) -> None:
    # Compare both representations while streaming in primary-key order. A quote
    # cannot survive migration if it no longer has an exact source span.
    columns = ("question", "answer", "scope", "conditions", "exceptions")
    versions = db.execute(
        "SELECT id,anchor_id,candidate,question,answer,scope,conditions,exceptions FROM versions ORDER BY id"
    )
    spans = db.execute(
        """SELECT e.version_id,e.revision_id,e.start,e.end,e.usage,m.role,
                  substr(r.text,e.start+1,e.end-e.start)
           FROM evidence e JOIN revisions r ON r.id=e.revision_id
           JOIN messages m ON m.id=r.message_id ORDER BY e.version_id"""
    )
    for version, group in zip_longest(versions, groupby(spans, itemgetter(0))):
        if not version or not group or version[0] != group[0]:
            raise BackupError("backup_relations")
        candidate = Candidate.model_validate_json(version[2])
        expected = candidate.citations()
        actual = {row[1:] for row in group[1]}
        if (
            expected != actual
            or not any(e.ref == version[1] for e in candidate.evidence)
            or not candidate.matches_claim(dict(zip(columns, version[3:], strict=True)))
        ):
            raise BackupError("backup_relations")


_THREAD_RULE = re.compile(r"mirror(?:-turn|-item)?:[a-f0-9]{64}")
_KNOWLEDGE_RULE = re.compile(
    r"mirror-(?:(?:entry|origin):[a-f0-9]{64}|version:[a-f0-9]{32}|review:[a-f0-9]{32}:[a-f0-9]{32})"
    r":[a-f0-9]{32}"
)


def _check_mirror_rules(db: sqlite3.Connection) -> None:
    """Hidden rules must be removable through the original owner's visible exclusion."""
    for key, thread, has_thread, receipt in db.execute(
        """SELECT x.knowledge_key,x.thread_id,
                  EXISTS (SELECT 1 FROM exclusions marker
                          WHERE marker.scope_id=x.scope_id AND marker.thread_id=x.thread_id
                            AND marker.knowledge_key=''), r.kind
           FROM exclusions x
           LEFT JOIN exclusions parent ON parent.id=substr(x.knowledge_key,-32)
             AND parent.scope_id=x.scope_id AND parent.thread_id=''
           LEFT JOIN exclusion_receipts r ON r.exclusion_id=parent.id
           WHERE x.knowledge_key<>'' AND x.knowledge_key LIKE 'mirror%:%'"""
    ):
        # A thread rule may predate receipts. Knowledge rules were introduced
        # later and must name a typed receipt, even if a version was purged.
        valid = (
            has_thread and _THREAD_RULE.fullmatch(key)
            if thread
            else receipt in {"knowledge", "part", "claim"} and _KNOWLEDGE_RULE.fullmatch(key)
        )
        if not valid:
            raise BackupError("backup_relations")


def validate_relations(db: sqlite3.Connection) -> None:
    # These constraints also cover back-references and source boundaries that are
    # independent of SQL foreign keys. Offsets are Unicode code points.
    checks = (
        """SELECT 1 FROM exclusion_receipts r LEFT JOIN exclusions x ON x.id=r.exclusion_id
           WHERE x.id IS NULL OR length(x.id)<>32 OR x.id GLOB '*[^a-f0-9]*'
             OR CASE r.kind
                WHEN 'thread' THEN x.thread_id='' OR x.knowledge_key<>''
                WHEN 'claim' THEN x.thread_id<>'' OR length(x.knowledge_key)<>70
                    OR substr(x.knowledge_key,1,6)<>'claim:' OR substr(x.knowledge_key,7) GLOB '*[^a-f0-9]*'
                ELSE x.thread_id<>'' OR length(x.knowledge_key)<>64 OR x.knowledge_key GLOB '*[^a-f0-9]*'
             END""",
        """SELECT 1 FROM messages m JOIN exclusions x
           ON x.scope_id=m.scope_id AND x.thread_id=m.thread_id WHERE x.thread_id<>''""",
        """SELECT 1 FROM messages m LEFT JOIN revisions r ON r.id=m.head
           WHERE r.id IS NULL OR r.message_id<>m.id
              OR (m.metadata_revision IS NULL)<>(m.metadata_at IS NULL)
              OR (m.thread_updated_at IS NOT NULL AND m.metadata_at IS NULL)
              OR (m.metadata_revision IS NOT NULL AND NOT EXISTS (
                   SELECT 1 FROM revisions h WHERE h.message_id=m.id AND h.revision=m.metadata_revision
              ))""",
        # The child's own revision must exist. A parent can be outside the
        # sync window. An older snapshot answer link survives a newer user
        # revision that cleared its parent, but never a different branch.
        # Enforce the wire identifier only on these explicit links. Historical
        # rows without an observation retain their original locator spelling.
        # SQLite's length() and GLOB both stop at an embedded NUL.
        """SELECT 1 FROM revision_parents p
           LEFT JOIN revisions r ON r.id=p.revision_id
           LEFT JOIN messages m ON m.id=r.message_id
           LEFT JOIN scopes s ON s.id=m.scope_id
           WHERE typeof(p.revision_id)<>'text' OR trim(p.revision_id)=''
              OR typeof(p.parent_revision)<>'integer' OR p.parent_revision<=0
              OR typeof(p.parent_complete)<>'integer' OR p.parent_complete NOT IN (0,1)
              OR s.id IS NULL OR CASE
                  WHEN m.role IN ('assistant','tool') THEN
                      typeof(m.parent_id)<>'text' OR m.parent_id=m.external_id
                  WHEN m.role='user' AND s.kind='snapshot' THEN
                      typeof(m.branch)<>'text' OR m.branch=m.external_id
                      OR NOT (m.parent_id IS m.branch OR (r.id<>m.head AND m.parent_id IS NULL))
                  ELSE 1 END
              OR length(coalesce(m.parent_id,m.branch)) NOT BETWEEN 1 AND 192
              OR instr(coalesce(m.parent_id,m.branch),char(0))<>0
              OR coalesce(m.parent_id,m.branch) GLOB '*[^A-Za-z0-9_.:@+-]*'""",
        """SELECT 1 FROM knowledge k LEFT JOIN versions v ON v.id=k.active_id
           WHERE (k.active_id<>'' AND (v.id IS NULL OR v.knowledge_id<>k.id))
              OR (k.active_id='' AND (
                  EXISTS(SELECT 1 FROM parts p WHERE p.knowledge_id=k.id)
                  OR NOT EXISTS(SELECT 1 FROM versions h WHERE h.knowledge_id=k.id)
                  OR EXISTS(SELECT 1 FROM versions h WHERE h.knowledge_id=k.id
                     AND h.status NOT IN ('updated','stale','invalid'))))""",
        """SELECT 1 FROM versions v JOIN knowledge k ON k.id=v.knowledge_id
           JOIN revisions r ON r.id=v.anchor_id JOIN messages m ON m.id=r.message_id
           WHERE k.scope_id<>m.scope_id""",
        """SELECT 1 FROM evidence e JOIN versions v ON v.id=e.version_id
           JOIN knowledge k ON k.id=v.knowledge_id
           JOIN revisions r ON r.id=e.revision_id JOIN messages m ON m.id=r.message_id
           WHERE e.end>length(r.text) OR k.scope_id<>m.scope_id""",
        """SELECT 1 FROM parts p JOIN messages m ON m.id=p.message_id
           LEFT JOIN knowledge k ON k.id=p.knowledge_id
           LEFT JOIN versions v ON v.id=p.version_id
           WHERE k.scope_id<>m.scope_id OR v.knowledge_id<>k.id""",
        """SELECT 1 FROM review_attempts a JOIN versions v ON v.id=a.version_id
           JOIN knowledge k ON k.id=v.knowledge_id
           WHERE a.knowledge_id<>k.id OR a.scope_id<>k.scope_id""",
        """SELECT 1 FROM review_attempts WHERE hint2_at IS NOT NULL AND (
           typeof(hint2_at)<>'integer' OR hint2_at<0 OR hint2_at>=32503680000
           OR guidance IS NULL OR hint_at IS NULL OR hint_at<offered_at
           OR hint2_at<hint_at OR hint2_at>answered_at)""",
        """SELECT 1 FROM review_attempts a
           WHERE a.version<>(SELECT count(*) FROM review_changes c WHERE c.review_id=a.id)
           OR (a.grade IS NOT NULL AND NOT EXISTS
               (SELECT 1 FROM review_changes c WHERE c.review_id=a.id AND
                c.version=a.version AND c.grade=a.grade AND c.via=a.via))""",
        """SELECT 1 FROM relations r JOIN knowledge a ON a.id=r.from_id JOIN knowledge b ON b.id=r.to_id
           WHERE a.scope_id<>b.scope_id""",
        """SELECT 1 FROM relation_reviews x JOIN relations r ON r.id=x.relation_id
           JOIN versions a ON a.id=x.from_version_id JOIN versions b ON b.id=x.to_version_id
           WHERE a.knowledge_id<>r.from_id OR b.knowledge_id<>r.to_id""",
        """SELECT 1 FROM matches t JOIN messages a ON a.id=t.current_id JOIN messages b ON b.id=t.previous_id
           WHERE a.scope_id<>b.scope_id""",
        """SELECT 1 FROM separations x JOIN knowledge k ON k.id=x.knowledge_id
           JOIN messages m ON m.id=x.message_id
           LEFT JOIN knowledge o ON o.id=x.original_id
           LEFT JOIN versions v ON v.id=x.created_version_id
           LEFT JOIN revisions detached ON detached.id=v.anchor_id
           LEFT JOIN versions old ON old.id=x.prior_version_id
           LEFT JOIN matches pair ON pair.id=x.match_id
           LEFT JOIN relations r ON r.id=x.relation_id
           WHERE k.scope_id<>m.scope_id OR (o.id IS NOT NULL AND o.scope_id<>k.scope_id)
             OR k.id=o.id OR v.knowledge_id<>k.id OR old.knowledge_id IS NOT NULL AND old.knowledge_id IS NOT o.id
             OR m.role<>'user' OR detached.message_id<>x.message_id OR NOT v.manual
             OR (pair.id IS NOT NULL AND m.id NOT IN (pair.current_id,pair.previous_id))
             OR (r.id IS NOT NULL AND (r.from_id<>k.id OR r.to_id<>o.id))""",
        """SELECT 1 FROM topic_changes t LEFT JOIN topic_items i ON i.change_id=t.id
           LEFT JOIN knowledge k ON k.id=i.knowledge_id
           WHERE i.change_id IS NULL OR t.scope_id<>k.scope_id""",
    )
    for query in checks:
        if db.execute(query + " LIMIT 1").fetchone():
            raise BackupError("backup_relations")
    _check_mirror_rules(db)
    for code, kind, viewed in db.execute(
        """SELECT guidance,kind,max(hint2_at IS NOT NULL) FROM review_attempts
           WHERE guidance IS NOT NULL GROUP BY guidance,kind"""
    ):
        _check_guidance(code, kind, bool(viewed))
    # A bad candidate would prevent rebuilding the Wiki on reauthorization.
    try:
        _check_quotes(db)
        for (manual,) in db.execute("SELECT manual FROM messages WHERE manual<>'{}'"):
            overrides = json.loads(manual)
            if not isinstance(overrides, dict) or overrides.keys() - {
                "kind",
                "domain",
                "scene",
                "parts",
            }:
                raise TypeError
    except (ValueError, TypeError, RecursionError):
        raise BackupError("backup_data") from None


def finish_restore(db: sqlite3.Connection, now: int) -> None:
    from .. import practice_upgrade

    if not db.execute("SELECT 1 FROM local_config WHERE key='prefs'").fetchone():
        raise BackupError("backup_format")
    # All supported layouts omit prior model usage, including cancelled and
    # unresolved requests. A new host cannot infer permission to repeat them.
    db.execute(
        "INSERT OR IGNORE INTO restored_messages(message_id) SELECT id FROM messages WHERE role IN ('user','assistant')"
    )
    db.execute(
        """INSERT INTO restored_mirrors(mirror_key,message_id)
           SELECT mirror_key,id FROM messages WHERE mirror_key IS NOT NULL AND role IN ('user','assistant')"""
    )
    db.execute("UPDATE scopes SET revision=revision+1")
    practice_upgrade.stage(db)
    db.execute(
        """UPDATE messages SET dirty=1, status='needs_review'
           WHERE dirty=1 OR status IN ('queued','running','retry','processing')"""
    )
    db.execute(
        "UPDATE review_attempts SET invalidated_at=? WHERE grade IS NULL AND invalidated_at IS NULL",
        (now,),
    )
    for (version_id,) in db.execute(
        "SELECT DISTINCT version_id FROM review_attempts WHERE grade IS NOT NULL"
    ):
        refresh(db, version_id)
