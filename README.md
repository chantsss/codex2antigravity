<p align="right"><strong>English</strong> · <a href="README.zh-CN.md">简体中文</a></p>

<p align="center">
  <img src="https://raw.githubusercontent.com/chantsss/codex2antigravity/main/docs/assets/codex2antigravity-banner.png" alt="codex2antigravity — Codex to Antigravity" width="860">
</p>

<p align="center">
  <strong>Pick up your Codex conversations in Antigravity Desktop.</strong><br>
  Import one chat or a whole project on your Mac. Open it from history and keep talking.
</p>

<p align="center">
  <a href="https://github.com/chantsss/codex2antigravity/releases/download/v0.3.1/codex2antigravity-macos-v0.3.1.tar.gz"><strong>Download for macOS ↓</strong></a>
  &nbsp;·&nbsp; <a href="#install">Install</a>
  &nbsp;·&nbsp; <a href="https://github.com/chantsss/codex2antigravity/releases/tag/v0.3.1">Release v0.3.1</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="https://raw.githubusercontent.com/chantsss/codex2antigravity/main/docs/assets/codex-import-preview.png">
    <img src="https://raw.githubusercontent.com/chantsss/codex2antigravity/main/docs/assets/codex-import-demo.gif" alt="Choose the Trail Atlas project, review its three chats and see the import result in the plugin." width="720">
  </picture>
</p>
<p align="center"><em>The actual plugin interface with a synthetic three-chat project.</em> · <a href="https://raw.githubusercontent.com/chantsss/codex2antigravity/main/docs/assets/codex-import-preview.png">View still image</a></p>

## Install

You'll need **Antigravity Desktop** and **Python 3.11+**. If this is your first time using Desktop, open it and start a chat so it creates its local history.

Download the macOS archive above, then run these commands from the folder containing it. On Apple silicon the installer uses your existing Antigravity CLI (`agy`) or downloads and verifies a pinned copy.

```sh
tar -xzf codex2antigravity-macos-v0.3.1.tar.gz
cd codex2antigravity-macos-v0.3.1
./install.sh --download-cli
```

In Desktop, open **Plugins → 导入 Codex 会话** (Import Codex chats).

<details>
<summary>Install from source, use an existing CLI, or check the download</summary>

```sh
git clone https://github.com/chantsss/codex2antigravity.git
cd codex2antigravity
./install.sh --download-cli
```

If you already have `agy`, run `./install.sh` for an offline install. Use `AGY_BIN` to point to a specific CLI or `PYTHON` to select your interpreter. To verify the archive, download `SHA256SUMS` alongside it and run `shasum -a 256 -c SHA256SUMS`. [Release assets](https://github.com/chantsss/codex2antigravity/releases/tag/v0.3.1)

</details>

## Your first import

| What you want to move | In the plugin | Where to continue |
| --- | --- | --- |
| **One chat** | Open **会话** (Chats), search by title, project or ID, select the chat and click **导入** (Import). | Press **⌘K** in Desktop and search for the chat title. |
| **A whole project** | Open **项目** (Projects), choose a project, review its chats and destination, then click **导入项目并刷新侧栏** (Import project and refresh sidebar). | Expand the destination project in the sidebar. Each chat has its own entry. |

**Before a project import**, save any Desktop drafts and let active tasks finish. If the sidebar index is missing entries, the importer quits and reopens Desktop to add them. If exactly one Desktop project has the same folders, the picker selects it for you. Your project files stay where they are.

## What carries over?

- **Conversation history.** Visible user and assistant text keeps its order and roles. Archived Codex chats arrive as ordinary Desktop chats. Attachments, tool calls, private reasoning and running tasks are outside the import scope.
- **Replies you add in Desktop.** Re-importing the same session with the same text, title and destination reuses its history entry and keeps those replies. A change to the text, title or destination creates a separate snapshot.
- **Local conversion.** The plugin reads and writes history on your Mac. When you continue chatting, Antigravity and your chosen model provider handle the new request.

<details>
<summary>Troubleshooting and tested versions</summary>

- **Plugin missing from the sidebar?** Open **Customizations → Installed → 导入 Codex 会话**. In the **⋯** menu, choose **Disable**, then **Enable**.
- **Project says “already exists” but looks empty?** Select the same project and destination and click **导入项目并刷新侧栏** again. It can repair the missing sidebar entries. Reopen the Projects tab to retry failed chats after a partial import.
- **Reading a compressed archive?** Install `zstd` to import Codex histories stored as `.zst`.
- **Tested on Apple silicon with Antigravity Desktop 2.36.0.** A chat reopened from native history answered a follow-up using an earlier imported reply. In a separate project test, three existing chats appeared in the sidebar after one restart. Re-import added zero duplicates. Intel Macs and other Desktop versions remain unverified.

</details>

## Credits

Built on the session conversion work in **xhluca/session-migrate** and the Antigravity MCP Apps interface. This is an independent community plugin. [Upstream project](https://github.com/xhluca/session-migrate) · [MCP Apps documentation](https://antigravity.google/docs/mcp-apps/) · [MIT license](LICENSE)
