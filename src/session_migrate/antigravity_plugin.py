"""Local stdio MCP server for the Antigravity Desktop Codex picker."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from session_migrate import desktop_batch
from session_migrate import desktop_import_job as jobs
from session_migrate.codex_picker import export_codex_session, list_codex_sessions
from session_migrate.codex_projects import CodexProject, list_codex_projects
from session_migrate.conversion import load_session
from session_migrate.desktop_create import default_import_title, import_snapshot
from session_migrate.desktop_projects import (
    NEW_PROJECT,
    default_project,
    desktop_projects,
    ensure_project,
    matching_project,
    registered_project,
    source_folders,
)
from session_migrate.errors import SessionMigrateError
from session_migrate.model import AgentFormat, EventKind, Role

_URI = "ui://codex-import/picker.html"
_MIME = "text/html;profile=mcp-app"
_TITLE = "导入 Codex 会话"
_VERSION = "0.3.1"


def _tool(name: str, description: str, keys: tuple[str, ...] = ()) -> dict:
    schema = {
        "type": "object",
        "properties": {key: {"type": "string"} for key in keys},
        "required": list(keys),
        "additionalProperties": False,
    }
    meta = {"ui": {"visibility": ["app"]}}
    if name == "open_importer":
        meta = {
            "ui": {"resourceUri": _URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "global", "title": _TITLE},
                    {"type": "aux_pane", "title": _TITLE},
                ]
            },
        }
    return {"name": name, "description": description, "inputSchema": schema, "_meta": meta}


_TOOLS = [
    _tool("open_importer", "Open the local Codex session picker in Antigravity Desktop."),
    _tool("sessions", "Search saved sessions by title, project or ID.", ("query",)),
    _tool("preview", "Preview the selected conversation.", ("session_id",)),
    _tool(
        "import_session",
        "Import the preview into Desktop history.",
        ("ticket", "title", "project_id"),
    ),
    _tool("begin", "Prepare the import selected in the picker.", ("ticket", "title", "mode")),
    _tool("status", "Get local import progress."),
    _tool("cancel", "Cancel the import before installation.", ("job",)),
    _tool("project_list", "Search local Codex projects.", ("query",)),
    _tool("project_preview", "Preview a project's chats and destination.", ("project_id",)),
    _tool(
        "project_import", "Import a project and its selected membership.", ("ticket", "project_id")
    ),
    _tool(
        "project_import_sidebar",
        "Import and register chats in the native sidebar. May quit and reopen Desktop.",
        ("ticket", "project_id"),
    ),
    _tool("project_status", "Get progress of a project import, or the latest one.", ("job",)),
    _tool("project_retry", "Resume an interrupted or partially failed project import.", ("job",)),
]


def _project_row(project: CodexProject) -> dict:
    return {
        "id": project.project_id,
        "name": project.name,
        "location": " · ".join(project.roots),
        "count": len(project.sessions),
        "archived": sum(s.archived for s in project.sessions),
    }


class Importer:
    def __init__(self, scratch: Path):
        self.scratch = scratch
        self.source_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.root = jobs.job_root()
        self.desktop_home = Path.home() / ".gemini" / "antigravity"
        self.project_dir = self.desktop_home.parent / "config" / "projects"
        self.choices = {}
        self.tickets: dict[str, int] = {}
        self.completed: dict[str, dict] = {}
        self.project_choices: dict[str, CodexProject] = {}
        self.project_tickets: dict[str, tuple[CodexProject, str]] = {}
        self.batch_root = self.root.parent / "desktop-batches"
        self.ui_host = False

    def call(self, name: str, args: dict) -> dict:
        if name == "open_importer":
            return {"content": [{"type": "text", "text": "请在桌面导入面板中选择会话。"}]}
        if not self.ui_host:
            raise SessionMigrateError("此操作仅供 Antigravity Desktop 的导入面板使用。")
        if name == "sessions":
            choices = list_codex_sessions(self.source_home)
            self.choices = {item.session_id: item for item in choices}
            query = args["query"].casefold().split()
            found = [
                item
                for item in choices
                if all(
                    word in f"{item.title} {item.cwd} {item.session_id}".casefold()
                    for word in query
                )
            ]
            data = {"sessions": [asdict(item) for item in found[:80]], "total": len(found)}
        elif name == "preview":
            choice = self.choices.get(args["session_id"])
            if choice is None:
                raise SessionMigrateError("会话列表已更新，请刷新后重新选择。")
            ticket = str(uuid.uuid4())
            path = self.scratch / ticket
            count = export_codex_session(self.source_home, choice.session_id, path)
            session = load_session(path, AgentFormat.CODEX)
            messages = [e for e in session.events if e.kind == EventKind.MESSAGE and e.text]
            roles = Counter(e.role for e in messages)
            if not roles[Role.USER] or len(messages) != count:
                path.unlink()
                raise SessionMigrateError("该会话没有可迁移的完整用户消息。")
            self.tickets[ticket] = count
            if len(self.tickets) > 8:
                oldest = next(iter(self.tickets))
                self.tickets.pop(oldest)
                (self.scratch / oldest).unlink(missing_ok=True)
            projects = desktop_projects(self.project_dir)
            data = {
                "ticket": ticket,
                "title": default_import_title(choice.title),
                "projects": [{"id": p.project_id, "name": p.name} for p in projects.values()],
                "project_id": default_project(projects, session.cwd),
                "users": roles[Role.USER],
                "assistants": roles[Role.ASSISTANT],
                "first": messages[0].text[:200],
                "last": messages[-1].text[:200],
            }
        elif name == "import_session":
            data = self.import_session(args)
        elif name.startswith("project_"):
            data = self.project_action(name, args)
        elif name == "begin":
            ticket = args["ticket"]
            if ticket not in self.tickets:
                raise SessionMigrateError("预览已过期，请重新选择会话。")
            source = self.scratch / ticket
            data = jobs.begin(self.root, source, args["title"], args["mode"], self.tickets[ticket])
            source.unlink()
            self.tickets.pop(ticket)
        elif name == "status":
            data = jobs.status(self.root)
        elif name == "cancel":
            jobs.cancel(self.root, args["job"])
            data = {}
        else:
            raise SessionMigrateError("Unknown importer action")
        # App-only view payload; never include chat previews in model-visible text.
        return {"content": [], "structuredContent": data, "_meta": {"view": data}}

    def import_session(self, args: dict) -> dict:
        ticket = args["ticket"]
        if ticket in self.completed:
            return self.completed[ticket]
        if ticket not in self.tickets:
            raise SessionMigrateError("预览已过期，请重新选择会话。")
        title = args["title"].strip()
        if not 0 < len(title) <= 120:
            raise SessionMigrateError("请填写 1–120 个字符的会话标题。")
        source = self.scratch / ticket
        session = load_session(source, AgentFormat.CODEX)
        project_id = args["project_id"]
        project = registered_project(self.project_dir, project_id) if project_id else None
        if project_id and project is None:
            raise SessionMigrateError("所选 Antigravity 项目已更改。请重新选择会话。")
        data = import_snapshot(
            session,
            self.desktop_home,
            title=title,
            project_id=project_id,
            workspace_uris=project.workspace_uris if project else (),
        )
        self.completed[ticket] = data
        if len(self.completed) > 8:
            self.completed.pop(next(iter(self.completed)))
        source.unlink(missing_ok=True)
        self.tickets.pop(ticket)
        return data

    def project_action(self, action: str, args: dict) -> dict:
        if action == "project_status":
            return desktop_batch.status(self.batch_root, args["job"])
        if action == "project_retry":
            return desktop_batch.retry(self.batch_root, args["job"])
        if action == "project_list":
            catalog = list_codex_projects(self.source_home)
            self.project_choices = {p.project_id: p for p in catalog}
            words = args["query"].casefold().split()
            rows = [_project_row(p) for p in catalog]
            found = [
                r
                for r in rows
                if all(w in f"{r['name']} {r['location']} {r['id']}".casefold() for w in words)
            ]
            return {"projects": found[:100], "total": len(found)}
        if action == "project_preview":
            source = self.project_choices.get(args["project_id"])
            if source is None:
                raise SessionMigrateError("项目列表已更新，请刷新后重新选择。")
            projects = desktop_projects(self.project_dir)
            target = matching_project(projects, source.project_id, source.roots)
            options = [{"id": p.project_id, "name": p.name} for p in projects.values()]
            if target == NEW_PROJECT:
                options.insert(0, {"id": NEW_PROJECT, "name": f"新建项目「{source.name}」"})
            options.append({"id": "", "name": "项目外（Outside of Project）"})
            ticket = str(uuid.uuid4())
            self.project_tickets[ticket] = (source, target)
            if len(self.project_tickets) > 8:
                self.project_tickets.pop(next(iter(self.project_tickets)))
            return {
                **_project_row(source),
                "ticket": ticket,
                "projects": options,
                "project_id": target,
                "unavailable_roots": source_folders(source.roots)[1],
                "members": [
                    {"session_id": s.session_id, "title": s.title, "archived": s.archived}
                    for s in source.sessions[:100]
                ],
            }
        ticket = args["ticket"]
        if ticket not in self.project_tickets:
            raise SessionMigrateError("项目预览已过期，请重新选择项目。")
        source, default = self.project_tickets[ticket]
        target = args["project_id"]
        project = None
        if target == NEW_PROJECT and default == NEW_PROJECT:
            project = ensure_project(self.project_dir, source.project_id, source.name, source.roots)
        elif target:
            project = registered_project(self.project_dir, target)
            if project is None:
                raise SessionMigrateError("所选 Antigravity 项目已更改，请重新选择项目。")
        return desktop_batch.start(
            self.batch_root,
            ticket=ticket,
            refresh_sidebar=action == "project_import_sidebar",
            members=[(s.session_id, s.title) for s in reversed(source.sessions)],
            source_home=self.source_home,
            desktop_home=self.desktop_home,
            project_id=project.project_id if project else "",
            workspace_uris=project.workspace_uris if project else (),
            source_project=source.name,
        )

    def rpc(self, method: str, params: dict) -> dict:
        if method == "initialize":
            caps = params.get("capabilities") or {}
            extensions = {**(caps.get("extensions") or {}), **(caps.get("experimental") or {})}
            self.ui_host = bool(
                "io.modelcontextprotocol/ui" in extensions
                or "com.google.antigravity/ui" in extensions
            )
            versions = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
            version = params.get("protocolVersion")
            return {
                "protocolVersion": version if version in versions else "2025-11-25",
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "codex-import", "version": _VERSION},
            }
        if method == "tools/list":
            return {"tools": _TOOLS if self.ui_host else [_TOOLS[0]]}
        if method == "resources/list":
            return {"resources": [{"uri": _URI, "name": _TITLE, "mimeType": _MIME}]}
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        if method == "resources/read" and params.get("uri") == _URI:
            html = (Path(os.environ["PLUGIN_ROOT"]) / "picker.html").read_text(encoding="utf-8")
            return {"contents": [{"uri": _URI, "mimeType": _MIME, "text": html}]}
        if method == "tools/call":
            try:
                name, args = params["name"], params.get("arguments", {})
                entry = next((t for t in _TOOLS if t["name"] == name), None)
                if (
                    entry is None
                    or not isinstance(args, dict)
                    or set(args) != set(entry["inputSchema"]["required"])
                    or not all(isinstance(v, str) for v in args.values())
                ):
                    raise SessionMigrateError("无效的面板操作。")
                return self.call(name, args)
            except (SessionMigrateError, OSError, ValueError, RuntimeError) as exc:
                return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        if method == "ping":
            return {}
        raise KeyError(method)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="codex-import-preview-") as temp:
        importer = Importer(Path(temp))
        for line in sys.stdin:
            request_id = None
            try:
                message = json.loads(line)
                if "id" not in message:
                    continue
                request_id = message["id"]
                result = importer.rpc(message["method"], message.get("params") or {})
                reply = {"result": result}
            except KeyError:
                reply = {"error": {"code": -32601, "message": "Unsupported MCP method or resource"}}
            except Exception:
                reply = {"error": {"code": -32603, "message": "Local importer request failed"}}
            print(json.dumps({"jsonrpc": "2.0", "id": request_id, **reply}), flush=True)


if __name__ == "__main__":
    main()
