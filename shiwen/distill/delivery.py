"""Bind one owner-confirmed timeout retry to its original, still charged work."""

from __future__ import annotations

from sqlite3 import Connection

from ..db import digest, one, val
from ..gateway.config import digest as gateway_digest


def identity(batch: dict, work: str, *, retry: bool = False) -> tuple[str, str]:
    task = digest("reading-retry" if retry else "reading", batch["id"], work)
    return task, gateway_digest("generate", task)


def unresolved(db: Connection, batch: dict) -> dict | None:
    """Keep both receipts in usage. Only a metered retry settles the work in this group."""
    return one(
        db,
        """SELECT g.id AS group_id, g.position, json_extract(g.totals,'$.prior_unconfirmed') AS prior,
                  c.work,c.task_key,c.stage,a.id AS attempt,a.state,a.code,a.started_at,a.elapsed_ms
           FROM distill_groups g
           LEFT JOIN distill_charges c ON c.batch=g.batch AND c.group_id=g.id
           LEFT JOIN gateway_attempts a ON a.task_key=c.task_key AND a.state<>'unsent'
           WHERE g.batch=? AND g.state='queued' AND (
             json_extract(g.totals,'$.prior_unconfirmed')=1 OR (
               (a.metered=0 OR a.state IN ('reserved','uncertain')) AND NOT (
                 a.state='uncertain' AND a.code='timeout' AND EXISTS (
                   SELECT 1 FROM distill_charges r JOIN gateway_attempts m ON m.task_key=r.task_key
                   WHERE r.work=c.work AND r.batch=c.batch AND r.group_id=c.group_id
                     AND m.id>a.id AND m.metered=1 AND m.state IN ('complete','failed')
                 )
               )
             )
           ) ORDER BY g.position,a.id LIMIT 1""",
        (batch["id"],),
    )


def can_retry(db: Connection, batch: dict, receipt: dict) -> bool:
    if (
        receipt["prior"]
        or receipt["state"] != "uncertain"
        or receipt["code"] != "timeout"
        or receipt["task_key"] != identity(batch, receipt["work"])[1]
    ):
        return False
    # Do not retry a retry, an earlier batch's delivery or a competing reservation.
    return not val(
        db,
        """SELECT 1 FROM distill_charges c JOIN gateway_attempts a ON a.task_key=c.task_key
           WHERE c.work=? AND a.id<>? AND (
             (a.state<>'unsent' AND (a.state IN ('reserved','uncertain') OR a.metered=0))
             OR (c.batch=? AND c.task_key<>?)
           )""",
        (receipt["work"], receipt["attempt"], batch["id"], receipt["task_key"]),
    )
