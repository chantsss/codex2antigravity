# Using session-migrate on a Mac

Choose the surface where you want to continue the Codex session.

| Destination | What the user receives | Local validation |
| --- | --- | --- |
| Antigravity CLI | A native session ID, historical user and assistant turns and supported tool calls/results. New turns append to the imported conversation. | Google arm64 builds 1.4.12 and 1.5.19 |
| Desktop history | Original user and assistant text appears in a native chat. Subsequent turns append to that chat. | Desktop 2.36.0 on Apple silicon, including a cold restart and a model follow-up |
| Desktop attachment | A local Markdown transcript and an optional editable draft pointing to it. | Desktop 2.36.0 on Apple silicon |

## Desktop picker

Install the local plugin from this checkout with
`./scripts/install-antigravity-plugin.sh`. It uses the installed `agy` installer;
set `AGY_BIN` to an existing binary or use `--download-cli` to fetch the pinned
Google build. A local Python 3.11+ runtime is required. The installed plugin
includes the importer and runs independently of the checkout.

1. Open **Plugins → 导入 Codex 会话** in the sidebar, or open the same picker
   from a chat's **Toggle Side Panel → Overview → Plugins**.
2. Select a Codex chat and click **导入**. The title and location are prefilled.
   The picker uses the most specific registered local project containing the
   source folder. Ambiguous or unmatched folders default to **Outside of Project**.
   You can change the title or destination before importing.
3. Press **⌘K** and search for the imported title to open the conversation.
   The sidebar can take until the first open to show the new entry. Importing an unchanged snapshot
   again with the same title and destination reuses its history entry, including
   follow-up turns.

To bring over a whole local project, select **项目**, choose the Codex project,
review the chat and archive counts, and click **导入项目并刷新侧栏**. Each chat gets an
individual history entry, including chats archived in Codex, which arrive as
ordinary Desktop chats. The picker uses local project assignments and can
group older chats by working directory. It reuses a unique Desktop project
with exactly the same folders, or creates a project with the source name.
The new project links the original directories that still exist on this Mac.
The preview identifies unavailable directories and lets you choose a different
destination. The folders remain in place.

Save any drafts and let active tasks finish before starting. When entries are
missing from Desktop's native sidebar index, the picker normally quits Desktop,
adds those entries while the app is closed, and reopens it. Expand the project
to see its chats. When all entries are already indexed, Desktop stays open.
To repair a project imported with picker 0.3.0, select the same project again
and use the new button. The importer reuses existing conversations.

The batch can continue after the panel closes. Reopen **项目** to check its
result or retry failed members. A fresh preview includes chats added since
the previous selection. Reimporting unchanged chats with the same titles
and destination leaves later Desktop replies intact. Changed Codex text
produces a separate snapshot. If a project imported with picker 0.2 has since
changed folders and Desktop has removed its original folder metadata from both
the chat and its summary, the importer reports that it cannot verify the old
entry. It preserves that history. New imports tolerate folder changes.

