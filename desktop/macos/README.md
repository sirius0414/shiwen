# Shiwen for the macOS menu bar

[简体中文](README.zh-CN.md)

Open the built Shiwen.app and select its menu bar icon. The client connects to a running Shiwen server. Use “Open Shiwen in browser” to visit the library. The web app uses a separate sign-in session.

## Connect and authorize

1. On your trusted Shiwen site, open Data & Settings. Select sources for this Mac and generate a one-time pairing code.
2. In Desktop settings, enter the server address and pairing code. Use an HTTPS origin with a hostname and optional port. HTTP is allowed on loopback.
3. Select “Refresh connection” under “Sources on this Mac”. Select “Link folder” beside an authorized personal Codex project. Confirm the folder name, source and personal ownership. Side threads require separate access and a linked main project in the same folder.
4. Choose Sync now. Check “Last sync for automatic sources” and the number of pending batches. This time excludes regular Chat, Work and manual imports. Check coverage for each source on the web.

If no automatic source or date range is available, check the source permissions and dates on the web, then refresh the connection. If only snapshots are enabled, use the manual import steps below. A background check with no work leaves the sync time and any previous sync issue unchanged. A “Previous sync” notice after restarting refers to the last attempt.

Large projects can take several passes. “Current window” counts fully checked root conversations and batches acknowledged by the server for the unfinished period. A long first conversation can span several batches before the first root is complete. Choose “Continue sync” to pick up where you left off. With background sync enabled, Shiwen continues automatically. The sync time for automatic sources stays unchanged until the check finishes.

Shiwen rechecks access and source details before continuing. When resuming a side thread sync, it checks both the active and archived lists, then verifies the previously checked threads and completed turns. Changes to the thread structure or source details can restart the check.

Update the server before updating this client so the server can explicitly acknowledge checks for specific dates. If prompted to update the server, check its version and retry manually after the update. Pending batches stay on this Mac.

