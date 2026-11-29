# codex2antigravity

[English](README.md) · **简体中文**

在 Mac 上把一条 Codex 对话或整个项目导入 Antigravity Desktop。导入后可以从原生历史打开对话，看到原来的用户提问和助手回答，直接接着聊。导入整个项目时，每条对话都有独立的历史记录。

## 在 macOS 上安装

准备好 Antigravity Desktop、Python 3.11 或更新版本，以及用于安装插件的 Antigravity CLI（`agy`）。Apple silicon 上可由安装脚本获取 CLI。首次使用 Desktop 时，先打开应用并开始一次聊天，让它建立本机历史。实测环境为 **Apple silicon Mac 和 Antigravity Desktop 2.36.0**。Intel Mac 和其他 Desktop 版本尚未验证。 读取 `.zst` 格式的 Codex 压缩归档还需要安装 `zstd`。

1. 下载发布附件中的 macOS 插件包。发布页还提供 `SHA256SUMS` 供校验。[下载 codex2antigravity-macos-v0.3.1.tar.gz](https://github.com/chantsss/codex2antigravity/releases/download/v0.3.1/codex2antigravity-macos-v0.3.1.tar.gz) · [发布记录与校验值](https://github.com/chantsss/codex2antigravity/releases/latest)
2. 解压，在 `codex2antigravity-macos-v0.3.1` 目录内打开终端，运行安装脚本。

   ```sh
   ./install.sh
   ```

   如果还没有 `agy`，Apple silicon 用户可以改用 `./install.sh --download-cli`，由脚本下载并校验指定版本的 CLI。

3. 在 Desktop 左侧栏展开 **Plugins（插件）**，点击 **导入 Codex 会话**。

如果安装时 Desktop 已经打开，侧栏里暂时没有入口，可以打开 **Customizations → Installed → 导入 Codex 会话**，在插件详情的 **⋯** 菜单里点 **Disable**，再点 **Enable**。

### 从源码安装

```sh
git clone https://github.com/chantsss/codex2antigravity.git
cd codex2antigravity
./install.sh
```

可用 `AGY_BIN` 指定已有的 CLI 路径，用 `PYTHON` 指定 Python 解释器。两者已装好时可以离线安装。

## 导入一条会话

在 **会话** 页按标题、项目或会话 ID 搜索。选中后核对自动填好的标题和导入位置，点击 **导入**。按 **⌘K** 搜索标题，打开即可续聊。单条导入时，搜索结果有时会先于侧栏显示。

## 导入整个项目

1. 在 **项目** 页选中 Codex 项目，核对会话数、归档数和目标位置。如果只有一个 Desktop 项目与源项目的文件夹集合完全匹配，插件会复用它。其他情况可新建同名项目。也可以手动改选目标。原有工作目录继续就地使用。
2. 保存 Desktop 中的草稿，等正在运行的任务结束，再点 **导入项目并刷新侧栏**。如果侧栏索引缺少条目，插件会让 Desktop 正常退出，补齐索引后重新打开。索引已经齐全时，Desktop 会保持打开。
3. 在侧栏展开目标项目，点一条会话就能继续。源端已归档的会话也会作为普通对话导入。回到 **项目** 页可以查看结果，或重试失败项。

如果旧版本曾提示会话「已存在」，但展开项目后是空的，可以选回同一项目和目标位置再次导入，补齐侧栏条目。

## 重复导入与隐私

插件根据 Codex 会话、导入的文字、标题和目标位置识别一次导入。再次导入同一份内容会复用原来的 Desktop 会话，保留你后来在里面续聊的记录。源文字、标题或目标位置发生变化时，会产生独立的新记录。每次导入都由你手动发起。

转换在本机读取 Codex 历史，写入 Antigravity 的本地历史。迁移范围是可见的用户和助手文字。工具调用、内部推理、附件及运行中的任务不随会话迁移。在 Desktop 里发送新消息时，对话由 Antigravity 和你选择的模型服务处理。

## 实测结果

在 Desktop 2.36.0 中，从原生历史打开合成会话后，模型在追问中正确答出了先前导入的助手回复里的信息。在项目侧栏测试中，此前已导入的三条会话经过一次正常重开后，直接出现在展开的项目下。再次导入的结果为已存在 3 条、新增 0 条、失败 0 条，Desktop 保持运行。

## 致谢与许可

这是独立的社区插件，基于 xhluca 以 MIT 许可证发布的会话转换项目开发，界面使用 Antigravity 的 MCP Apps 接口。项目与 OpenAI、Google 均无隶属关系。[上游 session-migrate](https://github.com/xhluca/session-migrate) · [Google MCP Apps 文档](https://antigravity.google/docs/mcp-apps/) · [MIT 许可证](LICENSE)