The picker reads local Codex histories from active and archived storage. For
paginated chats it follows continuations and forks back to the exact parent
segment and cut recorded by Codex. The preview includes inherited messages up
to that cut and subsequent messages on the selected branch. It can stream up
to 1 GiB of native history to build the text snapshot. The desktop picker uses
the [MCP Apps API](https://antigravity.google/docs/mcp-apps/) for both entrypoints.

On Desktop 2.36.0, a single click in the global picker imported a synthetic
chat while the app stayed open. Native history search found its title, and a
follow-up recovered the random code from the imported assistant reply. The
original messages, new exchange and chosen title persisted under the same ID.
On the same Desktop version, a project import created a native project with two
distinct chats, including one archived at the source. Both opened with all four
original messages. A blind follow-up returned the word from the imported
assistant turn. Reimporting the project reported two existing chats and zero
new entries. After a third Codex chat was added, the next import created one
entry and reused both others. Searching the project name found all three
before the new chat's first open. In picker 0.3.0 this exercise omitted the
initial sidebar check. Title search could open an imported chat even when the
project itself appeared empty. The sidebar and search use separate indexes.
For picker 0.3.1, the live regression started with an expanded project showing
zero entries and three existing conversation databases. The revised project
import reopened Desktop once. Its sidebar then displayed the three matching
native conversation links before any search or chat open. The imported user
and assistant text still matched all three source histories. A second import
reported all three as existing and kept the same Desktop process running.

## Manual Desktop history import from the CLI

1. In the standalone Antigravity Desktop app, create a **new disposable chat** in
   the project you want. Send a unique placeholder such as `Migration slot 834701; reply READY`
   and wait for its reply. Choose the title you want to keep. Copy the conversation
   ID from the desktop conversation link. Quit the app.
2. Set the paths and preview. Replace `DESKTOP_UUID` with the ID of the disposable chat.

   ```bash
   slot="$HOME/.gemini/antigravity/conversations/DESKTOP_UUID.db"
   marker='Migration slot 834701; reply READY'
   smigrate desktop-import /path/to/rollout.jsonl --slot "$slot" --placeholder "$marker"
   ```

3. Apply and keep the backup outside the desktop store. The original slot must
   contain exactly one user message that matches the marker.

   ```bash
   smigrate desktop-import /path/to/rollout.jsonl --slot "$slot" --placeholder "$marker" \
     --apply --backup "$PWD/disposable-chat-before-import.db"
   ```

4. Reopen the app, click the chat title in history and send a follow-up. The chat
   keeps its existing Desktop ID, title and project. The import handles user and
   assistant text. Tools, files and private reasoning are excluded.

Use a complete source rollout. If Codex rolled the thread into a continuation
file with `history_base`, the converter requires a consolidated snapshot. A
continuation can branch before the end of its parent. Concatenating the two
whole files can include abandoned turns. For the local multi-segment trial,
the snapshot used the parent byte and ordinal boundaries recorded by Codex.

The approach follows the community [conversation transplanter](https://github.com/Jabir-A-H/antigravity-move-chat-to-projects):
preserve the desktop session identity and project metadata, then replace its steps.
For Codex text, the writer also fills the separate desktop display fields for
the user and assistant. In a real 2.36.0 cold-start test, the desktop history
list opened the chat, both imported turns were visible, and the model correctly
recalled a random phrase present only in the prior assistant reply. The original
two messages and both continuation messages persisted under the same ID.

## Desktop attachment

1. Open the intended project in Antigravity and start with an empty conversation editor. Desktop 2.36.0 can append incoming links to an existing unsent draft. Export the source rollout into a new file in that project.

   ```bash
   smigrate desktop-handoff /path/to/rollout.jsonl --output "$PWD/handoff.md" --open
   ```

2. Review the transcript. In the draft, use `@` to select the file from the project and send when ready. Opening the draft references a path. It does not automatically attach the file, select the workspace or populate old turns in the desktop history.

Omit `--open` to write only the file. The exporter preserves the order of text
events the source adapter identifies as user or assistant messages. It omits
tool events, reasoning, system-role events and media attachments. Older
transcript formats can store injected context under a user role. Review the
file before sharing it or committing nearby project files. On macOS the file
is created with mode 0600 and an existing destination is never overwritten.
The draft URL contains the local path and a short instruction.

Google documents its prompt link and project attachments in the
[getting started guide](https://antigravity.google/docs/getting-started/) and
[file mentions guide](https://antigravity.google/docs/at-mentions/).

## Terminal

Use an exact supported Apple silicon `agy` build. From the workspace where
you want to resume, close any running terminal client using its store, then run:

```bash
smigrate transfer SOURCE_UUID --from codex --to antigravity --cwd "$PWD" --dry-run
smigrate transfer SOURCE_UUID --from codex --to antigravity --cwd "$PWD"
agy --conversation=TARGET_UUID
```

The second command prints the new target UUID. If your binary is outside the
search path, add `--target-cli /absolute/path/to/agy` to both transfers. Use
`import /path/to/rollout.jsonl` in place of `transfer SOURCE_UUID --from codex`
when you have the source file. For standalone conversion with a 1.5.19
destination, pass `--target-cli-version 1.5.19` to `convert`. Native imports
select the layout from the verified executable.

Version 1.5.19 requires a SQLite conversation header with `user_version=1`.
With the older header the CLI could list an entry, exit successfully from
resume and still start a new UUID with empty history. Tests check the actual
history at a local provider and the newly persisted turns under the expected
UUID. Executable hashes are listed in the [format reference](antigravity-format.md).

## Reproduce the checks

Run from a checkout with Python 3.11+ and uv. The native installer downloads
the two pinned Google binaries into a temporary directory. The tests use
synthetic messages, a dummy key and a localhost provider.

```bash
uv sync --locked
test_home=$(mktemp -d)
env HOME="$test_home" .venv/bin/python -m pytest -q
native_root=$(mktemp -d)
./scripts/install-native-test-clis.sh "$native_root" antigravity antigravity-legacy
./scripts/run-native-test-client.sh antigravity "$native_root/session-migrate-native.env"
./scripts/run-native-test-client.sh antigravity-legacy "$native_root/session-migrate-native.env"
```

The portable suite exercises the 18-format conversion matrix on macOS and Linux.
Native macOS resume coverage in this fork targets Antigravity CLI and Desktop on Apple silicon.
Intel Macs and the other 17 macOS clients have no native acceptance claim here.
The desktop draft was checked separately in the installed app using synthetic
text and a temporary file path. Model submission and file attachment remain
interactive steps.
