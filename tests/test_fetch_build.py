"""Check release selection and fail-closed extraction without a GitHub account."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import stat
import zipfile
from pathlib import Path

import pytest

SHA = "a" * 40
REPOSITORY = "example/fixture"
SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "fetch_build.py"


@pytest.fixture
def release(monkeypatch):
    spec = importlib.util.spec_from_file_location("fetch_build", SOURCE)
    fetch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fetch)
    run = {
        "id": 77,
        "run_number": 7,
        "head_sha": SHA,
        "event": "push",
        "head_branch": "main",
        "path": fetch.WORKFLOW,
        "repository": {"full_name": REPOSITORY},
        "head_repository": {"full_name": REPOSITORY},
        "status": "completed",
        "conclusion": "success",
    }
    item = {
        "id": 88,
        "name": "nas-amd64",
        "expired": False,
        "workflow_run": {"id": 77, "head_sha": SHA, "head_branch": "main"},
    }
    runs, artifacts, calls = [run], [item], []
    wrapper = io.BytesIO()

    def pack(name="shiwen-nas-amd64.tar.gz", *, link=False, extra=False):
        wrapper.seek(0)
        wrapper.truncate()
        with zipfile.ZipFile(wrapper, "w") as archive:
            entry = zipfile.ZipInfo(name)
            entry.external_attr = ((stat.S_IFLNK if link else stat.S_IFREG) | 0o600) << 16
            archive.writestr(entry, b"fixture")
            if extra:
                archive.writestr("extra", b"unexpected")
        data = wrapper.getvalue()
        item.update(digest="sha256:" + hashlib.sha256(data).hexdigest(), size_in_bytes=len(data))

    def gh(*args, output=None):
        calls.append(args)
        if args[0] == "attestation":
            assert Path(args[2]).read_bytes() == b"fixture"
            return b""
        assert args[:3] == ("api", "--hostname", "github.com")
        assert args[3].startswith("repos/example/fixture/actions/")
        if "workflows/" in args[3]:
            assert f"branch=main&head_sha={SHA}" in args[3]
            return json.dumps({"workflow_runs": runs})
        if "/runs/77/artifacts?" in args[3]:
            return json.dumps({"total_count": len(artifacts), "artifacts": artifacts})
        assert args[3].endswith("/artifacts/88/zip")
        output.write(wrapper.getvalue())

    pack()
    monkeypatch.setattr(fetch, "gh", gh)
    return fetch, runs, artifacts, calls, pack


@pytest.mark.parametrize("target", ["nas", "mac"])
def test_fetch_exact_commit_and_hosted_workflow(release, tmp_path, target):
    fetch, runs, artifacts, calls, pack = release
    artifact, filename = fetch.PACKAGES[target]
    pack(filename)
    artifacts[0]["name"] = artifact
    runs[0]["event"] = "workflow_dispatch"
    assert fetch.fetch(REPOSITORY, SHA, target, tmp_path) == (
        hashlib.sha256(b"fixture").hexdigest(),
        filename,
    )
    target_file = tmp_path / filename
    assert list(tmp_path.iterdir()) == [target_file] and target_file.read_bytes() == b"fixture"
    assert calls[-1][:2] == ("attestation", "verify")
    assert calls[-1][3:] == (
        "--hostname",
        "github.com",
        "--repo",
        REPOSITORY,
        "--source-ref",
        "refs/heads/main",
        "--source-digest",
        SHA,
        "--signer-workflow",
        REPOSITORY + "/.github/workflows/ci.yml",
        "--deny-self-hosted-runners",
        "--predicate-type",
        "https://slsa.dev/provenance/v1",
    )
    with pytest.raises(fetch.Refused):
        fetch.fetch(REPOSITORY, SHA, target, tmp_path)
    assert target_file.read_bytes() == b"fixture" and len(calls) == 4


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("head_sha", "b" * 40),
        ("head_branch", "feature"),
        ("event", "pull_request"),
        ("repository", {"full_name": "example/other"}),
        ("head_repository", {"full_name": "example/fork"}),
        ("path", "different.yml"),
        ("conclusion", "failure"),
        ("status", "in_progress"),
    ],
)
def test_reject_mismatched_workflow(release, tmp_path, field, value):
    fetch, runs, _, calls, _ = release
    runs[0][field] = value
    with pytest.raises(fetch.Refused):
        fetch.fetch(REPOSITORY, SHA, "nas", tmp_path)
    assert len(calls) == 1 and not list(tmp_path.iterdir())


@pytest.mark.parametrize("issue", ["latest", "duplicate", "expired", "id", "digest", "size", "run"])
def test_reject_ineligible_or_modified_artifact(release, tmp_path, issue):
    fetch, runs, artifacts, calls, _ = release
    item = artifacts[0]
    if issue == "latest":
        runs.append({**runs[0], "run_number": 8, "conclusion": "failure"})
    if issue == "duplicate":
        artifacts.append(item.copy())
    if issue == "expired":
        item["expired"] = True
    if issue == "id":
        item["id"] = "../other"
    if issue == "digest":
        item["digest"] = "sha256:" + "0" * 64
    if issue == "size":
        item["size_in_bytes"] += 1
    if issue == "run":
        item["workflow_run"]["id"] += 1
    with pytest.raises(fetch.Refused):
        fetch.fetch(REPOSITORY, SHA, "nas", tmp_path)
    assert all(c[0] == "api" for c in calls) and not list(tmp_path.iterdir())


@pytest.mark.parametrize("issue", ["path", "link", "multiple", "name"])
def test_never_extract_unexpected_names(release, tmp_path, issue):
    fetch, _, _, calls, pack = release
    path = tmp_path / "output"
    path.mkdir()
    name = {"path": "../escape", "name": "other"}.get(issue, fetch.PACKAGES["nas"][1])
    pack(name, extra=issue == "multiple", link=issue == "link")
    with pytest.raises((fetch.Refused, ValueError)):
        fetch.fetch(REPOSITORY, SHA, "nas", path)
    assert list(tmp_path.iterdir()) == [path] and not list(path.iterdir())
    assert len(calls) == 3


def test_no_publication_on_attestation_failure_or_name_race(release, monkeypatch, tmp_path):
    fetch, _, _, _, _ = release
    gh = fetch.gh
    destination = tmp_path / fetch.PACKAGES["nas"][1]

    def failed(*args, **kwargs):
        if args[0] == "attestation":
            raise fetch.Refused()
        return gh(*args, **kwargs)

    monkeypatch.setattr(fetch, "gh", failed)
    with pytest.raises(fetch.Refused):
        fetch.fetch(REPOSITORY, SHA, "nas", tmp_path)
    assert not list(tmp_path.iterdir())

    def competing(*args, **kwargs):
        if args[0] == "attestation":
            destination.write_bytes(b"preserve")
        return gh(*args, **kwargs)

    monkeypatch.setattr(fetch, "gh", competing)
    with pytest.raises(FileExistsError):
        fetch.fetch(REPOSITORY, SHA, "nas", tmp_path)
    assert list(tmp_path.iterdir()) == [destination] and destination.read_bytes() == b"preserve"


def test_archive_preserves_the_verified_actions_digest(release, tmp_path):
    fetch, _, artifacts, calls, _ = release
    digest, name = fetch.fetch(REPOSITORY, SHA, "nas", tmp_path, archive=True)
    assert name == "nas-amd64.zip" and calls[-1][:2] == ("attestation", "verify")
    archive = tmp_path / name
    assert list(tmp_path.iterdir()) == [archive]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    assert artifacts[0]["digest"] == "sha256:" + digest
    with zipfile.ZipFile(archive) as data:
        assert data.read(fetch.PACKAGES["nas"][1]) == b"fixture"
    with pytest.raises(fetch.Refused):
        fetch.fetch(REPOSITORY, SHA, "nas", tmp_path, archive=True)


@pytest.mark.parametrize("tamper", [True, False])
def test_archive_is_withheld_on_verification_failure(release, tmp_path, monkeypatch, tamper):
    fetch, _, _, _, _ = release
    gh = fetch.gh

    def verify(*args, **kwargs):
        if args[0] == "attestation":
            if not tamper:
                raise fetch.Refused()
            Path(args[2]).with_name("download.zip").write_bytes(b"changed")
        return gh(*args, **kwargs)

    monkeypatch.setattr(fetch, "gh", verify)
    with pytest.raises(fetch.Refused):
        fetch.fetch(REPOSITORY, SHA, "nas", tmp_path, archive=True)
    assert not list(tmp_path.iterdir())


def test_untrusted_selectors_rejected_before_gh(release):
    fetch, _, _, calls, _ = release
    for repo, commit in (("other/../name", SHA), (REPOSITORY, "main"), ("-host/name", SHA)):
        with pytest.raises(fetch.Refused):
            fetch.choose(repo, commit, "nas-amd64")
    assert not calls
