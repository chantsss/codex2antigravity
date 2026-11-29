"""Discover local Codex project membership from current and pre-migration sidebar metadata."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from session_migrate.codex_picker import CodexChoice, _state_database, list_codex_sessions
from session_migrate.errors import SessionMigrateError


@dataclass(frozen=True)
class CodexProject:
    project_id: str
    name: str
    roots: tuple[str, ...]
    sessions: tuple[CodexChoice, ...]


def _path(value: object) -> str | None:
    if not isinstance(value, str) or not value.startswith("/") or "\0" in value:
        return None
    try:
        return str(Path(value).resolve())
    except (OSError, ValueError, RuntimeError):
        return None


def _roots(values: object) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list)):
        return ()
    return tuple(dict.fromkeys(p for v in values if (p := _path(v)) is not None))


def _folder_id(root: str) -> str:
    return "cwd:" + hashlib.sha256(root.encode()).hexdigest()


def _sidebar(home: Path) -> dict:
    path = home / ".codex-global-state.json"
    try:
        if path.is_symlink():
            raise ValueError
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict):
            raise ValueError
        for key in (
            "local-projects",
            "thread-project-assignments",
            "thread-project-membership-host-ids",
            "sidebar-project-thread-orders",
            "app-server-project-id-by-legacy-project-id-by-host",
            "electron-workspace-root-labels",
        ):
            if key in data and not isinstance(data[key], dict):
                raise ValueError
        if not isinstance(data.get("projectless-thread-ids", []), list):
            raise ValueError
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise SessionMigrateError("无法读取 Codex 项目归属，请在 Codex 保存后重试。") from exc


def _sql_projects(home: Path) -> dict[str, tuple[str, tuple[str, ...]]]:
    path = _state_database(home)
    if path is None:
        return {}
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            cols = {r[1] for r in db.execute("PRAGMA table_info(projects)")}
            if not {"id", "name"} <= cols:
                return {}
            order = "position,id" if "position" in cols else "id"
            projects = db.execute(f"SELECT id,name FROM projects ORDER BY {order}").fetchall()
            root_cols = {r[1] for r in db.execute("PRAGMA table_info(project_roots)")}
            paths: dict[str, list[str]] = defaultdict(list)
            if {"project_id", "path"} <= root_cols:
                order = "project_id,position" if "position" in root_cols else "project_id,path"
                for key, root in db.execute(
                    f"SELECT project_id,path FROM project_roots ORDER BY {order}"
                ):
                    paths[key].append(root)
            return {
                key: (name, _roots(paths[key]))
                for key, name in projects
                if isinstance(key, str) and isinstance(name, str) and key and name
            }
    except sqlite3.Error as exc:
        raise SessionMigrateError("无法读取 Codex 项目索引，请稍后重试。") from exc


def list_codex_projects(
    home: Path, sessions: Sequence[CodexChoice] | None = None
) -> list[CodexProject]:
    """Use explicit local assignments first. Infer only unique root matches or exact cwd groups."""
    home = home.expanduser().resolve()
    state = _sidebar(home)
    projects = _sql_projects(home)
    aliases = {}
    local_host = "local:" + str(home)
    host_maps = state.get("app-server-project-id-by-legacy-project-id-by-host", {})
    crosswalk = host_maps.get(local_host, host_maps.get("local", {}))
    if not isinstance(crosswalk, dict):
        raise SessionMigrateError("Codex 本机项目 ID 映射无效，请在 Codex 保存后重试。")
    for key, project in state.get("local-projects", {}).items():
        if not isinstance(project, dict) or key != project.get("id") or not isinstance(key, str):
            continue
        linked = crosswalk.get(key)
        canonical = linked if isinstance(linked, str) and linked in projects else key
        aliases[key] = canonical
        roots = _roots(project.get("rootPaths"))
        name = project.get("name")
        if canonical not in projects:
            projects[canonical] = (name if isinstance(name, str) and name else key, roots)
    roots_to_ids: dict[str, set[str]] = defaultdict(set)
    for key, (_, roots) in projects.items():
        for root in roots:
            roots_to_ids[root].add(key)
    # Older Desktop versions saved folders and their sidebar labels, before local-projects.
    labels = state.get("electron-workspace-root-labels", {})
    for root in _roots(state.get("electron-saved-workspace-roots", [])):
        if root not in roots_to_ids:
            key = _folder_id(root)
            name = labels.get(root)
            projects[key] = (
                name if isinstance(name, str) and name else Path(root).name or root,
                (root,),
            )
            roots_to_ids[root].add(key)

    assignments = state.get("thread-project-assignments", {})
    hosts = state.get("thread-project-membership-host-ids", {})
    outside = {sid for sid in state.get("projectless-thread-ids", []) if isinstance(sid, str)}
    ordered: dict[str, set[str]] = defaultdict(set)
    for key, group in state.get("sidebar-project-thread-orders", {}).items():
        if isinstance(group, dict) and isinstance(group.get("threadIds"), list):
            for sid in group["threadIds"]:
                if isinstance(sid, str):
                    ordered[sid].add(aliases.get(key, key))
    members: dict[str, list[CodexChoice]] = defaultdict(list)
    for session in (
        list_codex_sessions(home, include_missing=True) if sessions is None else sessions
    ):
        sid = session.session_id
        if session.project_id:
            key = aliases.get(session.project_id, session.project_id)
        elif hosts.get(sid) not in (None, "local", local_host):
            continue
        elif sid in assignments:
            assignment = assignments[sid]
            if not isinstance(assignment, dict) or assignment.get("projectKind") != "local":
                continue
            target = assignment.get("projectId")
            if not isinstance(target, str):
                continue
            key = aliases.get(target, target)
        elif sid in outside:
            continue
        elif sid in ordered:
            destinations = ordered[sid]
            if len(destinations) != 1:
                continue
            key = next(iter(destinations))
        else:
            cwd = _path(session.cwd)
            if not cwd:
                continue
            directory = Path(cwd)
            candidates = next(
                (
                    roots_to_ids[str(p)]
                    for p in (directory, *directory.parents)
                    if str(p) in roots_to_ids
                ),
                set(),
            )
            if len(candidates) > 1:
                continue
            if candidates:
                key = next(iter(candidates))
            else:
                key = _folder_id(cwd)
                projects.setdefault(key, (directory.name or cwd, (cwd,)))
        if key in projects:
            members[key].append(session)
    return [
        CodexProject(key, name, roots, tuple(members[key]))
        for key, (name, roots) in projects.items()
    ]
