"""Tests for offline installation checks and deterministic window pooling."""

import hashlib
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from shiwen.gateway import GatewayError, local

E5 = "intfloat/multilingual-e5-small"
MINI = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class Tokenizer:
    def no_padding(self):
        pass

    def no_truncation(self):
        pass

    def encode(self, text):
        return SimpleNamespace(ids=[0, *map(ord, text), 2])


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """Use tiny pinned byte strings, with no model downloads or native code."""

    def create(name, data):
        (tmp_path / name).write_bytes(data)
        return local._File(name, len(data), hashlib.sha256(data).hexdigest())

    spec = replace(
        local._spec(E5),
        tokenizer=create("tokenizer.json", b"tokens"),
        weights=create("model.onnx", b"weights"),
    )
    monkeypatch.setitem(local._MODELS, E5, spec)
    monkeypatch.setattr(local, "find_spec", lambda name: name)
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "1")
    local._load.cache_clear()
    try:
        yield tmp_path
    finally:
        local._load.cache_clear()


@pytest.fixture
def runtime(installed, monkeypatch):
    calls = []

    def session(data, sess_options, providers):
        assert data == b"weights"
        assert sess_options.intra_op_num_threads == 2
        assert providers == ["CPUExecutionProvider"]
        calls.append("session")
        return object()

    def tokenizer(data):
        assert data == b"tokens"
        calls.append("tokenizer")
        return Tokenizer()

    ort = SimpleNamespace(
        SessionOptions=SimpleNamespace,
        InferenceSession=session,
        disable_telemetry_events=lambda: calls.append("disable"),
    )
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    monkeypatch.setitem(
        sys.modules, "tokenizers", SimpleNamespace(Tokenizer=SimpleNamespace(from_buffer=tokenizer))
    )
    return calls


def test_space_distinguishes_revision_weights_and_pooling():
    assert local.SUPPORTED_MODELS == {E5, MINI}
    assert local.model_space(E5) != local.model_space(MINI)
    for name in local.SUPPORTED_MODELS:
        spec = local._spec(name)
        assert spec.revision in local.model_space(name)
        assert spec.weights.name in local.model_space(name)
        assert "mean-l2-384" in local.model_space(name)
    with pytest.raises(GatewayError, match="unsupported"):
        local.model_space("another/provider")


def test_readiness_is_metadata_only(installed, monkeypatch):
    monkeypatch.setattr(local._File, "verified", lambda *_: pytest.fail("unexpected file read"))
    assert local.available(installed, E5)
    assert not local.available(installed, MINI)
    assert not local.available(installed / "missing", E5)
    assert not local.available(installed, "other")
    monkeypatch.setattr(local, "find_spec", lambda name: None if name == "tokenizers" else name)
    assert not local.available(installed, E5)


def test_runtime_must_opt_out_before_import(installed, runtime, monkeypatch):
    monkeypatch.delenv("ORT_DISABLE_TELEMETRY")
    assert not local.available(installed, E5)
    with pytest.raises(GatewayError, match="unsupported"):
        local.embed(installed, E5, ["example"], query=True)
    assert not runtime


def test_reject_reparse_points_and_symlinks(installed):
    assert local._reparse(SimpleNamespace(st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT))
    target = installed / "model.onnx"
    moved = target.rename(installed / "target.onnx")
    try:
        target.symlink_to(moved)
    except OSError:
        pytest.skip("symlink creation unavailable")
    assert not local.available(installed, E5)
    with pytest.raises(GatewayError, match="invalid_config"):
        local.embed(installed, E5, ["example"], query=True)


@pytest.mark.parametrize("filename", ["tokenizer.json", "model.onnx"])
def test_exact_digest_required_before_native_load(installed, runtime, filename):
    path = installed / filename
    path.write_bytes(b"x" * path.stat().st_size)
    assert local.available(installed, E5)
    with pytest.raises(GatewayError, match="invalid_config"):
        local.embed(installed, E5, ["example"], query=True)
    assert "session" not in runtime
    if filename == "tokenizer.json":
        assert "tokenizer" not in runtime
    path.write_bytes(b"")
    assert not local.available(installed, E5)


