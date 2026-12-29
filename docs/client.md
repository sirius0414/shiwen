# Desktop collection and practice

English · [简体中文](client.zh-CN.md)

Each computer pairs independently with your Shiwen server. Use the macOS menu bar or the Windows notification area for local controls. The browser opens the web app on your server. You can close the browser and the settings window while the client runs. Quitting the client stops that computer's scheduled collection.

## Connect a computer

1. In **Data & Settings** on the web, create an individual personal scope. Choose its source, earliest date and text retention. Use non-sensitive aliases for the account, workspace and project. Give corresponding scopes the same aliases across your computers.
2. Add a device with only the scopes and permissions it needs. Enter the server origin and paste the one-time code in the desktop client. The code expires in ten minutes. Use HTTPS. HTTP works only on loopback. Omit paths, credentials, query strings and fragments.
3. Refresh the list. For a Codex scope, select the exact local project folder and confirm exclusive personal use. Check your active Codex account and workspace first. The client verifies local account metadata and binds the folder on this computer. Background collection, lookup and review reminders each require a separate choice.
4. Run a manual sync and inspect coverage in the web app. Enable background access separately on the computer and server if desired. Login startup is another independent switch in the desktop app.

The desktop app needs an unlocked keychain on macOS or Credential Manager on Windows. The local SQLite file stores encrypted connection details, folder bindings and pending batches. The system credential store holds the encryption key. Local health information includes flags, timestamps and a pending count. Keep this state private, outside shared and synchronized folders. Use a separate pairing for each machine.

## What each source can supply

