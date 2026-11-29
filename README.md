# codex2antigravity

**English** · [简体中文](README.zh-CN.md)

Bring a local Codex chat or an entire project into Antigravity Desktop on macOS. Open an imported chat from native history to read the original user and assistant messages and continue where you left off. Each chat in a project gets its own history entry.

## Install on macOS

You’ll need Antigravity Desktop with its local history initialized, Python 3.11 or newer, and the Antigravity CLI (`agy`) for plugin installation. The installer can fetch the CLI on Apple silicon. If you just installed Desktop, open it and start a chat first. The importer has been tested on Apple silicon with **Antigravity Desktop 2.36.0**. Compatibility with Intel Macs and other Desktop versions is unverified. Reading a compressed Codex archive (`.zst`) also requires `zstd`.

1. Download the macOS plugin archive from the release assets. The release includes `SHA256SUMS` for checksum verification. [Download codex2antigravity-macos-v0.3.1.tar.gz](https://github.com/chantsss/codex2antigravity/releases/download/v0.3.1/codex2antigravity-macos-v0.3.1.tar.gz) · [Release notes and checksums](https://github.com/chantsss/codex2antigravity/releases/latest)
2. Extract the archive and open Terminal in the extracted `codex2antigravity-macos-v0.3.1` folder. Run the installer.

   ```sh
   ./install.sh
   ```

   If you don’t already have `agy`, Apple silicon users can run `./install.sh --download-cli` instead. The installer downloads and verifies a pinned CLI build.

3. In the Desktop sidebar, expand **Plugins** and click **导入 Codex 会话** (Import Codex chats).

If Desktop was already open and the entry is missing, open **Customizations → Installed → 导入 Codex 会话**. In its **⋯** menu, choose **Disable**, then **Enable**.

### Install from source

```sh
git clone https://github.com/chantsss/codex2antigravity.git
cd codex2antigravity
./install.sh
```

The installer accepts `AGY_BIN` for the path to an existing CLI and `PYTHON` for a specific Python interpreter. With both tools already installed, installation works offline.

## Import a chat

Choose **会话** (Chats), search by title, project, or session ID, and select the chat. Check the prefilled title and destination, then click **导入** (Import). Press **⌘K**, search for the title and open it to continue chatting. A single chat can appear in search before it appears in the sidebar.

## Import a project

1. Open **项目** (Projects), choose a Codex project, and review the chat count, archived count, and destination. The picker reuses a unique Desktop project with the same folders or offers to create a project of the same name. You can choose another destination. Existing source directories stay in place.
2. Save any Desktop drafts and let active tasks finish. Click **导入项目并刷新侧栏** (Import project and refresh sidebar). If entries are missing from the sidebar index, the importer quits Desktop normally, updates the index, and reopens the app. When the index is already complete, Desktop stays open.
3. Expand the destination project in the sidebar to open a chat. Chats archived in Codex arrive as ordinary Desktop chats. Reopen **项目** to check batch results or retry failed entries.

If a previous import reported existing chats while the project looked empty, repeat the project import with the same destination. The importer can restore the missing sidebar entries.

## Repeated imports and privacy

The importer identifies a chat by its Codex session, imported text, title, and destination. Importing the same snapshot again reuses the existing Desktop chat and keeps any replies added there. Changes to the source text, title, or destination produce a separate snapshot. Imports run on demand.

Conversion reads local Codex history and writes to Antigravity’s local history. The imported material is the visible user and assistant text. Tool calls, private reasoning, attachments, and running tasks are excluded. When you send a new message in Desktop, the conversation is handled by Antigravity and your selected model provider.

## Verification

On Desktop 2.36.0, a synthetic chat was opened from native history and correctly answered a follow-up using information from an earlier imported assistant reply. In a project sidebar test, three existing chats appeared directly under the expanded project after one normal restart. A repeat import reported three existing chats, zero new chats, and zero failures, and left Desktop running.

## Credits and license

This independent community plugin builds on xhluca’s MIT-licensed session conversion project and uses the Antigravity MCP Apps interface. It is unaffiliated with OpenAI and Google. [Upstream session-migrate](https://github.com/xhluca/session-migrate) · [Google MCP Apps documentation](https://antigravity.google/docs/mcp-apps/) · [MIT license](LICENSE)
