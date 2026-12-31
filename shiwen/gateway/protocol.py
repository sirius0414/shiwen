"""Build small, tool-free requests and accept only completed, typed results."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Literal

import httpx
from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

from ..privacy import safe_for_model
from .config import GatewayError, RequestTooLarge, Route, decode, encode
from .connections import ConnectionRoute
from .transport import bounded, check, error_code, failure, read_object, request


@dataclass(frozen=True)
class Query:
    path: str
    data: bytes = field(repr=False)
    validator: Draft202012Validator | None = field(default=None, repr=False)
    count: int = 0
    trial: bool = False


ModelMatch = Literal["exact", "version", "unprefixed", "unreported"]


@dataclass
class ResponseCheck:
    """Expose only the validation stage and match type, never provider content."""

    model_match: ModelMatch = "unreported"
    failure: Literal[
        "connection_response",
        "connection_model_mismatch",
        "connection_message",
        "connection_json",
        "connection_schema",
    ] = "connection_response"


@dataclass
class Receipt:
    sent: bool = False
    refused_before_inference: bool = False
    tokens: tuple[int, int] | None = None
    check: ResponseCheck = field(default_factory=ResponseCheck)

    def meter(self, data: dict, path: str):
        info = data.get("usage")
        if not isinstance(info, dict):
            return
        if path == "/responses":
            incoming, outgoing = info.get("input_tokens"), info.get("output_tokens")
        else:
            incoming = info.get("prompt_tokens")
            outgoing = 0 if path == "/embeddings" else info.get("completion_tokens")
        if all(type(t) is int and 0 <= t <= 100_000_000 for t in (incoming, outgoing)) and incoming > 0:
            total = info.get("total_tokens", incoming + outgoing)
            if type(total) is int and total == incoming + outgoing:
                self.tokens = incoming, outgoing


def _validate_query(route: Route, data: dict) -> bytes:
    try:
        encoded = encode(data)
    except (TypeError, ValueError, RecursionError):
        raise GatewayError("invalid_config") from None
    if len(encoded) > route.max_input_bytes:
        raise RequestTooLarge()
    return encoded


def _safe_inputs(values: object):
    if isinstance(values, (tuple, list)):
        for value in values:
            _safe_inputs(value)
    elif isinstance(values, dict):
        for value in values.values():
            _safe_inputs(value)
    elif isinstance(values, str) and values.strip() and not safe_for_model(values):
        raise GatewayError("unsafe_input")


def _local_references(value: object):
    if isinstance(value, list):
        for item in value:
            _local_references(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {"$ref", "$dynamicRef"} and (
                not isinstance(item, str) or not item.startswith("#/")
            ):
                raise GatewayError("invalid_config")
            _local_references(item)


@lru_cache(maxsize=8)
def _check_contract(encoded_schema: bytes) -> None:
    # Cache schema validation alone. Do not retain individual requests, excerpts or results.
    schema = decode(encoded_schema)
    _local_references(schema)
    Draft202012Validator.check_schema(schema)


def _schema(schema: dict) -> Draft202012Validator:
    try:
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise GatewayError("invalid_config")
        encoded = encode(schema)
        if len(encoded) > 131_072:
            raise GatewayError("invalid_config")
        _check_contract(encoded)
        return Draft202012Validator(schema, registry=Registry())
    except (TypeError, ValueError, SchemaError, RecursionError):
        raise GatewayError("invalid_config") from None


def generation(
    route: Route,
    instructions: str,
    payload: dict,
    schema: dict,
    *,
    stored_exchange: bool = False,
    trial: bool = False,
) -> Query:
    if not isinstance(instructions, str) or not instructions.strip() or not isinstance(payload, dict):
        raise GatewayError("invalid_config")
    validator = _schema(schema)
    user = {"role": "user", "content": _validate_query(route, payload).decode()}
    if stored_exchange is not True:
        _safe_inputs((payload, user["content"]))
    contract = {"name": "shiwen", "schema": schema, "strict": True}
    effort = route.reasoning_effort if isinstance(route, ConnectionRoute) else None
    if route.format == "json_object":
        instructions += "\nReturn only a JSON object matching this schema:\n"
        instructions += _validate_query(route, schema).decode()
    if route.chat_completions:
        fmt = {"type": route.format}
        if route.format == "json_schema":
            fmt["json_schema"] = contract
        data = {
            "model": route.model,
            "messages": [{"role": "system", "content": instructions}, user],
            "max_completion_tokens": route.max_output_tokens,
            "response_format": fmt,
            "stream": False,
        }
        if effort:
            data["reasoning_effort"] = effort
        return Query("/chat/completions", _validate_query(route, data), validator, trial=trial)
    data = {
        "model": route.model,
        "instructions": instructions,
        "input": [user],
        "store": False,
        "stream": route.kind == "plan",
        "text": {
            "format": {"type": route.format, **(contract if route.format == "json_schema" else {})}
        },
    }
    if route.kind != "plan":
        data["max_output_tokens"] = route.max_output_tokens
    if effort:
        data["reasoning"] = {"effort": effort}
    return Query("/responses", _validate_query(route, data), validator, trial=trial)


def embeddings(route: Route, texts: list[str], *, query: bool = False) -> Query:
    if (
        type(query) is not bool
        or not isinstance(texts, list)
        or not 1 <= len(texts) <= 128
        or not all(isinstance(t, str) and t.strip() for t in texts)
    ):
        raise GatewayError("invalid_config")
    _safe_inputs(texts)
    if route.kind == "local":
        if any(len(text) > 32_768 for text in texts):
            raise GatewayError("too_large")
        return Query(
            "local", _validate_query(route, {"texts": texts, "query": query}), count=len(texts)
        )
    data = {"model": route.model, "input": texts, "encoding_format": "float"}
    return Query("/embeddings", _validate_query(route, data), count=len(texts))


def _events(response: httpx.Response) -> Iterator[dict]:
    if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/event-stream":
        raise GatewayError("invalid_output")
    line = bytearray()
    fields = []
    for chunk in bounded(response):
        parts = chunk.split(b"\n")
        for part in parts[:-1]:
            line.extend(part)
            current = bytes(line).removesuffix(b"\r")
            line.clear()
            if current.startswith(b"data:"):
                fields.append(current[5:].removeprefix(b" "))
            elif not current and fields:
                raw = b"\n".join(fields)
                fields.clear()
                if raw == b"[DONE]":
                    return
                yield decode(raw)
        line.extend(parts[-1])


def _terminal(response: httpx.Response) -> dict:
    for event in _events(response):
        kind = event.get("type")
        body = event.get("response")
        if kind == "response.completed" and isinstance(body, dict):
            return body
        if kind in ("error", "response.failed"):
            code = (
                error_code(body) if isinstance(body, dict) else error_code(event) or event.get("code")
            )
            raise failure(code)
        if kind == "response.incomplete":
            raise GatewayError("incomplete")
        if kind in ("response.output_item.added", "response.output_item.done") and event.get(
            "item", {}
        ).get("type") not in ("message", "reasoning"):
            raise GatewayError("invalid_output")
    raise GatewayError("incomplete")


def _chat(body: dict) -> str:
    (choice,) = body["choices"]
    msg = choice["message"]
    if msg.get("refusal") or choice.get("finish_reason") == "content_filter":
        raise GatewayError("refused")
    if choice.get("finish_reason") != "stop":
        raise GatewayError("incomplete")
    if msg.get("role") != "assistant" or msg.get("tool_calls") or msg.get("function_call"):
        raise GatewayError("invalid_output")
    return msg["content"]


def _text(body: dict) -> str:
    if body.get("error") or body.get("status") == "failed":
        raise failure(error_code(body))
    if body.get("status") != "completed" or body.get("incomplete_details"):
        raise GatewayError("incomplete")
    messages = [item for item in body["output"] if item.get("type") != "reasoning"]
    (msg,) = messages
    if msg.get("type") != "message" or msg.get("role") != "assistant":
        raise GatewayError("invalid_output")
    if msg.get("status", "completed") != "completed":
        raise GatewayError("incomplete")
    (content,) = msg["content"]
    if content.get("type") == "refusal":
        raise GatewayError("refused")
    if content.get("type") != "output_text":
        raise GatewayError("invalid_output")
    return content["text"]


def _vectors(body: dict, count: int, dimensions: int) -> list[list[float]]:
    rows = body["data"]
    if not isinstance(rows, list) or len(rows) != count:
        raise GatewayError("invalid_output")
    result = {}
    for row in rows:
        i, values = row["index"], row["embedding"]
        if type(i) is not int or not 0 <= i < count or i in result:
            raise GatewayError("invalid_output")
        if not isinstance(values, list) or len(values) != dimensions or not any(values):
            raise GatewayError("invalid_output")
        if not all(type(v) in (float, int) and math.isfinite(v) and abs(v) <= 1e20 for v in values):
            raise GatewayError("invalid_output")
        result[i] = list(map(float, values))
    return [result[n] for n in range(count)]


def _match_model(route: Route, reported: object) -> ModelMatch:
    if not isinstance(reported, str):
        raise GatewayError("invalid_output")
    if reported == route.model:
        return "exact"
    version = r"-[0-9]{4}-[0-9]{2}-[0-9]{2}"
    if re.fullmatch(re.escape(route.model) + version, reported):
        return "version"
    # A compatible gateway may consume a single routing prefix on the way in.
    # Never discard a different prefix on the way back or accept arbitrary aliases.
    if isinstance(route, ConnectionRoute):
        match = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/([A-Za-z0-9][A-Za-z0-9:._+-]*)", route.model)
        if match and re.fullmatch(re.escape(match[1]) + f"(?:{version})?", reported):
            return "unprefixed"
    raise GatewayError("invalid_output")


def _response_field(validator: Draft202012Validator, path) -> str:
    # Only schema-defined field names and bounded, one-based positions. Never
    # include unexpected keys, a validation message, or any provider value.
    schema = validator.schema
    declared = {
        name
        for item in (schema, *schema.get("$defs", {}).values())
        if isinstance(item, dict)
        for name in item.get("properties", {})
    }
    result = []
    for step in path:
        if type(step) is int and 0 <= step < 999:
            result.append(str(step + 1))
        elif isinstance(step, str) and step in declared and re.fullmatch("[a-z_]{1,32}", step):
            result.append(step)
        else:
            break
        if len(result) >= 6:
            break
    return ".".join(result)


def send(
    route: Route,
    query: Query,
    receipt: Receipt,
    bearer: str,
    transport: httpx.BaseTransport | None,
) -> dict | list[list[float]]:
    if route.kind == "local":
        from .local import embed

        if query.path != "local":
            raise GatewayError("unsupported")
        values = decode(query.data)
        vectors = embed(Path(route.model_dir), route.model, values["texts"], query=values["query"])
        rows = [{"index": i, "embedding": v} for i, v in enumerate(vectors)]
        result = _vectors({"data": rows}, query.count, route.dimensions)
        receipt.sent = True
        receipt.tokens = (0, 0)
        return result
    streaming = route.kind == "plan"
    receipt.sent = True
    accepted = False
    try:
        with request(
            transport,
            "POST",
            route.base_url + query.path,
            bearer=bearer,
            payload=query.data,
            stream=streaming,
            trial=query.trial,
        ) as response:
            if response.status_code != 200:
                receipt.refused_before_inference = response.status_code in (
                    400,
                    401,
                    403,
                    404,
                    405,
                    411,
                    413,
                    415,
                    422,
                    429,
                )
                check(response)
            accepted = True
            body = _terminal(response) if streaming else read_object(response)
        receipt.meter(body, query.path)
        receipt.check.failure = "connection_model_mismatch"
        if "model" in body:
            receipt.check.model_match = _match_model(route, body["model"])
        if query.count:
            return _vectors(body, query.count, route.dimensions)
        receipt.check.failure = "connection_message"
        value = _chat(body) if query.path == "/chat/completions" else _text(body)
        if not isinstance(value, str):
            raise GatewayError("invalid_output")
        receipt.check.failure = "connection_json"
        result = decode(value)
        encode(result)  # Reject invalid Unicode escape pairs before any downstream storage.
        receipt.check.failure = "connection_schema"
        if issue := next(query.validator.iter_errors(result), None):
            error = GatewayError("invalid_output")
            error.response_field = _response_field(query.validator, issue.absolute_path)
            raise error
        return result
    except Unresolvable:
        raise GatewayError("invalid_config") from None
    except GatewayError as error:
        if not accepted and error.code in ("offline", "connection_url"):
            receipt.refused_before_inference = True
        raise
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
        LookupError,
    ):
        raise GatewayError("invalid_output") from None
