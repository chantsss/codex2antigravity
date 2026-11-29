"""Read local Antigravity projects and match a Codex working directory to their folders."""

from __future__ import annotations

import json
import os
import re
import stat
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from session_migrate.errors import JsonlError, SessionMigrateError
from session_migrate.jsonl import write_private_atomic

_PROJECT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_MAX_PROJECT_BYTES = 1024 * 1024
NEW_PROJECT = "__new__"


@dataclass(frozen=True)
class DesktopProject:
    project_id: str
    name: str
    workspace_uris: tuple[str, ...]


def _folder(uri: str) -> Path:
    if not uri.startswith("file:") or any(ord(c) < 32 or ord(c) == 127 for c in uri):
        raise ValueError("invalid local project URI")
    parsed = urlsplit(uri)
    if (
        parsed.scheme != "file"
        or parsed.netloc.lower() not in ("", "localhost")
        or parsed.query
        or parsed.fragment
        or re.search(r"%(?![\da-fA-F]{2})", uri)
    ):
        raise ValueError("invalid local project URI")
    path = unquote(parsed.path, errors="strict")
    if (
        not path.startswith("/")
        or path.startswith("//")
        or any(ord(c) < 32 for c in path)
        or ".." in Path(path).parts
    ):
        raise ValueError("missing absolute local project folder")
    return Path(path).resolve()


def _read_project(path: Path) -> DesktopProject | None:
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            return None
        data = source.read(_MAX_PROJECT_BYTES + 1)
    if len(data) > _MAX_PROJECT_BYTES:
        return None
    project = json.loads(data)
    if not isinstance(project, dict) or any(
        key in project for key in ("sidecar", "remote", "remoteProject", "cloudProject")
    ):
        return None
    project_id, name = project.get("id"), project.get("name")
    if (
        project_id != path.stem
        or not _PROJECT_ID.fullmatch(project_id)
        or project_id in ("outside-of-project", "default-cli-project")
        or not isinstance(name, str)
        or not name.strip()
        or any(ord(c) < 32 for c in name)
    ):
        return None
    resources = project.get("projectResources")
    if not isinstance(resources, dict):
        return None
    folders = resources.get("resources", [])
    if not isinstance(folders, list) or set(resources) - {"resources"}:
        return None
    uris = []
    for resource in folders:
        if not isinstance(resource, dict) or set(resource) != {"folderUri"}:
            return None
        uri = resource["folderUri"]
        if not isinstance(uri, str):
            return None
        _folder(uri)
        if uri not in uris:
            uris.append(uri)
    return DesktopProject(project_id, name.strip(), tuple(uris))


def desktop_projects(config_dir: Path) -> dict[str, DesktopProject]:
    """Return registered local projects. One invalid entry cannot hide the others."""
    result = {}
    if config_dir.is_symlink():
        return result
    for path in sorted(config_dir.glob("*.json")):
        with suppress(OSError, ValueError, RecursionError, RuntimeError):
            if (project := _read_project(path)) is not None:
                result[project.project_id] = project
    return result


def registered_project(config_dir: Path, key: str) -> DesktopProject | None:
    if _PROJECT_ID.fullmatch(key) and not config_dir.is_symlink():
        with suppress(OSError, ValueError, RecursionError, RuntimeError):
            return _read_project(config_dir / (key + ".json"))
    return None


def default_project(projects: dict[str, DesktopProject], cwd: Path | None) -> str:
    """Choose the unique project with the deepest matching root, or Outside."""
    if cwd is None or not cwd.is_absolute():
        return ""
    try:
        cwd = cwd.resolve()
    except (OSError, RuntimeError):
        return ""
    matches: dict[str, int] = {}
    for key, project in projects.items():
        for uri in project.workspace_uris:
            with suppress(OSError, RuntimeError, ValueError):
                folder = _folder(uri)
                if cwd.is_relative_to(folder):
                    matches[key] = max(matches.get(key, 0), len(folder.parts))
    deepest = max(matches.values(), default=0)
    winners = [key for key, depth in matches.items() if depth == deepest]
    return winners[0] if len(winners) == 1 else ""


def source_folders(roots: tuple[str, ...]) -> tuple[tuple[str, ...], int]:
    """Only attach existing local working folders. The source paths are never created."""
    uris = []
    unavailable = 0
    for raw in roots:
        try:
            path = Path(raw)
            if not path.is_absolute() or raw.startswith("//") or any(ord(c) < 32 for c in raw):
                raise ValueError
            path = path.resolve(strict=True)
            if not path.is_dir():
                raise ValueError
            uri = path.as_uri()
        except (OSError, RuntimeError, ValueError):
            unavailable += 1
            continue
        if uri not in uris:
            uris.append(uri)
    return tuple(uris), unavailable


def _source_project_id(source_id: str) -> str:
    identity = uuid.uuid5(uuid.NAMESPACE_URL, "session-migrate/codex-project/" + source_id)
    return str(uuid.UUID(bytes=identity.bytes, version=4))


def matching_project(
    projects: dict[str, DesktopProject], source_id: str, roots: tuple[str, ...]
) -> str:
    """Respect a previously imported project, otherwise require a unique exact folder set."""
    key = _source_project_id(source_id)
    if key in projects:
        return key
    uris, unavailable = source_folders(roots)
    if not uris or unavailable:
        return NEW_PROJECT
    wanted = {_folder(u) for u in uris}
    matches = [k for k, p in projects.items() if {_folder(u) for u in p.workspace_uris} == wanted]
    return matches[0] if len(matches) == 1 else NEW_PROJECT


def ensure_project(
    config_dir: Path, source_id: str, name: str, roots: tuple[str, ...]
) -> DesktopProject:
    """Reuse the matching native registration or atomically create it on import."""
    if config_dir.is_symlink():
        raise SessionMigrateError("无法在链接的 Antigravity 项目目录中创建项目。")
    existing = desktop_projects(config_dir)
    match = matching_project(existing, source_id, roots)
    if match != NEW_PROJECT:
        return existing[match]
    key = _source_project_id(source_id)
    uris, _ = source_folders(roots)
    name = "".join(c if ord(c) >= 32 else " " for c in name).strip() or "Codex"
    data = {
        "id": key,
        "name": name,
        "projectResources": {"resources": [{"folderUri": uri} for uri in uris]},
        "permissionGrants": {"v2Migrated": True},
        "settings": {},
        "isWorkspaceOnly": False,
    }
    try:
        write_private_atomic(
            config_dir / f"{key}.json", json.dumps(data, ensure_ascii=False).encode()
        )
    except JsonlError:
        if shared := desktop_projects(config_dir).get(key):
            return shared
        raise
    return DesktopProject(key, name, uris)
