<p align="right"><a href="README.md">English</a> · <strong>简体中文</strong></p>

<p align="center">
  <img src="https://raw.githubusercontent.com/chantsss/codex2antigravity/main/docs/assets/codex2antigravity-banner.png" alt="codex2antigravity — 从 Codex 导入 Antigravity" width="860">
</p>

<p align="center">
  <strong>在 Antigravity Desktop 里接着聊你的 Codex 对话。</strong><br>
  在 Mac 上选一条会话，或导入整个项目。原来的问答可以直接从历史列表打开。
</p>

<p align="center">
  <a href="https://github.com/chantsss/codex2antigravity/releases/download/v0.3.1/codex2antigravity-macos-v0.3.1.tar.gz"><strong>下载 macOS 安装包 ↓</strong></a>
  &nbsp;·&nbsp; <a href="#安装">安装步骤</a>
  &nbsp;·&nbsp; <a href="https://github.com/chantsss/codex2antigravity/releases/tag/v0.3.1">v0.3.1 发布说明</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="https://raw.githubusercontent.com/chantsss/codex2antigravity/main/docs/assets/codex-import-preview.png">
    <img src="https://raw.githubusercontent.com/chantsss/codex2antigravity/main/docs/assets/codex-import-demo.gif" alt="在插件里选中 Trail Atlas 项目，核对其中三条会话，再查看导入结果。" width="720">
  </picture>
</p>
<p align="center"><em>用三条合成会话演示真实插件界面的操作流程。</em> · <a href="https://raw.githubusercontent.com/chantsss/codex2antigravity/main/docs/assets/codex-import-preview.png">查看静态图</a></p>

## 安装

准备好 **Antigravity Desktop** 和 **Python 3.11 或更新版本**。首次使用 Desktop 时，先打开应用并开始一次聊天，让它建立本机历史记录。

下载上方的 macOS 安装包，在存放压缩包的目录里运行以下命令。Apple 芯片 Mac 上，安装脚本会优先使用已有的 Antigravity CLI（`agy`），缺少时会下载并校验指定版本。

```sh
tar -xzf codex2antigravity-macos-v0.3.1.tar.gz
cd codex2antigravity-macos-v0.3.1
./install.sh --download-cli
```

安装完成后，在 Desktop 左侧打开 **Plugins → 导入 Codex 会话**。

<details>
<summary>从源码安装、使用已有 CLI 或校验下载</summary>

```sh
git clone https://github.com/chantsss/codex2antigravity.git
cd codex2antigravity
./install.sh --download-cli
```

如果已经安装 `agy`，直接运行 `./install.sh` 即可离线安装。可以用 `AGY_BIN` 指定 CLI 路径，用 `PYTHON` 指定解释器。如需核对安装包，把 `SHA256SUMS` 下载到压缩包所在目录，再运行 `shasum -a 256 -c SHA256SUMS`。[发布附件](https://github.com/chantsss/codex2antigravity/releases/tag/v0.3.1)

</details>

## 第一次导入

| 想迁移什么 | 在插件里怎么选 | 去哪里续聊 |
| --- | --- | --- |
| **一条会话** | 打开 **会话**，按标题、项目或 ID 搜索，选中后点 **导入**。 | 在 Desktop 按 **⌘K** 搜索会话标题，点开即可。 |
| **整个项目** | 打开 **项目**，选中项目，核对会话列表和目标位置，点 **导入项目并刷新侧栏**。 | 在侧栏展开目标项目，每条会话都有独立入口。 |

**导入整个项目前**，请先保存 Desktop 中的草稿，并等正在运行的任务结束。如果侧栏索引缺少条目，插件会正常退出并重新打开 Desktop，补齐索引。如果只有一个 Desktop 项目的文件夹完全匹配，插件会自动选中它。原来的项目文件仍在原处。

## 哪些内容会保留？

- **原来的问答。** 可见的用户和助手文字会按原来的角色、顺序导入。Codex 里已归档的会话会作为普通对话出现在 Desktop。附件、工具调用、内部推理和运行中的任务不在迁移范围内。
- **导入后的续聊。** 同一条会话的文字、标题和目标位置都相同时，再次导入会复用已有记录，保留你在 Desktop 里新聊的内容。其中任何一项变化，都会生成一份独立记录。
- **本机读写历史。** 导入在你的 Mac 上完成。之后发送新消息时，由 Antigravity 和你选择的模型服务处理这次请求。

<details>
<summary>常见问题与实测版本</summary>

- **侧栏里没有插件入口？** 打开 **Customizations → Installed → 导入 Codex 会话**，在 **⋯** 菜单里先点 **Disable**，再点 **Enable**。
- **显示「已存在」，展开项目却是空的？** 选回同一项目和目标位置，再点一次 **导入项目并刷新侧栏**，即可尝试补齐条目。如果只有部分会话导入失败，回到 **项目** 页可以单独重试。
- **会话保存在压缩归档里？** 读取 `.zst` 格式的 Codex 历史需要安装 `zstd`。
- **实测环境为 Apple 芯片 Mac 和 Antigravity Desktop 2.36.0。** 从原生历史打开测试会话后，模型根据先前导入的回复正确回答了追问。另一次项目测试中，三条已有会话在重开一次后出现在侧栏，再次导入的新增数为零。Intel Mac 和其他 Desktop 版本尚未验证。

</details>

## 致谢

这个独立社区插件基于 **xhluca/session-migrate** 的会话转换能力构建，界面使用 Antigravity MCP Apps 接口。[上游项目](https://github.com/xhluca/session-migrate) · [MCP Apps 文档](https://antigravity.google/docs/mcp-apps/) · [MIT 许可证](LICENSE)
