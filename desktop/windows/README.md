# Shiwen for the Windows notification area

[简体中文](README.zh-CN.md)

Launch `Shiwen.Tray.exe` from the unpacked Windows bundle. Keep its `collector` folder alongside the executable. The desktop app connects to a running Shiwen server. It does not start or stop that server.

## Install a portable x64 bundle

Compare the ZIP's SHA-256 hash with a trusted copy of the published hash before opening it. A matching file list inside a ZIP checks for corruption and cannot authenticate its publisher. Extract the complete `Shiwen` directory to a new folder you control. The portable bundle includes .NET and Python. No administrator rights, system Python, or change to the system search path is needed for the tray.

For the portable bundle produced by `build.py`, open PowerShell in the extracted `Shiwen` directory and run the following check before pairing.

```powershell
$check = Start-Process -FilePath ".\Shiwen.Tray.exe" -ArgumentList "--check-installation" -Wait -PassThru
$check.ExitCode
```

Exit code 0 confirms the file manifest and a collector status request with an empty temporary profile. It does not enroll a device, launch the tray or change startup settings. If it fails, check that extraction finished and that security software permits the files. Use a fresh directory when updating.

## Connect a PC

1. In the web app, add this device in Data & Settings. Choose the allowed sources and permissions. Copy the one-time pairing code.
2. Open the tray settings and enter the server address and code. Use an HTTPS origin without a path, query, embedded credentials or fragment. Plain HTTP is restricted to the local loopback interface.
3. Choose **Check connection** to refresh access. To link Codex, select the intended personal source, choose its project folder and confirm the account and folder. Leave organization projects unlinked.
4. Choose **Sync now**. Check the last sync for automatic sources and the pending count. This time excludes Chat, Work and manual imports. Review coverage by source in the web app. A successful connection only confirms that the server responded.

If no source is enabled, grant access in the web app and choose **Check connection**. For side threads, grant access to the main Codex source for the same project. If there is no authorized time range yet, check the source start date. A background check with no work due leaves the previous sync time and any unresolved error in place.

When you reopen Shiwen, **Previous sync** describes an earlier problem. Checking the connection or importing a snapshot leaves that reminder in place. It clears after a successful sync.

### Import selected conversations from one ChatGPT export

1. Enable a **Snapshot** source for this PC on the web. In tray settings, check the connection, choose that source and select **Preview JSON or ZIP**. Resume sync first if it is paused. The **Sync now** button cannot import a snapshot.
2. Choose one local JSON file up to 128 MiB or a ZIP up to 2 GiB. Within a ZIP, Shiwen reads only `conversations.json` or the numbered parts of the same series. Their combined size after decompression must be at most 128 MiB. Confirm the export contains only your own personal conversations. Do not select organizational, mixed or third-party data. Shiwen checks permission online and prepares a redacted preview on this PC. The preview sends no file content or path to the server.
3. Review the titles, excerpts, dates and missing information. Use Space to select up to 100 conversations across pages of 20. Entries without a clear current branch or outside this source's scope are skipped.
4. Choose **Upload selection** and confirm the source and count. This sends only the selected current branches. A preview is valid for up to 30 minutes. A changed file or permission requires a new preview.

Esc cancels an operation in progress. Some messages may already have reached the server when a transfer stops. Check the counts and preview again to retry. The server skips duplicates. Shiwen never schedules this file for rereading or automatic retries. This import cannot establish complete chat history.

### Codex on this PC

