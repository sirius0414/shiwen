# Run the Shiwen server and web app

[简体中文](server.zh-CN.md) · [Project home](../README.md)

Run one service process per library. The server stores data, processes questions and serves the full web app. It runs independently of the desktop client, Codex, Node.js and model services. These commands target macOS, Windows and Linux with Python 3.11 or newer and SQLite FTS5. Replace the uppercase file names, example domain and bind address with your own values.

## Install

On a build machine, follow the [project instructions](../README.md) to build the web app and wheel. Copy the wheel to a new private working directory on the server. Installation needs a Python package index or an existing dependency cache.

On macOS or Linux, run the following commands in a terminal.

```sh
python3 -m venv runtime
. runtime/bin/activate
python -m pip install ./shiwen-0.1.0-py3-none-any.whl
python -m shiwen demo
```

On Windows, PowerShell can invoke the environment's interpreter directly without changing script execution policy.

```powershell
py -3 -m venv runtime
.\runtime\Scripts\python.exe -m pip install .\shiwen-0.1.0-py3-none-any.whl
.\runtime\Scripts\python.exe -m shiwen demo
```

Visit the `/demo/` address printed in the terminal. The temporary sample has no password. Keep personal data out of it. Press Ctrl+C to stop. In the examples below, `python` means the new environment's interpreter. When working from source you can also substitute `uv run --locked python`.

## Initialize and run a library

The server and restore commands hold an operating system lock on an empty file next to the library with the suffix `.shiwen-lock`. Leave this file in place. Its presence does not indicate an active server. Stop the server before restoring, and use a single file path without hard links. Backups taken with the create command may run while the server is running.

Choose a directory on local storage accessible only to the service account. Use operating system access controls and disk encryption. The live library holds readable, redacted content. Keep it out of sync folders, shared network drives and Git repositories. On a NAS, run the service against a local volume and connect other devices over HTTPS.

```sh
python -m shiwen init --db LIBRARY
python -m shiwen serve --db LIBRARY
```

`init` only initializes a new file. Use `serve` on subsequent starts. The server stops if the original file is missing. Open the address in the terminal and set a separate password of at least 12 characters. Browser sessions last 14 days. Revoke other browser sessions in Settings. Desktop devices are paired and revoked separately. On a shared computer, use `--setup-file FIRST_CODE_FILE` on the first run. Keep this file readable only by the service account and store an independently generated random setup code of 16–256 characters in it. Remove the option and dispose of the temporary file after setup.

- `--port PORT` selects the listening port. The default is 8765.
- `--demo` adds an isolated temporary sample beside the owner library for direct loopback access. Leave the sample to return to the personal library.
- `--model-config MODELS_FILE` loads the [server model configuration](models.md). Manage its credentials under the same service account.
- `GET /health` checks service and library readability. See the web app for collection and processing status.
- Study days and collection windows follow Beijing time. Keep the server clock synchronized.

## Connect other devices

Use trusted HTTPS on a controlled network. Avoid exposing the sign-in page directly to the public internet. You can set the password locally and stop the loopback service first, or enter a setup code when prompted at initial remote startup. An unattended first remote start requires `--setup-file FIRST_CODE_FILE`.

**For direct HTTPS**, supply a local IPv4 bind address, the single hostname covered by the certificate, a full certificate chain and a private key file.

```sh
python -m shiwen serve --db LIBRARY --host BIND_IPV4 --public-host library.invalid --cert CERTIFICATE_FILE --key PRIVATE_KEY_FILE
```

Browsers and clients must trust the certificate issuer and use the same hostname and actual port. Keep passwords and private key contents out of command arguments.

**For TLS termination on the same machine**, keep the backend on loopback.

```sh
python -m shiwen serve --db LIBRARY --public-host library.invalid --proxy-loopback
```

Give the service its own hostname at the site root. Validate the site and TLS, preserve the original `Host` including any nonstandard port, overwrite `X-Forwarded-Proto` with `https` and reject user-supplied forwarding information. Trust only a controlled local proxy. Disable caching and avoid logging path parameters, bodies, cookies, authorization headers or pairing codes. Limit connection time and request sizes. Collection batches allow 8 MiB, authentication and pairing allow 8 KiB, and other JSON requests allow 256 KiB. The server allows 60 seconds for a request body.

## Keep the service running and upgrade

Use the operating system's service manager to run the same `serve` command. Set the working directory, interpreter and library location explicitly, use a restricted account and limit restarts on failure. Avoid multiple processes or live reload for one database. Features that require the system credential store need a working secure backend for that service account.

[Create an encrypted backup and verify recovery](backup.md) before upgrading. Stop the old process, try the new package in a separate environment and verify the matching web app. Startup checks the application identity and schema version and upgrades supported older libraries. To roll back, restore a pre-upgrade backup into an empty location. Do not force an old program to open a newer database.

For connection issues, check the server process, bind address, port, certificate trust and proxy. Check [desktop pairing and local grants](client.md) separately for collection errors. If the web app disconnects, reconnect and check whether your last change was saved.