Background sync needs permission on this Mac and on the web. “Open Shiwen at login” controls the [system login item](https://developer.apple.com/documentation/servicemanagement/smappservice/mainapp) separately. If approval is pending, review it in System Settings.

Closing the browser or settings window leaves Shiwen running in the menu bar. Pausing stops the current local sync. Quitting stops the local client. The server can keep running independently. When you reopen Shiwen with background sync enabled, it checks for pending work.

## Import a personal snapshot

1. On the web, authorize a snapshot source for this Mac. Open Sources in Desktop settings and refresh the connection. Resume sync first if paused.
2. Choose “Preview snapshot” beside that source. Select one file containing only your own authorized conversations. Exclude organizational, shared or mixed data and files whose ownership is unclear. Shiwen checks permissions with your server. The file and redacted preview stay on your Mac.
   - A single JSON file can be up to 128 MiB.
   - A ZIP can be up to 2 GiB. Select it directly. The collector reads either `conversations.json` or a consecutive series of numbered parts starting at 0 or 1. The conversation files must be in the same folder and total at most 128 MiB uncompressed.
3. Review the title, excerpt, timestamps and any incomplete items. Select up to 100 conversations across pages. Nothing is selected by default. Confirm personal ownership and click “Import selected conversations”. Only the selected current branches are sent, subject to the source permissions.
4. Check the accepted, duplicate and skipped message counts. The preview expires in 30 minutes. Changed files and permissions require a new preview.

Snapshots do not update automatically or advance the sync time for automatic sources. If an import is interrupted, some messages may already have arrived. Review the records on the web and manually preview and import again. The server handles duplicates. Snapshot uploads never enter the background retry queue.

## Codex and project permissions

If Shiwen cannot find Codex, use “Choose executable” to select the official local binary named `codex`. The app checks the OpenAI signature and keeps a bookmark and file digest on this Mac. Reselect the binary after an update, or choose “Use automatic detection” to remove the selection. “Verify folder” checks the existing project and account again.

Before-answer lookup and review prompts have separate web and local permissions. Choose the features you want when linking a regular Codex project, or use “Enable” beside each feature later. Leaving an option unchecked keeps the previous choice. Configure and trust the local hook in Codex separately.

- Lookup sends the question to your server and may share relevant history with Codex.
- After the reminder time, the next eligible question can bring up a review list. Explicit ratings go to your server. Shiwen won’t start a Codex session to deliver a reminder.

Use “Disable” beside a feature to stop it for that project. Under “Local permissions”, you can disable either feature across this Mac even while offline. Disabling lookup or revoking device access stops future queries. Context already shared with Codex cannot be recalled.

When the server confirms that device access is invalid, background sync stops on this Mac. The client clears pending batches, previews and local lookup and review permissions. Pairing stays in place until you choose “Unpair this Mac”. Background sync stays off after restart. Use “Refresh connection” to check device access again. A network interruption alone does not disable background sync.

Unpairing clears link information and pending uploads on this Mac. Check outstanding work first and revoke the old device on the web. Previously uploaded data stays on the server.

## Controls and accessibility

Desktop settings supports English, Simplified Chinese and following the system language. The interface follows system appearance and accessibility preferences. It uses native [Liquid Glass](https://developer.apple.com/documentation/swiftui/applying-liquid-glass-to-custom-views) on supported systems and solid controls with reduced transparency, reduced motion or increased contrast.

| Shortcut | Action |
| --- | --- |
| ⌘ , | Open Desktop settings |
| ⌘ R | Refresh connection |
| ⇧ ⌘ S | Sync now or continue sync |
| ⇧ ⌘ P | Pause or resume |
| ⌘ O | Open Shiwen in the default browser |
| ⌘ W | Close settings |
| ⌘ Q | Quit Shiwen |

## Build and test

For a complete Apple silicon package with a pinned Python runtime and third-party notices, follow the [macOS build instructions](../../server/macos/BUILD.md). Its deployment target is macOS 13 or later.

Use macOS with Apple developer tools that include Swift 6. Run these commands from the repository root. Replace COLLECTOR_DIR with a clean distribution directory containing the matching shiwen-client executable and its dependencies for this architecture. The build copies the entire directory.

~~~sh
./desktop/macos/build.sh COLLECTOR_DIR
./desktop/macos/test.sh
./desktop/macos/test.sh --views
~~~

The output is build/macos/Shiwen.app. Pass an optional second directory argument to change the output location. The build also unpacks and strictly verifies Shiwen.zip in a temporary directory. If a sync service adds Finder metadata and breaks strict signature verification, unpack the archive outside the synced folder. The shell targets the host architecture and macOS 13 or later. Bundled dependencies may require a newer system. The build applies an ad-hoc signature for local development. Distribution requires separate signing and notarization.

Tests use temporary directories, synthetic sessions, a stand-in collector and in-memory system settings. The optional --views check renders the menu and settings offscreen in a graphical session. Tests leave the real application, browser, Keychain, login items and personal history untouched.

## Install, update and roll back

Run [install.py](install.py) from the repository root with Python 3.9 or later and the Apple command line tools. Quit Shiwen first. The installer uses the desktop app’s instance lock. It installs Shiwen.app in your user Applications folder, checks the package and its signatures, then exchanges the app bundles on the same volume. It keeps one previous version and leaves the device store, login items and Keychain alone. A changed signing identity may require system approval on the next launch.

For a release signed with Developer ID and notarized, obtain the expected SHA-256 and Developer ID team identifier from a trusted source. Set `EXPECTED_SHA256` and `TEAM_ID` before running the command. The app and bundled collector must be signed by the same team. If Gatekeeper refuses a download, stop and verify the release with the publisher.

~~~sh
python3 -IB desktop/macos/install.py --archive build/macos/Shiwen.zip --sha256 "$EXPECTED_SHA256" --team "$TEAM_ID"
~~~

Only for an ad-hoc package built locally from trusted sources, use `--local-build` in place of `--team "$TEAM_ID"`. A SHA-256 digest alone cannot authenticate a publisher. The installer refuses quarantined development archives and mixed signing identities. Only local mode accepts the collector’s exact four-link Python 3.14 framework layout. All other symbolic links are rejected. The installer does not launch the app. Open Shiwen in your Applications folder after installation.

To switch back, quit the client and run the next command using the same signing mode. This swaps the two app bundles. It does not rewind the server or local data.

~~~sh
python3 -IB desktop/macos/install.py --rollback --team "$TEAM_ID"
~~~

Run `python3 -IB -m unittest discover -s desktop/macos/Tests -p test_install.py` for a short check with synthetic apps and temporary home folders.