If Windows cannot find Codex on your `PATH`, choose **Choose codex.exe**. Select a local file from a trusted official installation. Check the path and SHA-256 fingerprint in the confirmation dialog. This step does not verify the publisher. Shiwen protects the path and fingerprint for the current Windows user with [Windows Data Protection](https://learn.microsoft.com/en-us/dotnet/api/system.security.cryptography.dataprotectionscope?view=windowsdesktop-10.0). The selection is independent of pairing. After an update, select the new file again. A changed file blocks access until you confirm it or explicitly choose **Use PATH**.

Expand **Codex project permissions** for optional review reminders and library lookup. Each needs a separate grant from the server and your permission on this PC. Choose either when linking a personal project, or change it later on the linked source. Choosing a file or linking a folder alone grants neither permission.

Once the local hook is installed and trusted, a due reminder can appear on the first ordinary question in that personal project. Shiwen does not start a Codex session. You can turn off either permission for one project or disable it for all projects on this PC, including when offline. Turning off lookup or revoking this device stops future searches. Content already sent to Codex cannot be recalled.

### Sync and startup

**Allow background sync** applies to this PC while the desktop app runs. The server must also permit background collection. **Launch at Windows sign-in** is a separate, optional registration for the current user. Windows can disable it in Startup Apps. Neither setting is required for manual sync.

When you pause sync or turn off background sync, the tray records each request in a separate empty file in your local application data folder. It removes the corresponding marker after the collector confirms the change. If the app stops midway, the requested block stays in place on restart. Choose **Retry saving stop settings**. If a disconnect was interrupted, retry only stops sync and background access. Confirm **Disconnect** separately to complete it.

Sign-in sessions for the same Windows user share one tray lock. Quit the tray in other sessions before starting it here. Keep the lock and stop markers in `Shiwen\Tray` intact.

Large collections may take several passes. **Sync unfinished** shows the main conversations fully checked and the batches acknowledged across unfinished time windows. Long conversations can pause after a complete turn. A side-thread scan can also pause between child threads. It counts a main conversation only after checking all its child threads, including nested ones. A batch may record progress alone. Pending can reach zero before sync finishes, and the last complete sync time stays unchanged. Choose **Continue sync** to proceed manually. If the PC and server both allow background sync, leave the tray running to continue automatically.

Each pass aims to pause after about 120 seconds. Rechecking previous work or reaching a safe stopping point in a large conversation can take longer. The tray stops each manual or background sync after 30 minutes at most. You can pause sync or quit earlier. Each snapshot preview or upload has a separate 12-minute limit.

Click the tray icon for settings. Right-click it for sync, pause, resume, web access and quit. Closing settings with Escape leaves the tray app running. Quitting stops local collection. A later launch checks for pending work if background sync is authorized. In settings, Ctrl+R checks the connection, Ctrl+S starts manual sync and Ctrl+O opens the web app in the default browser. Use Tab and Shift+Tab to move between controls.

The language selector offers system language, Simplified Chinese and English. The window uses native controls, system scaling and the [Windows Forms system color mode](https://learn.microsoft.com/en-us/dotnet/api/system.windows.forms.application.setcolormode?view=windowsdesktop-10.0). Dark mode requires Windows 11. High contrast uses system colors. Supported Windows 11 versions can supply the [window frame material](https://learn.microsoft.com/en-us/windows/win32/api/dwmapi/ne-dwmapi-dwm_systembackdrop_type).

## Update on the same PC

Upgrade the server first, then update each PC so Shiwen can match a receipt to the date check you requested. If the collector asks for a server update, keep pending transfers on the original PC and retry manually after upgrading.

1. If possible, continue until **Sync unfinished** clears and pending reaches zero. Note any remaining transfers and pause sync. If you enabled launch at sign-in, turn it off in the old installation. Use **Quit** in the tray menu.
2. Keep the existing Windows account and its local device data. **Disconnect** removes local links and pending items. Avoid that command during an update.
3. Verify the new ZIP, unpack it into a fresh directory and run the installation check above. Start only the new copy. Check the server address, allowed sources and pending count before resuming.
4. If a Codex integration points to the old collector, update that registration before removing the old program. Re-enable launch at sign-in only if desired. An upgrade does not grant access to additional projects.

To recheck a specific date after updating, choose **Check a date again** for the source in **Data & Settings** on the web. Select a date in Beijing time and choose **Request catch-up**. Resume sync if paused. Choose **Sync now** or **Continue sync** on the PC, then look under **Capture status by device**. As long as access stays the same, the date stays in **Pending checks** until that device reports a complete check for this request. Uploading an older batch for the same period cannot complete the request.

For a different PC or Windows account, enroll a new device. Keep the old computer available until you have checked its pending transfers. Copying the device database alone cannot carry the key stored for the original account.

## Troubleshooting

- **Pending or offline** — check connectivity, then retry. Keep local state intact while messages await confirmation.
- **Source unavailable** — check access and source coverage on the web. Selecting a folder only links local Codex projects. It cannot grant access to other chats.
- **Permissions changed** — refresh the source list before trying again.
- **Windows could not save stop settings** — the current tray blocks the affected mode. Check free space and folder permissions and retry before quitting. If the setting remains unsaved, earlier settings may return on restart. To block uploads, disable the source or revoke the device on the web.
- **Device access denied** — when the server rejects this pairing, Shiwen turns off background sync on this PC. The pairing stays on this PC until you choose **Disconnect**. To pair again, create a new device code in the web app.
- **Changing servers** — finish pending sync first. Disconnecting clears local bindings and pending items after confirmation. Revoke the old device separately in the web app. Turn off launch at sign-in before moving or deleting the old installation.

## Build and test

Run the following commands from the repository root. The portable x64 builder requires Python 3.11+, [uv](https://docs.astral.sh/uv/), the [.NET 10 SDK](https://dotnet.microsoft.com/en-us/download/dotnet/10.0) and [Zig](https://ziglang.org/download/). The reference toolchain uses uv 0.9.27, SDK 10.0.405 and Zig 0.15.2. Use new output paths.

```sh
python desktop/windows/build.py build --output build/windows-x64 --zip build/shiwen-win-x64.zip
python desktop/windows/build.py verify build/windows-x64
```

The builder checks the SHA-256 of the official [CPython 3.14.11 embedded distribution](https://www.python.org/downloads/release/python-31411/), installs only hash-locked Windows wheels for the collector, builds a native launcher and packages a self-contained tray. The launcher uses an [isolated import path](https://docs.python.org/3.14/library/sys_path_init.html#pth-files) and the bundled interpreter. On Windows, the build also starts isolated status and MCP initialization checks. To rerun those checks from the checkout, add `--smoke` to the verify command. Cross-builds check structure, hashes and target architecture only.

To repeat the build offline, prepopulate the uv cache for the same versions and add `--offline --python-zip PYTHON_ZIP --nuget-source PACKAGES` with the official embedded archive and a local .NET package feed.

To build the tray separately and run the controller tests, use the following commands.

```sh
dotnet build desktop/windows/Shiwen.Tray.csproj -c Release -r win-x64
dotnet run --project desktop/windows/tests/Shiwen.Tray.Tests.csproj -c Release
```

The test executable uses synthetic responses, in-memory preferences and its own child process. It does not launch the client, open a browser or alter Windows settings. [Windows targeting](https://learn.microsoft.com/en-us/dotnet/core/tools/sdk-errors/netsdk1100) allows cross-compilation. Run the tray and its system integrations on Windows.

To publish with a separately built Windows collector, supply a clean distribution containing `shiwen-client.exe` and all dependencies. Pass its full directory path as `COLLECTOR_DIR`. All files in that directory are copied into the package. This separate flow omits the portable file manifest.

```sh
dotnet publish desktop/windows/Shiwen.Tray.csproj -c Release -r win-x64 --self-contained true -p:CollectorDir=COLLECTOR_DIR
```

An Arm64 tray can be built with `win-arm64`. A native Arm64 package also requires a compatible collector distribution. The portable builder targets x64. A build of the tray alone cannot collect data. The tray invokes only the bundled collector with the fixed argument `desktop`. It exchanges a single UTF-8 JSON request and response over redirected streams and uses a [Windows job object](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects) to manage the child process tree.
