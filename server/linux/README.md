# Shiwen Server for Linux

[简体中文](README.zh-CN.md)

Match the processor and Python version in the archive name. For example, aarch64-cp312 requires ARM64 and standard CPython 3.12. Use glibc 2.28 or later and a standard library with SQLite, JSON and SSL. SQLite with FTS5 is recommended. The launcher uses a versioned system interpreter such as python3.12. The application and its pinned core dependencies are bundled. No pip, Node.js, Codex, desktop client or model is needed.

Check the source and archive digest, then extract the archive into a fresh local directory as an unprivileged account. Enter the extracted server directory. Keep the tree intact. Store personal data, settings and backups outside it.

```sh
./shiwen --check-installation
./shiwen demo
```

The check verifies the file manifest and exercises loopback HTTP and HTTPS, two-device ingestion, the web app, wiki and review in temporary libraries. The demo starts a separate local sample. Open the printed URL on the same machine. If the default port is occupied, use `./shiwen demo --port 0` to select an available port. Stop with Ctrl+C. Keep private content out of the demo.

## Use a personal library

Choose a local directory accessible only to the service account and replace LIBRARY with a new file. Initialize once. Use only serve for later starts. Run a single instance per library.

```sh
./shiwen init --db LIBRARY
./shiwen serve --db LIBRARY
./shiwen backup --help
./shiwen gateway --help
```

The default listener accepts loopback connections. For other devices, configure a trusted HTTPS certificate, external hostname and initial setup code or use a local reverse proxy. See `docs/server.md` in the source tree. Keep the live database on the server's local disk. Devices connect through the service. Avoid network shares, synced directories and publicly readable locations.

Core functions work without a credential store. Set up a compatible credential store for the service account before using subscriptions, models that need keys or unattended encrypted backups. Offline vector models and optional inference libraries are separate. For these features use the wheel with the corresponding extras.

## Restart and offline operation

Run `./shiwen serve --db LIBRARY` in the foreground and keep that terminal session open. Quitting the desktop collector or browser leaves the server running. To stop it, press Ctrl+C and wait for the process to exit. After reboot, return to the application directory and repeat the original `serve` command with the same library and any TLS or model options. The archive does not register a system service.

The server continues local processing on conversations it already received. Queued rules, wiki updates, search and review can operate without a connected collector or remote model. New transfers and remote model requests require connectivity to the corresponding endpoint. An unconfirmed transfer that is still on a disconnected device may be missing from a server backup.

If the library is missing, check the local volume, the selected filename and the service account’s permissions. If it is busy, check for an existing server process. Keep the empty `.shiwen-lock` file and SQLite companion files in place. Do not use `init` as a recovery command.

## Back up and upgrade

Pause incoming changes and check for outstanding transfers. Replace ARCHIVE with an unused filename in a private directory and LIBRARY with the existing database path. Enter a passphrase at the hidden prompts and store it separately from the backup.

```sh
./shiwen backup --lang en --db LIBRARY create ARCHIVE
./shiwen backup --lang en verify ARCHIVE
```

Verification normally restores to memory. For a large library, use `verify ARCHIVE --scratch PRIVATE_DIR` with an existing private directory owned by the current user, mode 0700. This temporarily writes **unencrypted** data. Choose an encrypted local volume and check for leftover `.shiwen-verify-` directories after an interruption.

After verifying the backup, stop the old process. Extract the new program to a different directory, run its installation check and use `serve` on the original library. Check existing topics, review history and device access. Update collectors after the server and resume transfers. A migrated library can be incompatible with older programs.

For rollback, stop the service and use the previous program to restore its pre-upgrade archive to a new file. Keep the upgraded library intact.

```sh
./shiwen backup --lang en --db NEW_LIBRARY restore ARCHIVE
```

The restored copy excludes changes made after the backup. Set up a fresh login, renew source permissions and pair devices again.
