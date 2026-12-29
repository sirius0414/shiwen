# Shiwen Server for Windows x64

[简体中文](README.zh-CN.md)

## Start a temporary sample

Check the ZIP’s SHA-256 against a trusted copy before opening it. Extract the complete `Shiwen-Server` directory to a new, private folder. Keep the executable and its runtime together. No system Python, administrator rights, tray app or Windows service registration is needed.

In PowerShell, open the extracted directory and run the following commands.

```powershell
.\shiwen.exe --check-installation
.\shiwen.exe demo
```

The first command checks the file manifest, runs a loopback sample and exercises a temporary library over HTTPS with a short-lived certificate and synthetic records. Exit code 0 means those checks passed. An internal manifest checks integrity and cannot identify a publisher. Keep personal files outside the installation directory.

The second command starts a temporary sample. Open the address it prints in a browser. If the default port is busy, run `.\shiwen.exe demo --port 0` to select a free port. Press Ctrl+C to stop the foreground server. The sample is discarded on shutdown.

## Use a personal library

Keep the database in a separate private directory on reliable, writable storage. The following example creates a sibling directory. Choose an unused location and run `init` only once.

```powershell
New-Item -ItemType Directory -Path ..\ShiwenData
.\shiwen.exe init --db ..\ShiwenData\library.sqlite3
.\shiwen.exe serve --db ..\ShiwenData\library.sqlite3
```

Open the printed address to complete setup. The server listens on loopback by default. Restart with `serve` and the same file. A missing file stops startup. Run only one server against a library. Before moving or upgrading, create and verify an encrypted backup, stop the old process, then extract the new version into a separate directory.

Use `serve --help` for TLS, reverse proxy and model configuration. Remote access requires HTTPS and an expected public host. Do not expose a database file or a plain HTTP listener to other devices. Device enrollment is separate. The server package does not collect local conversations.

```powershell
.\shiwen.exe serve --help
.\shiwen.exe backup --lang en --help
.\shiwen.exe gateway --help
```

The commands correspond to `python -m shiwen`, `python -m shiwen.backup` and `python -m shiwen.gateway`. Enter secrets only at hidden prompts. The portable package includes the default server dependencies. For optional NumPy acceleration or the local ONNX encoder, use a separate installation of the wheel with the corresponding extras.

### Restart and offline operation

Keep the PowerShell session open while serving. Closing the browser or quitting a collector leaves the foreground server running. To stop it, press Ctrl+C and wait for the process to exit. After a reboot, return to the program directory and run only the same `serve` command, including any TLS or model settings. The portable app does not register itself to start at sign-in.

The server can process queued local rules for conversations already received, rebuild its wiki and serve searches or reviews without a collector. Remote model calls and new transfers still require connectivity to the respective endpoint. A pending transfer on a disconnected PC is not yet part of the server’s backup.

If startup fails, check that the correct local volume is available and the account can write to the library directory. Check whether another process already serves the file or uses the port. Leave SQLite companion files and the empty `.shiwen-lock` file in place. Do not run `init` again to fix an inaccessible library.

## Back up and rehearse recovery

Stop writes before a migration. From the program directory, create an encrypted copy in the private data directory and rehearse recovery. Choose a new archive name for each backup and keep its passphrase separately.

```powershell
.\shiwen.exe backup --lang en --db ..\ShiwenData\library.sqlite3 create ..\ShiwenData\copy.swb
.\shiwen.exe backup --lang en verify ..\ShiwenData\copy.swb
```

By default, verification restores to memory. For a large library, append `--scratch PRIVATE_DIR` to the verify command. Use an existing private directory on an encrypted local disk. Check its Windows security permissions first. This option writes temporary **unencrypted** data. After an interruption, check for leftover `.shiwen-verify-` directories.

To recover, stop the server and use a new destination file. Leave the empty `.shiwen-lock` companion file in place. The restored library requires a new login, renewed source permissions and fresh device pairing.

```powershell
.\shiwen.exe backup --lang en --db ..\ShiwenData\restored.sqlite3 restore ..\ShiwenData\copy.swb
```

For an upgrade, pause new transfers and record any outstanding items. Stop the old server after checking the backup. Run the new version’s installation check in its own directory, then serve the original library. Verify existing topics, review history and device access. Update collectors after the server and resume transfers. If you must return to the previous version, restore its pre-upgrade backup into a new file with the previous program. Keep the upgraded library intact. Changes made after the backup are absent from that restored copy.

## Build from source

Use Python 3.11+, [uv](https://docs.astral.sh/uv/concepts/projects/sync/) and [Zig](https://ziglang.org/download/). The reference toolchain uses uv 0.9.27 and Zig 0.15.2. From the repository root, supply a trusted release wheel built for the same checkout. Replace `WHEEL` with its path and `SHA256` with its digest. Use new output paths.

```sh
python server/windows/build.py build --wheel WHEEL --wheel-sha256 SHA256 --output build/server/windows-x64 --zip build/server/shiwen-server-windows-x64.zip
python server/windows/build.py verify build/server/windows-x64
```

The builder checks the wheel records, takes the server code, SQL and compiled web assets from the wheel, verifies the [official CPython 3.14.11 embedded archive](https://www.python.org/downloads/release/python-31411/) and installs the hash-locked Windows wheels. The native launcher uses a fixed [isolated search path](https://docs.python.org/3.14/library/sys_path_init.html#pth-files). For offline builds, first cache the matching dependencies, then add `--offline --python-zip PYTHON_ZIP` with the official embedded archive.

Cross-builds check the contents, executable architecture, hashes and static web references. Native Windows builds also run the installation check. On Windows, add `--smoke` to the verify command to repeat that test.
