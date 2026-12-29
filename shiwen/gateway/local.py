"""CPU-only sentence embeddings from explicitly installed, pinned model files."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from .config import GatewayError

if TYPE_CHECKING:
    from onnxruntime import InferenceSession
    from tokenizers import Tokenizer

_DIMENSIONS = 384
_MAX_TOKENS = 8192
_LOAD_LOCK = Lock()


def _reparse(info: os.stat_result) -> bool:
    # Junctions on Windows need not have a symbolic-link file mode.
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@dataclass(frozen=True)
class _File:
    name: str
    size: int
    checksum: str

    def stamp(self, directory: Path) -> tuple[int, ...]:
        info = (directory / self.name).lstat()
        if not stat.S_ISREG(info.st_mode) or _reparse(info) or info.st_size != self.size:
            raise GatewayError("invalid_config")
        return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns

    def verified(self, directory: Path) -> bytes:
        with (directory / self.name).open("rb") as stream:
            data = stream.read(self.size + 1)
        if len(data) != self.size or hashlib.sha256(data).hexdigest() != self.checksum:
            raise GatewayError("invalid_config")
        return data


@dataclass(frozen=True)
class _Model:
    revision: str
    max_length: int
    weights: _File
    tokenizer: _File
    prefixes: tuple[str, str]


_MODELS = {
    "intfloat/multilingual-e5-small": _Model(
        "614241f622f53c4eeff9890bdc4f31cfecc418b3",
        512,
        _File(
            "model_qint8_avx512_vnni.onnx",
            118_346_824,
            "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88",
        ),
        _File(
            "tokenizer.json",
            17_082_730,
            "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
        ),
        ("passage: ", "query: "),
    ),
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2": _Model(
        "e8f8c211226b894fcb81acc59f3b34ba3efd5f42",
        128,
        _File(
            "model_qint8_arm64.onnx",
            118_412_398,
            "783fea82d71a58179b830a4dbd2d58447e640609e98eedf9ffa12622d375a672",
        ),
        _File(
            "tokenizer.json",
            9_081_518,
            "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8",
        ),
        ("", ""),
    ),
}
SUPPORTED_MODELS = frozenset(_MODELS)


def _spec(model: str) -> _Model:
    if not isinstance(model, str) or model not in _MODELS:
        raise GatewayError("unsupported")
    return _MODELS[model]


def model_space(model: str) -> str:
    spec = _spec(model)
    return f"{model}@{spec.revision}/{spec.weights.name}/mean-l2-384-windows-v1"


def _stamp(directory: Path, spec: _Model) -> tuple[int, ...]:
    if str(directory).startswith(("//", "\\\\")):
        raise GatewayError("invalid_config")
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or _reparse(info):
        raise GatewayError("invalid_config")
    return spec.tokenizer.stamp(directory) + spec.weights.stamp(directory)


def _can_initialize() -> bool:
    return "onnxruntime" not in sys.modules or os.environ.get("ORT_DISABLE_TELEMETRY") == "1"


def available(directory: Path, model: str) -> bool:
    """Check installation prerequisites without importing ML libraries or reading file contents."""
    try:
        _stamp(directory, _spec(model))
        return _can_initialize() and all(
            find_spec(name) is not None for name in ("numpy", "onnxruntime", "tokenizers")
        )
    except (OSError, ValueError, ImportError, GatewayError):
        return False


@lru_cache(maxsize=1)
def _load(directory: Path, spec: _Model, stamp: tuple[int, ...]) -> tuple[Tokenizer, InferenceSession]:
    # Cache the immutable runtime only. Never cache input text, tokens or vectors.
    # Runtime initialization can precede the Python API. Enforce the native opt-out
    # before its first import and refuse a process with unknown startup policy.
    if not _can_initialize():
        raise GatewayError("unsupported")
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except (ImportError, OSError):
        raise GatewayError("unsupported") from None
    ort.disable_telemetry_events()
    tokenizer = Tokenizer.from_buffer(spec.tokenizer.verified(directory))
    tokenizer.no_padding()
    tokenizer.no_truncation()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.log_severity_level = 4
    # The exact verified bytes are passed to the runtime, with no model path to resolve.
    session = ort.InferenceSession(
        spec.weights.verified(directory), sess_options=options, providers=["CPUExecutionProvider"]
    )
    return tokenizer, session


def _windows(
    tokenizer: Tokenizer, spec: _Model, text: str, query: bool
) -> Iterator[tuple[list[int], int]]:
    prefix = spec.prefixes[int(query)]
    tokens = tokenizer.encode(prefix + text).ids
    if len(tokens) > _MAX_TOKENS:
        raise GatewayError("too_large")
    if len(tokens) <= spec.max_length:
        yield tokens, 1
        return
    # Restore special tokens and the model's prefix on every window. The tail contributes
    # in proportion to the number of content tokens, even for a single-token final window.
    head = tokenizer.encode(prefix.rstrip()).ids[:-1] if prefix else tokens[:1]
    if tokens[: len(head)] != head:
        raise GatewayError("invalid_output")
    width = spec.max_length - len(head) - 1
    for index in range(len(head), len(tokens) - 1, width):
        part = tokens[index : min(index + width, len(tokens) - 1)]
        yield head + part + tokens[-1:], len(part)


def _encode(
    tokenizer: Tokenizer, session: InferenceSession, spec: _Model, text: str, query: bool
) -> list[float]:
    import numpy as np

    pooled = np.zeros(_DIMENSIONS, dtype=np.float32)
    for ids, weight in _windows(tokenizer, spec, text, query):
        tokens = np.asarray([ids], dtype=np.int64)
        # Single, unpadded windows make dynamic quantization independent of batch neighbors.
        data = {
            "input_ids": tokens,
            "attention_mask": np.ones_like(tokens),
            "token_type_ids": np.zeros_like(tokens),
        }
        hidden = session.run(None, {entry.name: data[entry.name] for entry in session.get_inputs()})[0]
        if hidden.shape != (1, len(ids), _DIMENSIONS):
            raise GatewayError("invalid_output")
        pooled += hidden[0].mean(axis=0) * weight
    norm = np.linalg.norm(pooled)
    if not np.isfinite(norm) or not norm:
        raise GatewayError("invalid_output")
    return (pooled / norm).tolist()


def embed(directory: Path, model: str, texts: list[str], *, query: bool) -> list[list[float]]:
    """Encode one request without downloading files, dispatching tools or contacting a provider."""
    spec = _spec(model)
    if (
        type(query) is not bool
        or not isinstance(texts, list)
        or not 1 <= len(texts) <= 128
        or any(not isinstance(text, str) or not text.strip() for text in texts)
    ):
        raise GatewayError("invalid_config")
    if any(len(text) > 32_768 for text in texts):
        raise GatewayError("too_large")
    try:
        with _LOAD_LOCK:
            tokenizer, session = _load(directory, spec, _stamp(directory, spec))
        return [_encode(tokenizer, session, spec, text, query) for text in texts]
    except GatewayError:
        raise
    except OSError:
        raise GatewayError("invalid_config") from None
    except ImportError:
        raise GatewayError("unsupported") from None
    except Exception:  # noqa: BLE001 - native binding errors have heterogeneous types
        # Avoid including native diagnostics, paths, or input material in cross-boundary errors.
        raise GatewayError("provider") from None
