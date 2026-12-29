"""Optimistic concurrency for owner edits, hiding and confirming suggested relationships."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Annotated

from pydantic import Field

from .db import Problem, digest, encode, one

Revision = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


def _revision(left: dict, right: dict, kind: str, nonce: str | None) -> str:
    return digest(
        "link",
        left["revision"],
        left["knowledge_id"],
        left["version_id"],
        left["status"],
        right["knowledge_id"],
        right["version_id"],
        right["status"],
        kind,
        nonce,
    )


def present(db: Connection, sid: str, links: list[dict]) -> list[dict]:
    if not links:
        return []
    endpoints = {link[key] for link in links for key in ("from_id", "to_id")}
    labels = {
        row["knowledge_id"]: dict(row)
        for row in db.execute(
            """SELECT v.knowledge_id,v.question,v.version_id,v.status,s.revision
           FROM json_each(?) ids CROSS JOIN active_versions v ON v.knowledge_id=ids.value
           JOIN scopes s ON s.id=v.scope_id
           WHERE v.scope_id=? AND v.status NOT IN ('invalid','updated')""",
            (encode(sorted(endpoints)), sid),
        )
    }
    decisions = {
        row["relation_id"]: dict(row)
        for row in db.execute(
            """SELECT n.relation_id,n.nonce,x.origin,x.from_version_id,x.to_version_id,
                      p.created_version_id AS scenario_version
               FROM json_each(?) ids CROSS JOIN relation_revisions n ON n.relation_id=ids.value
               JOIN relations r ON r.id=n.relation_id
               LEFT JOIN relation_reviews x ON x.relation_id=n.relation_id
               LEFT JOIN separations p ON p.knowledge_id=r.from_id AND p.original_id=r.to_id
                  AND p.relation_id=r.id AND p.decision='scenario' AND r.kind='contrast'""",
            (encode([r["id"] for r in links]),),
        )
    }
    output = []
    for link in links:
        left, right = labels.get(link["from_id"]), labels.get(link["to_id"])
        if not left or not right:
            continue
        decision = decisions.get(link["id"], {})
        current = all(item["status"] in {"pending", "confirmed"} for item in (left, right))
        if decision.get("origin"):
            stale = (
                not current
                or not link["confirmed"]
                or left["version_id"] != decision["from_version_id"]
                or right["version_id"] != decision["to_version_id"]
            )
            review = {k: decision[k] for k in ("origin", "from_version_id", "to_version_id")}
            link = {**link, "review": {**review, "needs_review": stale}}
            if stale:
                link.update(reason="", boundary="", confirmed=False)
        elif not current and not (
            link["confirmed"]
            and decision.get("scenario_version") == left["version_id"]
            and left["status"] in {"review", "missing"}
            and right["status"] in {"confirmed", "pending"}
        ):
            # A deliberate separation records the owner's scope distinction even
            # while the detached answer is still missing or awaiting review.
            continue
        output.append(
            {
                **link,
                "from_question": left["question"],
                "to_question": right["question"],
                "from_version_id": left["version_id"],
                "to_version_id": right["version_id"],
                "revision": _revision(left, right, link["kind"], decision.get("nonce")),
            }
        )
    return output


def conflict(link: dict) -> Problem:
    hidden = bool(link.get("hidden"))
    return Problem(
        "link_changed",
        409,
        {
            "revision": link["revision"],
            "hidden": hidden,
            "kind": link["kind"],
            "reason": "" if hidden else link["reason"],
            "boundary": "" if hidden else link.get("boundary", ""),
        },
    )


def check_change(
    db: Connection,
    left: dict,
    right: dict,
    kind: str,
    expected: str | None,
    reason: str,
    boundary: str,
    *,
    proposal: bool,
) -> str | None:
    """Return an existing id only for a no-op replay of a current manual decision."""
    record = one(
        db,
        """SELECT r.*,n.nonce,x.from_version_id,x.to_version_id FROM relations r
           JOIN relation_revisions n ON n.relation_id=r.id
           LEFT JOIN relation_reviews x ON x.relation_id=r.id
           WHERE r.from_id=? AND r.to_id=? AND r.kind=?""",
        (left["knowledge_id"], right["knowledge_id"], kind),
    )
    if not record:
        if expected and expected != _revision(left, right, kind, None):
            raise Problem("stale_version", 409)
        return None
    record["revision"] = _revision(left, right, kind, record["nonce"])
    current = (
        record["confirmed"]
        and not record["hidden"]
        and record["from_version_id"] == left["version_id"]
        and record["to_version_id"] == right["version_id"]
    )
    if not proposal and current and reason == record["reason"] and boundary == record["boundary"]:
        return record["id"]
    if expected != record["revision"]:
        if not current:
            record.update(reason="", boundary="")
        raise conflict(record)
    return None


def hide(db: Connection, rid: str, expected: str, at: int, locale: str) -> None:
    from . import wiki

    current = one(
        db,
        """SELECT r.*,a.scope_id FROM relations r
           JOIN active_versions a ON a.knowledge_id=r.from_id
           JOIN active_versions b ON b.knowledge_id=r.to_id AND a.scope_id=b.scope_id
           WHERE r.id=?""",
        (rid,),
    )
    if current and current["hidden"]:
        return
    if current:
        links = present(db, current["scope_id"], [current])
    else:
        # A derived suggestion may have changed since the browser last loaded it.
        suggestion = wiki.suggestion(db, rid, at, locale)
        links = [suggestion] if suggestion else []
    if not links:
        raise Problem("not_found", 404)
    link = links[0]
    if expected != link["revision"]:
        raise conflict(link)
    db.execute(
        """INSERT INTO relations VALUES(?,?,?,?,'',0,1,'')
        ON CONFLICT(from_id,to_id,kind) DO UPDATE SET hidden=1,confirmed=0,reason='',boundary=''""",
        (rid, link["from_id"], link["to_id"], link["kind"]),
    )
    db.execute("DELETE FROM relation_reviews WHERE relation_id=?", (rid,))
