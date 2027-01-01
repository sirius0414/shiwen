"""Replay one bounded correction against the exact original evidence, never an invalid answer."""

from __future__ import annotations

from ..gateway import GatewayError
from .packets import Book, Request


def position(req: Request) -> str:
    payload = req.payload
    return next(
        payload[k]
        for k in ("packet", "segment", "selection", "outline", "audit", "candidate")
        if k in payload
    )


def resolve(book: Book, req: Request, results: dict, log: list[dict]) -> Request | dict:
    result = results.get(req.key)
    if result is None:
        return req
    if book.legacy:
        return result
    location = {"stage": req.stage, "packet": position(req)}
    for field in result.get("fixed", []):
        log.append(location | {"cause": "normalized_ids", "field": field, "outcome": "local"})
    if not (result.get("error") or result.get("overflow")):
        return result
    error = result.get("error", "incomplete")
    problem = result.get("diagnosis", {"cause": error, "field": ""})
    units = result.get("failed", [])
    entry = location | problem | {"units": units, "outcome": "held"}
    log.append(entry)
    # An unconfirmed delivery, a refusal, an unrelated model or a transport
    # failure is never a validation retry. A new request also needs a new budget slot.
    if (
        not result.get("diagnosis")
        or req.payload.get("retry")
        or problem["cause"]
        in ("connection_model_mismatch", "connection_response", "connection_message")
        or error not in ("invalid_output", "unsupported_claim", "incomplete")
    ):
        return result
    try:
        retry = book.repair(req, problem, units)
    except GatewayError:
        return result
    corrected = results.get(retry.key)
    if corrected is None:
        return retry
    for field in corrected.get("fixed", []):
        log.append(location | {"cause": "normalized_ids", "field": field, "outcome": "local"})
    if not (corrected.get("error") or corrected.get("overflow")):
        entry["outcome"] = "recovered"
    else:
        entry["outcome"] = "retried"
        log.append(
            location
            | corrected.get("diagnosis", {"cause": corrected.get("error", "incomplete"), "field": ""})
            | {"units": corrected.get("failed") or units, "outcome": "held"}
        )
    if "core" not in req.payload or not units:
        return corrected
    # Only validated items survive. Neither a failed child nor a subsequent
    # correction can erase valid events reported by the first reading.
    combined = corrected | {
        name: result.get(name, []) + corrected.get(name, []) for name in ("items", "changes")
    }
    if entry["outcome"] == "retried":
        combined["failed"] = corrected.get("failed") or units
    return combined