| Source | Behavior |
| --- | --- |
| Local Codex | Uses a compatible installed [Codex App Server](https://learn.chatgpt.com/docs/app-server) for the authorized personal project. The selected directory does not include its subdirectories. Listing threads can expose first-message previews locally. The collector never uploads listing previews as conversation text. Do not bind a directory used by another person, a team or an organization. |
| Codex side conversations | Bind the main Codex scope for that same personal account, workspace, project and directory first. A side scope has its own grant. Excluding a parent also prevents collecting its side conversations. |
| Chat and Work | No automatic history reader is available in this client. A conversation appearing on a different device does not confirm that Shiwen received it. Check for an unsupported source in coverage. |
| Snapshot | A manually selected personal JSON or ZIP file. A snapshot does not advance live sync coverage. |

Check the permissions for your account and deployment before collecting. The client skips unknown identities and records gaps when a source, permission or necessary field is missing. A supported Codex CLI must be available to the collector. When troubleshooting, check the installed CLI, selected account, project and scope in that order.

For an explicit CLI selection, set both `SHIWEN_CODEX_BIN` to the trusted executable's absolute path and `SHIWEN_CODEX_SHA256` to its lowercase SHA-256 digest in the private launch environment. Check the publisher and refresh the digest after an upgrade. With neither variable set the collector uses PATH. A desktop app's selection only applies to its own child processes.

## Terminal commands

Use the installed `shiwen-client` executable. In a source checkout, run `uv sync --extra client` and use `uv run --extra client python -m shiwen.client` in place of `shiwen-client` for manual commands. The `client` extra includes the MCP SDK. Put global options such as `--lang en` or `--lang zh-CN` before the command. `--state DIR` selects a separate private device directory.

Replace all placeholders locally. The example domain is intentionally invalid. Enter the pairing code at the hidden prompt. A trusted launcher can pass the code through standard input with `--code-stdin`. Never put it in command arguments, shell history or a project file.

```sh
shiwen-client --lang en --help
shiwen-client pair --server https://library.invalid
shiwen-client status
shiwen-client bind --scope SCOPE_ID --project PROJECT_DIR --personal
shiwen-client sync --scope SCOPE_ID
shiwen-client sync --scope SCOPE_ID --day YYYY-MM-DD
shiwen-client pause
shiwen-client resume
```

A day uses Beijing time. The server sets the schedule and missing intervals. A local pause leaves other devices alone. After an interruption, the collector verifies access again before replaying a pending batch. If the service is unreachable, the client cannot obtain a fresh grant and defers new reads. The next run can check missing intervals.

Desktop sync and `run` usually spend about two minutes on new work. Long conversations, including forks and side threads, can pause at the end of a turn. Side collection can also pause between attached conversations. Large conversations and checks on restart can take longer. If both the device and server allow background sync, the collector continues after about 30 seconds. Otherwise, select Sync again. The terminal command `sync` runs to completion. After an interruption, run it again with the same scope and date. If authorization requires a server update, Shiwen keeps queued uploads and stops that request.

Progress shows acknowledged batches and fully checked root conversations for unfinished intervals. A batch can deliver part of a conversation or just confirm a checkpoint. During side collection, the counter advances by one root only after checking its attached conversations, including nested ones. A missing page keeps the interval incomplete even if later conversations arrive. The full sync time advances only after a complete check.

On receipt, Shiwen updates the encrypted checkpoint and removes the pending batch in one local transaction. Resuming checks the original interval, device, account, project, grants, exclusions and current index. It checks parent links and turn metadata before skipping previously acknowledged text. For ordinary collection with more than 256 roots, Shiwen can use the index for fully checked independent roots with no gaps. Side collection always rechecks both the active and archived lists, even for previously empty roots. Rebuilding the tree and checking a long prefix can take several minutes. An unusually large index or a single very slow turn can still exceed the desktop time limit.

Changed grants or records require fresh checks. Codex provides no reliable content digest, so edits that leave the checked metadata unchanged may first appear on the next independent scan of that interval. On the next plan request, checkpoints expire after 24 hours of inactivity or seven days from the start. Snapshots never resume automatically.

When several sources are enabled, the collector rotates which one goes first. After an interruption it finishes the original interval and checks the newly added part of an overlapping plan. If that second check also spans several runs, later arrivals wait for the next scheduled check. Use the confirmed completion time to see how far collection has progressed.

Each device must complete its own date check requested on the web. An older offline upload, another device’s receipt or a partial result leaves the request open. Upgrade the server first, then each desktop client. Older clients continue routine collection and need an update to receive and complete these requests.

Codex checks today and the three preceding days, plus any missing periods. Once per Beijing day, an authorized device can also check one older period. It alternates between the previous two weeks outside that window and blocks of up to 90 days, moving backwards to the earliest allowed date. The rotation advances on a complete receipt. Use a manual date check for urgent changes. Side collection needs matching main and side grants on the same device. New reads begin at the later of their start times and respect both exclusion lists.

Shiwen rejects missing or sensitive conversation and message identifiers to keep unrelated records separate. An older pending batch that fails the current checks reports only an unreadable interval. Check the source and run a manual sync for that day. For snapshots, review the skipped items and preview the original file again.

For a foreground terminal session, run `shiwen-client background --enable` followed by `shiwen-client run`. Stop it with Ctrl+C. `run --once` checks one scheduling cycle. `background --disable` withdraws local permission. Use one scheduler per device.

### Preview and import a snapshot locally

1. Create a snapshot scope in the web app and grant sync permission for that scope to this computer. Check the earliest date, retention and model permissions.
2. Select a ZIP from a [personal ChatGPT export](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data) or a single conversation JSON file. The client previews [numbered files](https://help.openai.com/en/articles/9106926-transfer-exported-conversations-between-chatgpt-accounts) together without extracting the ZIP. Only select an authorized personal file. Exclude mixed accounts, shared material and organization data.
3. Choose the snapshot scope and file from the menu bar or notification area. Confirm personal ownership before previewing. Preview contacts the server to verify permission. The file and preview stay local. Review redacted titles, first-question excerpts, message counts, dates and any incomplete or undated items. The preview is a sample. Full-text retention sends all eligible redacted text from the selected current paths. Remove any sensitive material from a private copy before selecting it.
4. Browse 20 conversations per page and select 1–100 displayed conversations across pages. Confirm the file and current paths before importing. Check the message counts and open the web app to see what arrived.

Conversations appear newest first, based on the latest eligible dated message on each current path. Ties within a second keep file order. Conversations with no dated messages appear last. The excerpt still shows the first question. Check the end time and message count to find recent follow-ups.

The first preview fixes the time range. Messages dated at or after the second the preview began are excluded. If recent messages are missing, check the device and server clocks, then preview, select and confirm again later. Choose a newer personal export if the messages are missing from the file itself.

If the client cannot establish personal ownership of a node, it stops before that node and skips its descendants. Check the incomplete flag and message count. The preview can omit the title if another branch has unclear ownership. A follow-up can draw on a previous exchange only through a verifiable reply on the selected path. Times alone never link separate branches. Preview, select and confirm again after changes to the file or grant.

The same flow works in the terminal. Replace the confirmation value, revision and conversation selector with the values from the first command. For additional pages, use the second command with offsets increasing by 20. Repeat `--thread` in the last command for additional selections. Use a private terminal and keep the preview and confirmation to yourself.

```sh
shiwen-client preview --scope SNAPSHOT_SCOPE_ID --file SELECTED.zip --personal
shiwen-client preview --scope SNAPSHOT_SCOPE_ID --file SELECTED.zip --personal --confirmation VALUE --offset 20
shiwen-client snapshot --scope SNAPSHOT_SCOPE_ID --file SELECTED.zip --personal --confirmation VALUE --revision N --current-branch --thread THREAD_ID
```

A confirmation is valid for 30 minutes and one submission on the same device, file and grant. A new preview for the same scope supersedes it. Preview again after any file or access changes. An interrupted submission may have delivered some messages. Snapshots have no automatic reread or replay. Preview and submit again to retry. The server deduplicates repeated messages. Snapshots never count toward live sync coverage.

For existing scripts, `shiwen-client snapshot --scope SNAPSHOT_SCOPE_ID --file SELECTED.json --personal` directly imports every eligible conversation in the file. Reserve it for a file that has already been isolated and checked in full.

ZIP files require preview and selection. Whole-archive submission is disabled. To use a single JSON file, replace `SELECTED.zip` with `SELECTED.json` in all three commands. The client reads the directory and matching conversation JSON locally without extracting attachments. Use a regular unencrypted ZIP with stored or Deflate compression. In the archive root or a single top-level folder, keep either `conversations.json` or a contiguous series starting at 0 or 1 (for example, `conversations-000.json` and `conversations-001.json`). Do not mix both layouts. Repeated conversation IDs are skipped.

The ZIP limit is 2 GiB, with at most 20,000 entries and an 8 MiB central directory. A single JSON file or all matching files combined can contain up to 128 MiB of uncompressed data. Use one conversation object or a list of objects with IDs and a `mapping` message tree. Parent links from `current_node` determine the active path. Without a cursor only a single unambiguous path qualifies. For competing paths, cycles, broken parents or duplicate identifiers, choose an original export with a valid current path. HTML, attachment contents, tool output and non-conversation entries are excluded. Some multimodal messages provide only a text excerpt.

## Enable lookup or practice in a private Codex project

**Lookup can share current queries and selected historical details with your server and Codex.** Turning it off or revoking a device stops future searches. It cannot recall context already shared with Codex, including context that may remain in a conversation. Pausing collection and quitting the tray app do not disable separately installed Codex hooks or MCP processes.

Choose each feature separately. Grant access on the web, then opt in locally for the regular Codex project using the menu bar, notification area or terminal.

| Feature | Web settings | Local option |
| --- | --- | --- |
| Lookup before an answer and read-only search | Enable lookup for the source and grant the device `lookup` | `--allow-lookup` |
| Receive and reply to practice items in this conversation | Grant the device `review`, turn on reminders and set a time in Beijing time | `--allow-review` |

These are separate examples. When rebinding, omitted options keep their previous values. You can select both in the same command. After granting access, configure the hooks and review them in Codex.

```sh
shiwen-client bind --scope SCOPE_ID --project PROJECT_DIR --personal --allow-lookup
shiwen-client bind --scope SCOPE_ID --project PROJECT_DIR --personal --allow-review
```

### Register a new project

For the default device profile and a project without a `.codex` directory, use the installed `shiwen-client` on a trusted PATH. Check that Codex will use that same executable. Never trust a project-local command override.

```sh
shiwen-client integrate --scope SCOPE_ID --project PROJECT_DIR --confirm
```

This creates a private `.codex` directory containing `hooks.json` and an ignore file. With lookup enabled, it also registers MCP in `config.toml`. The commands use `--bound` to select the exact registered folder from encrypted local state. The files contain no credentials, scope IDs or machine paths. The command refuses existing settings. In a Git worktree it checks that the files are untracked and ignored. Review both hooks in Codex before trusting them. Open a new session after making changes.

To undo registration, run `shiwen-client integrate --scope SCOPE_ID --project PROJECT_DIR --remove --confirm` before unpairing. Changed or additional files require manual review. To withdraw local permissions too, run `stop-lookup` or `stop-review` separately.

### Configure an existing project manually

The following snippets belong only in trusted, private configuration. Use a trusted executable from the same installation each time. Adjust its command to your installation if needed. Do not add credentials. Review the commands, their executable locations and their scope before trusting them.

#### Shared hooks for lookup and practice

Merge these entries into a trusted project's `hooks.json` in its `.codex` directory. Use the [Codex hook review](https://learn.chatgpt.com/docs/hooks) to inspect and trust each definition. Keep both synchronous. Avoid duplicate declarations.

```json
{
  "hooks": {
    "SessionStart": [
      {"matcher": "startup", "hooks": [
        {"type": "command", "command": "shiwen-client hook --scope SCOPE_ID", "timeout": 3}
      ]}
    ],
    "UserPromptSubmit": [
      {"hooks": [
        {"type": "command", "command": "shiwen-client hook --scope SCOPE_ID", "timeout": 3}
      ]}
    ]
  }
}
```

The startup hook can authorize a single check of a new, unindexed session within two minutes. The prompt hook checks the account, project, session metadata, exclusions and permissions for each feature. It skips prompts longer than 512 characters, detected sensitive input, unknown origins, unsupported side sessions, and timeouts. A permitted lookup sends the current short prompt, scope, revision, session and turn identifiers, and output language. A match may add a short historical note to the host's context and a notice to its event stream. The host controls what appears onscreen.

#### Search on demand

Merge this into the project's trusted `.codex/config.toml`. Check the [MCP setup guide](https://learn.chatgpt.com/docs/extend/mcp) for your host. The process must run in the exact bound directory.

```toml
[mcp_servers.shiwen]
command = "shiwen-client"
args = ["mcp", "--scope", "SCOPE_ID"]
```

The only tool is `shiwen_search`. It accepts a short query and returns up to five matching questions with origin information. It needs the host-supplied `_meta.threadId`. The optional `--session-id ID` additionally pins the expected thread. MCP does not grant access to upstream chat history or write review grades.

Run `shiwen-client stop-lookup --scope SCOPE_ID` to stop lookup locally, even while offline. You can remove the MCP registration. Keep the shared hooks if you still want practice reminders. You can withdraw lookup permission in the web app too.

## Reply to a practice item

### Reply in Codex

After the reminder time, the next eligible prompt in a verified personal conversation can claim the list. Nothing appears when no items qualify. The server issues at most one list per day, limited to this authorized project. Other devices can still open **Today** on the web. Shiwen cannot wake an idle conversation or start a new one.

The [Codex prompt hook](https://learn.chatgpt.com/docs/hooks#userpromptsubmit) presents the list in the host event stream with answers hidden. With only practice enabled, the Shiwen server receives the scope, revision and session identifier. The ordinary prompt stays out of the practice request. Shiwen keeps practice content out of model context. Use a private environment. The host may record events and controls how they appear.

Reply in the conversation that received the list, on the same day. Replace `ITEM_ID` with the 32-character ID shared with the web app. Send one line at a time. Use the exact spacing and action names shown.

```text
Shiwen ITEM_ID show
Shiwen ITEM_ID hint
Shiwen ITEM_ID hint2
Shiwen ITEM_ID reveal
Shiwen ITEM_ID skip
Shiwen ITEM_ID resume
Shiwen ITEM_ID assisted
```

The first six actions leave the item ungraded. Use `hint2` for a second cue when offered. Opening either hint counts as assistance. Revealing the answer also shows any available equivalent wording. Self-assess with `independent`, `assisted` or `miss`. The first valid reply acknowledges delivery. Conflicting grades and independent recall after a hint require a second decision. Check your saved record and send the proposed correction, such as `Shiwen ITEM_ID confirm VERSION miss`, only if intended. The action and version must match. Free text never determines a grade.

The hook asks the host to block review commands from starting a model turn. Feedback can appear as a blocked operation in hook events. Use the web app or terminal if hooks are disabled, time out or do not appear in your host. Check **Today** before retrying an unconfirmed save. Run `shiwen-client stop-review --scope SCOPE_ID` to disable reminders and replies locally, even offline. Withdrawal cannot recall content already displayed.

### Use the terminal

Use a device with the `review` permission. `today` shows the same item IDs as the web app and keeps answers hidden. Use the displayed version in the command.

```sh
shiwen-client today
shiwen-client review --id ITEM_ID --version N --action hint
shiwen-client review --id ITEM_ID --version N --action hint2
shiwen-client review --id ITEM_ID --version N --action reveal
shiwen-client review --id ITEM_ID --version N --action assisted
```

Use `hint` for the first cue and `hint2` for the second when available. Neither hints nor `reveal`, `skip` or `resume` grade an item. Use `independent`, `assisted` or `miss` only for your explicit self-assessment. On conflicting grades, review the saved result and version first. Append `--confirm` with the latest version only if you intend to correct it. After a lost connection, recheck `today` before retrying.

For a trusted delivery integration, `today --claim` requests one reminder when enabled and due. Empty output means there is nothing to send. Only after actual delivery, run `shiwen-client delivered --day YYYY-MM-DD` for the day shown in the list. These commands do not install a scheduler or send external messages.

## Disconnect or move

If the server explicitly rejects this device’s credentials, Shiwen turns off local background sync and clears pending uploads, snapshot previews and local lookup and practice grants. It keeps the pairing and project bindings so you can remove project integrations and unpair. A temporary outage, a locked credential store or a denial for one source leaves the device’s background setting unchanged.

Check pending batches before disconnecting. `shiwen-client unpair --confirm` removes local bindings, connection details and pending data. Revoke the device separately in **Data & Settings**. After a [library restore](backup.md), review scopes and exclusions, obtain a new pairing code, and rebind each authorized project.
