# 拾问 · Shiwen

English · [简体中文](README.zh-CN.md)

Shiwen is an open-source personal knowledge and review assistant for ChatGPT and Codex. Use the web app to revisit questions, check evidence, edit knowledge and topics, search, and practice. The desktop app handles collection and sync on each computer. This is a development build. There is no official installer yet.

## Try a temporary library

Use Python 3.11 or later, [uv](https://docs.astral.sh/uv/), a supported Node.js version starting at 22.12, and npm. Run these commands at the repository root.

```sh
uv sync --locked
npm --prefix web ci
npm --prefix web run build
uv run --locked python -m shiwen demo
```

On the same computer, open the `/demo/` address printed in the terminal. The demo uses a temporary library and fictional questions. It requires no pairing, model account or local Codex installation. Try searching for “prism”, checking the source of a knowledge entry, and revealing and grading a question from Today. Press Ctrl+C to stop the server. A normal shutdown removes the temporary data.

## Connect a personal library

1. Follow the [server guide](docs/server.md) to initialize and run a library on the computer that will store your data. Set a separate password when you first open the web app. Access from other devices requires trusted HTTPS.
2. In Data & Settings, choose a source, date range and retention policy. Create a device pairing with the minimum permissions it needs. Keep both the library and the device state in private locations outside the repository.
3. Connect the [macOS menu bar app](desktop/macos/README.md) or [Windows tray app](desktop/windows/README.md) to the same service. Confirm the local project and read permissions. You can also use the [command-line client](docs/client.md). Run a manual sync and check coverage on the web.
4. Enable background sync, lookup, practice reminders and [model calls](docs/models.md) as needed. [Back up and rehearse recovery](docs/backup.md) regularly.

To browse stored knowledge you only need the server. Quitting a desktop client pauses new collection from that computer. The web app and server remain available. Closing the settings window leaves the resident client running under the background permissions you granted.

## Availability

- Local Codex collection requires a compatible App Server and an explicitly authorized personal project. Before-answer lookup needs separate project authorization and host support. See [collection and session integration](docs/client.md).
- Full automatic history access for ordinary Chat and Work is currently unavailable. Cross-device sync, model sign-in and MCP integration do not grant that permission. Manual snapshots have separate coverage.
- Rules, keyword search and practice work without a model. Vector search requires a compatible model and an index. Check the evidence and edit entries on the web. Keep uncertain claims under review.
- The interface supports English and Simplified Chinese. Study days use Beijing time. Check the recipient, permissions and budget before enabling a service that may incur charges.

## Develop and verify

See [verified builds](docs/builds.md) for hosted checks, artifact provenance and deployment on a Linux NAS or a Mac.

```sh
uv sync --locked --all-extras
uv run --locked --all-extras python -m pytest
npm --prefix web test
npm --prefix web run build
uv run --locked --all-extras python scripts/build_wheel.py
```

Run pytest directly without creating a new `TMPDIR`. Each run uses a private directory in `.shiwen-pytest/`. Pytest removes passing tests’ temporary files as they finish. The session removes the rest on success, failure, Ctrl+C or a handled termination signal. After a forced stop or power loss, the next default run in the same checkout recovers abandoned directories. It leaves concurrent runs and caller-created directories alone. An explicit `--basetemp` uses pytest’s own rules, which can erase the chosen directory on startup. Use only a dedicated, disposable path.

Web output goes to `web/dist`. The packaging script above includes the compiled web app with the server in a wheel under `build/dist`. To run browser checks, install the Playwright browsers in `web` and run `npm run test:browser` there.

Read the [development rules](AGENTS.md) before contributing. Use fictional examples in bug reports, tests and screenshots. Keep private discussions and sensitive data out of public posts and Git history.

## License

[MIT](LICENSE)
