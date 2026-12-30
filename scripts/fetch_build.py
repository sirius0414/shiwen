"""Fetch one attested artifact from a specific, successful main commit on GitHub."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

PACKAGES = {
    "nas": ("nas-amd64", "shiwen-nas-amd64.tar.gz"),
    "mac": ("macos-arm64-development", "Shiwen.zip"),
}
WORKFLOW = ".github/workflows/ci.yml"
LIMIT = 192 << 20


class Refused(Exception):
    pass


def require(value, message="构建信息不匹配。 Unexpected build metadata."):
    if not value:
        raise Refused(message)


def gh(*args: str, output=None):
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_HOST="github.com", GH_PAGER="cat")
    result = subprocess.run(
        ["gh", *args],
        env=env,
        stdout=subprocess.PIPE if output is None else output,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=1500 if output is not None else 300,
        check=False,
    )
    require(
        result.returncode == 0,
        "GitHub 请求或来源核验失败。 GitHub request or provenance check failed.",
    )
    return result.stdout


def metadata(endpoint: str):
    return json.loads(gh("api", "--hostname", "github.com", endpoint))


def choose(repository: str, commit: str, artifact: str):
    require(re.fullmatch(r"[A-Za-z0-9][\w-]*/[A-Za-z0-9_][\w.-]*", repository, re.ASCII))
    require(re.fullmatch("[0-9a-f]{40}", commit))
    api = f"repos/{repository}/actions/"
    runs = metadata(api + f"workflows/ci.yml/runs?branch=main&head_sha={commit}&per_page=20")
    matches = [
        r
        for r in runs["workflow_runs"]
        if r["event"] in {"push", "workflow_dispatch"}
        and r["head_branch"] == "main"
        and r["head_sha"] == commit
        and r["path"] == WORKFLOW
        and r["head_repository"]["full_name"].lower() == repository.lower()
        and r["repository"]["full_name"].lower() == repository.lower()
    ]
    require(matches, "未找到匹配的构建。 No matching main build.")
    latest = max(matches, key=lambda item: item["run_number"])
    require(
        latest["status"] == "completed" and latest["conclusion"] == "success",
        "最新构建尚未通过。 Latest matching build has not passed.",
    )
    run = latest["id"]
    require(type(run) is int and run > 0)
    found = metadata(api + f"runs/{run}/artifacts?per_page=100")
    require(found["total_count"] == len(found["artifacts"]))
    results = [a for a in found["artifacts"] if a["name"] == artifact]
    require(
        len(results) == 1 and results[0]["expired"] is False,
        "构建包缺失、重复或已到期。 Artifact missing, ambiguous or expired.",
    )
    item = results[0]
    require(
        type(item["id"]) is int
        and item["id"] > 0
        and item["workflow_run"]["id"] == run
        and item["workflow_run"]["head_sha"] == commit
        and item["workflow_run"]["head_branch"] == "main"
        and 0 < item["size_in_bytes"] <= LIMIT
        and re.fullmatch("sha256:[a-f0-9]{64}", item["digest"])
    )
    return api + f"artifacts/{item['id']}/zip", item


def unpack(archive: Path, member: Path, item):
    require(archive.stat().st_size == item["size_in_bytes"])
    with archive.open("rb") as stream:
        require("sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() == item["digest"])
    with zipfile.ZipFile(archive) as wrapper:
        (entry,) = wrapper.infolist()
        require(
            entry.filename == member.name == entry.orig_filename
            and stat.S_IFMT(entry.external_attr >> 16) in {0, stat.S_IFREG}
            and 0 < entry.file_size <= LIMIT
            and entry.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
        )
        with wrapper.open(entry) as source, member.open("xb") as dest:
            shutil.copyfileobj(source, dest)
        require(member.stat().st_size == entry.file_size)


def fetch(repository: str, commit: str, target: str, output: Path, *, archive: bool = False):
    artifact, filename = PACKAGES[target]
    require(output.is_dir() and not output.is_symlink(), "请选择已有目录。 Choose an existing folder.")
    destination = output / (artifact + ".zip" if archive else filename)
    require(
        not destination.exists() and not destination.is_symlink(), "文件已存在。 File already exists."
    )
    endpoint, item = choose(repository, commit, artifact)
    with tempfile.TemporaryDirectory(dir=output, prefix=".shiwen-") as scratch:
        wrapper = Path(scratch) / "download.zip"
        with wrapper.open("xb") as stream:
            gh("api", "--hostname", "github.com", endpoint, output=stream)
        member = Path(scratch) / filename
        unpack(wrapper, member, item)
        member.chmod(0o600)
        gh(
            "attestation",
            "verify",
            str(member.resolve()),
            "--hostname",
            "github.com",
            "--repo",
            repository,
            "--source-ref",
            "refs/heads/main",
            "--source-digest",
            commit,
            "--signer-workflow",
            f"{repository}/{WORKFLOW}",
            "--deny-self-hosted-runners",
            "--predicate-type",
            "https://slsa.dev/provenance/v1",
        )
        verified = wrapper if archive else member
        verified.chmod(0o600)
        with verified.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if archive:
            require("sha256:" + digest == item["digest"])
        # Same filesystem. Never overwrite another file, even if it appeared during verification.
        os.link(verified, destination)
        return digest, destination.name


def main():
    parser = argparse.ArgumentParser(description="下载已核验的构建包。 Fetch a verified package.")
    parser.add_argument("target", choices=PACKAGES)
    parser.add_argument("--repo", required=True, help="仓库 · OWNER/REPOSITORY")
    parser.add_argument("--commit", required=True, help="主分支完整提交标识 · Full main commit SHA")
    parser.add_argument("--output", type=Path, required=True, help="已有目录 · Existing folder")
    parser.add_argument(
        "--archive",
        action="store_true",
        help="保留已核验的 Actions ZIP · Return the verified Actions ZIP",
    )
    args = parser.parse_args()
    try:
        print(*fetch(args.repo, args.commit, args.target, args.output, archive=args.archive), sep="  ")
    except Refused as exc:
        sys.exit(str(exc))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
        RuntimeError,
    ):
        sys.exit("下载或校验未完成。 Download or verification incomplete.")


if __name__ == "__main__":
    main()