def test_one_session_for_concurrent_calls_and_revalidate_replacement(installed, runtime, monkeypatch):
    monkeypatch.setattr(local, "_encode", lambda *args: [1.0])
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: local.embed(installed, E5, [str(i)], query=True), range(8)))
    assert all(out == [[1.0]] for out in results)
    assert runtime == ["disable", "tokenizer", "session"]
    assert local._load.cache_info().maxsize == 1
    changed = installed / "changed"
    changed.write_bytes(b"changed")
    changed.replace(installed / "model.onnx")
    with pytest.raises(GatewayError, match="invalid_config"):
        local.embed(installed, E5, ["another"], query=True)
    assert runtime.count("session") == 1


def test_controlled_errors_only(installed, runtime, monkeypatch):
    def fail(*args):
        raise RuntimeError("synthetic native diagnostic")

    monkeypatch.setattr(local, "_encode", fail)
    with pytest.raises(GatewayError, match="^provider$") as error:
        local.embed(installed, E5, ["synthetic"], query=True)
    assert error.value.__suppress_context__


@pytest.mark.parametrize("texts", [[], [" "], ["x"] * 129, [None], "text"])
def test_malformed_requests_rejected_without_loading(installed, runtime, texts):
    with pytest.raises(GatewayError, match="invalid_config"):
        local.embed(installed, E5, texts, query=True)
    assert not runtime


def test_request_limits(installed, runtime):
    with pytest.raises(GatewayError, match="invalid_config"):
        local.embed(installed, E5, ["query"], query=1)
    with pytest.raises(GatewayError, match="too_large"):
        local.embed(installed, E5, ["字" * 32_769], query=False)
    assert not runtime
    with pytest.raises(GatewayError, match="too_large"):
        list(local._windows(Tokenizer(), local._spec(MINI), "a" * 8191, False))


@pytest.mark.parametrize(
    "name,query,prefix",
    [(E5, True, "query: "), (E5, False, "passage: "), (MINI, True, ""), (MINI, False, "")],
)
def test_prefix_and_all_content_tokens_survive_windowing(name, query, prefix):
    spec = local._spec(name)
    tok = Tokenizer()
    assert list(local._windows(tok, spec, "a", query)) == [(tok.encode(prefix + "a").ids, 1)]
    text = "x" * 1050 + "尾"
    head = tok.encode(prefix.rstrip()).ids[:-1]
    body = []
    for ids, weight in local._windows(tok, spec, text, query):
        assert ids[: len(head)] == head and ids[-1] == 2
        assert len(ids) <= spec.max_length
        assert weight == len(ids) - len(head) - 1
        body.extend(ids[len(head) : -1])
    assert head + body + [2] == tok.encode(prefix + text).ids


def test_mean_pooling_weights_small_tail_and_normalizes():
    np = pytest.importorskip("numpy")
    spec = replace(local._spec(MINI), max_length=5)

    class Session:
        def get_inputs(self):
            return [
                SimpleNamespace(name=name) for name in ("input_ids", "attention_mask", "token_type_ids")
            ]

        def run(self, _, data):
            assert data["input_ids"].dtype == np.int64
            assert data["attention_mask"].all() and not data["token_type_ids"].any()
            n = data["input_ids"].shape[1]
            out = np.zeros((1, n, 384), dtype=np.float32)
            out[0, 0, 0 if n == 5 else 1] = n
            return [out]

    vector = local._encode(Tokenizer(), Session(), spec, "abcd", True)
    assert len(vector) == 384
    assert np.linalg.norm(vector) == pytest.approx(1.0)
    assert vector[0] / vector[1] == pytest.approx(3.0)


@pytest.mark.parametrize("length,fill", [(383, 0), (384, 0), (384, float("nan")), (384, float("inf"))])
def test_invalid_native_output(length, fill):
    np = pytest.importorskip("numpy")
    session = SimpleNamespace(get_inputs=list, run=lambda *_: [np.full((1, 3, length), fill)])
    with pytest.raises(GatewayError, match="invalid_output"):
        local._encode(Tokenizer(), session, local._spec(MINI), "a", True)
