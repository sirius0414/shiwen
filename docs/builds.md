# Verified builds

English · [简体中文](builds.zh-CN.md)

The [CI workflow](../.github/workflows/ci.yml) checks the application on Linux, Windows and macOS and runs the browser suite in Chromium, Firefox and WebKit. Pushes to `main` and `ci/**` and manual runs also build the packages below. Only successful checks on `main` can reach the provenance job. It downloads the two packages without checking out or running application code. The workflow has no access to a running library and never connects to a deployment target.

| Target | Artifact | Checks |
| --- | --- | --- |
| Linux x86-64 Docker host | `nas-amd64` | Fresh installation, pair two clients, check duplicate ingestion, Wiki and review, restore an encrypted export separately, update, undo and finalize |
| Apple silicon Mac | `macos-arm64-development` | Build the menu bar app, verify signatures and notices, install in a disposable user folder and check the collector without pairing |

## NAS prereleases

On a non-fork repository owned by a personal account, the owner can publish a Linux x86-64 prerelease by pushing to `main` or starting a fresh CI run on `main`. The original actor and the person starting the attempt must both be the owner. The publishing job checks the current branch tip and the package attestation. The tag is `nas-<run ID>-<attempt>`. These builds leave the latest stable release unchanged.

From the matching GitHub Release, download the archive and its Sigstore bundle to an empty directory. Set `REPOSITORY` to the trusted `OWNER/REPOSITORY` and `COMMIT` to the independently reviewed 40-character commit. Verify before extracting.

```sh
gh attestation verify shiwen-nas-amd64.tar.gz \
  --bundle shiwen-nas-amd64.tar.gz.sigstore.json --repo "$REPOSITORY" \
  --source-ref refs/heads/main --source-digest "$COMMIT" \
  --signer-workflow "$REPOSITORY/.github/workflows/ci.yml" \
  --deny-self-hosted-runners --predicate-type https://slsa.dev/provenance/v1
```

For automated verification, also match the signed repository and owner IDs and run invocation to the intended successful workflow attempt. See [offline verification](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/verify-attestations-offline) for trusted root management.

## Retrieve one Actions artifact

Use a trusted checkout and a recent [GitHub CLI](https://cli.github.com/manual/gh_attestation_verify) with Actions read access, plus Python 3.11 or later. Choose the repository and review the exact 40-character commit ID independently. Set `REPOSITORY` to `OWNER/REPOSITORY` and `COMMIT` to that ID. Run from the project root. Use a new private directory each time.

```sh
mkdir -p build
mkdir -m 700 build/verified
python3 -IB scripts/fetch_build.py nas --repo "$REPOSITORY" --commit "$COMMIT" --output build/verified
```

Use `mac` instead of `nas` to inspect the Mac package. The [download helper](../scripts/fetch_build.py) requires a successful matching main run, the exact artifact, the GitHub archive digest, a single expected filename and a verified GitHub-hosted build attestation for the pinned workflow, source ref and commit. It publishes a file only after verification and prints the SHA-256 of the inner package. It never installs it. NAS artifacts are kept for seven days and Mac development artifacts for one day. If they expire, run the workflow again on the reviewed main revision. Check the new commit ID if main has advanced.

Use `--archive` to check the GitHub artifact digest again at the receiving end. The helper verifies the inner package attestation and saves the original Actions ZIP, printing its SHA-256. After transfer, independently retrieve the artifact size and digest for the same workflow run and match both before unpacking.

## Deploy

**NAS.** Transfer only `shiwen-nas-amd64.tar.gz` over a trusted channel. Compare its SHA-256 on the destination with the one printed above. Extract in a new private folder. Follow [the NAS update instructions](../server/nas/README.md#updating-a-managed-installation). Keep a verified off-host backup and test recovery before stopping a working service. Verify the existing Web entry point and device before finalizing. The update leaves network and storage configuration in place.

**Mac.** The development ZIP is ad hoc signed for build verification. GitHub provenance does not establish an Apple Developer ID or notarization. For personal development, [build locally](../server/macos/BUILD.md) from the reviewed commit and follow [installation and rollback](../desktop/macos/README.md#install-update-and-roll-back). Use `--local-build` only with your own locally produced archive. Keep Gatekeeper enabled. Keep the existing app available until sync is verified.
