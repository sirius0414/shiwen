"""Traverse exact message identities without reading text or activating a source."""

from __future__ import annotations

from sqlite3 import Connection

from .db import encode, val


def related(*, include_replies: bool = False, all_imported: bool = False) -> str:
    """Each source identifier and key is visited once, even in a cycle of revisions."""
    # Only a conversation removal includes answers, and never the reverse edge.
    seed = "SELECT 0,id FROM rm_message" if include_replies else "SELECT 0,value FROM json_each(?)"
    if all_imported:
        seed = "SELECT 0,message_id FROM restored_messages"
    replies = (
        """
            UNION
            SELECT 0,a.id FROM related r CROSS JOIN messages m ON m.id=r.value AND m.role='user'
            CROSS JOIN messages a ON a.scope_id=m.scope_id AND a.thread_id=m.thread_id
              AND a.branch=m.branch AND a.parent_id=m.external_id AND a.role IN ('assistant','tool')
              WHERE NOT r.is_key
    """
        if include_replies
        else ""
    )
    return f"""
        WITH RECURSIVE related(is_key,value) AS (
            {seed}
            UNION
            SELECT 1,m.mirror_key FROM related r CROSS JOIN messages m ON m.id=r.value
              WHERE NOT r.is_key AND m.mirror_key IS NOT NULL
            UNION
            SELECT 1,h.mirror_key FROM related r CROSS JOIN prior_mirrors h ON h.message_id=r.value
              WHERE NOT r.is_key
            UNION
            SELECT 1,h.mirror_key FROM related r CROSS JOIN restored_mirrors h ON h.message_id=r.value
              WHERE NOT r.is_key
            UNION
            SELECT 0,m.id FROM related r CROSS JOIN messages m ON m.mirror_key=r.value WHERE r.is_key
            UNION
            SELECT 0,h.message_id FROM related r CROSS JOIN prior_mirrors h ON h.mirror_key=r.value
              WHERE r.is_key
            UNION
            SELECT 0,h.message_id FROM related r CROSS JOIN restored_mirrors h ON h.mirror_key=r.value
              WHERE r.is_key
            {replies}
        ) SELECT * FROM related
    """


def protect_migration(db: Connection, keys: set[str] | None = None) -> None:
    """A new link to imported material cannot grant automatic model dispatch.

    In a batch, seed only the components that already contain imported data.
    Passing no keys repairs libraries created before late identities were tracked.
    """
    if keys is None:
        if not val(db, "SELECT 1 FROM restored_messages"):
            return
        query = related(all_imported=True)
        params = ()
    else:
        if not keys or not val(db, "SELECT 1 FROM restored_mirrors"):
            return
        seeds = [
            row[0]
            for row in db.execute(
                """SELECT DISTINCT r.message_id FROM json_each(?) k
                   CROSS JOIN restored_mirrors r ON r.mirror_key=k.value""",
                (encode(sorted(keys)),),
            )
        ]
        if not seeds:
            return
        query, params = related(), (encode(seeds),)
    # Materialize before changing the tables traversed by the recursive query.
    db.execute(
        "CREATE TEMP TABLE migrated_component AS SELECT value AS id FROM ("
        + query
        + ") WHERE NOT is_key",
        params,
    )
    try:
        db.execute("""INSERT OR IGNORE INTO restored_messages(message_id)
            SELECT m.id FROM migrated_component x CROSS JOIN messages m ON m.id=x.id
            WHERE m.role IN ('user','assistant')""")
        db.execute("""INSERT OR IGNORE INTO restored_mirrors(mirror_key,message_id)
            SELECT m.mirror_key,m.id FROM migrated_component x CROSS JOIN messages m ON m.id=x.id
            WHERE m.mirror_key IS NOT NULL AND m.role IN ('user','assistant')""")
    finally:
        db.execute("DROP TABLE temp.migrated_component")
