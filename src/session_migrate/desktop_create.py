"""Publish a new, independent Desktop conversation and its native history entry."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import replace
from functools import partial
from itertools import groupby
from pathlib import Path
from urllib.parse import unquote, urlsplit

from session_migrate.desktop_projects import registered_project
from session_migrate.errors import SessionMigrateError
from session_migrate.formats import antigravity as ag
from session_migrate.formats.common import valid_rfc3339
from session_migrate.jsonl import write_private_atomic
from session_migrate.model import AgentFormat, Event, EventKind, Role, Session

_GLOBAL = "outside-of-project"
_SEARCH_COLUMNS = (
    "conversation_id",
    "chunk_index",
    "chunk_first_step",
    "chunk_last_step",
    "last_modified_time",
    "step_count",
    "last_step_created_at",
    "archived",
    "user_step_byte_offsets",
    "agent_step_byte_offsets",
    "title",
    "workspace",
    "project",
    "user_body",
    "agent_body",
)
_SEARCH_CHUNK_STEPS = 64


def _index_search(db: sqlite3.Connection, dest: Path, cid: str) -> None:
    # Desktop 2.36 creates this FTS5 table itself. Other index versions can
    # still use their ordinary conversation list without adopting this schema.
    schema = db.execute("SELECT sql FROM sqlite_schema WHERE name='conversations_fts'").fetchone()
    if not schema or "using fts5" not in schema[0].lower():
        return
    if tuple(r[1] for r in db.execute("PRAGMA table_info(conversations_fts)")) != _SEARCH_COLUMNS:
        return
    if db.execute(
        "SELECT 1 FROM conversations_fts WHERE conversation_id=? LIMIT 1", (cid,)
    ).fetchone():
        return
    title, workspace, project, modified = db.execute(
        "SELECT title,workspace_uris,project_id,last_modified_time "
        "FROM conversation_summaries WHERE conversation_id=?",
        (cid,),
    ).fetchone()
    # Desktop indexes display names so a project search finds every member,
    # even before the sidebar has opened its first imported conversation.
    first_uri = (workspace or "").partition(",")[0]
    folder_name = Path(unquote(urlsplit(first_uri).path)).name if first_uri else ""
    registry = dest.parent.parent.parent / "config" / "projects"
    target = registered_project(registry, project) if project and project != _GLOBAL else None
    modified_at = ag._parse_timestamp(modified)
    modified_ns = (
        int(modified_at.replace(microsecond=0).timestamp()) * 10**9 + modified_at.microsecond * 1000
    )
    insert = (
        f"INSERT INTO conversations_fts ({','.join(_SEARCH_COLUMNS)}) "
        f"VALUES ({','.join('?' for _ in _SEARCH_COLUMNS)})"
    )
    with closing(sqlite3.connect(dest.as_uri() + "?mode=ro", uri=True, timeout=5)) as source:
        source.execute("PRAGMA trusted_schema=OFF")
        source.execute("BEGIN")
        total, last = source.execute("SELECT count(*), max(idx) FROM steps").fetchone()
        if last is None:
            return
        metadata = source.execute("SELECT metadata FROM steps WHERE idx=?", (last,)).fetchone()[0]
        wire = ag._optional_bytes(ag._decode_message(metadata or b""), 1)
        stamp = ag._decode_message(wire or b"")
        seconds = ag._optional_varint(stamp, 1) or 0
        if seconds >= 1 << 63:
            seconds -= 1 << 64
        last_ns = seconds * 10**9 + (ag._optional_varint(stamp, 2) or 0)
        db.execute(
            insert,
            (
                cid,
                -1,
                0,
                0,
                modified_ns,
                total,
                last_ns,
                0,
                "",
                "",
                title,
                folder_name,
                target.name if target else "",
                "",
                "",
            ),
        )
        steps = source.execute(
            "SELECT idx,step_type,status,metadata,step_payload FROM steps WHERE step_format=0 "
            "AND status=? AND step_type IN (?,?) ORDER BY idx",
            (ag.STEP_STATUS_DONE, ag.STEP_TYPE_USER_INPUT, ag.STEP_TYPE_PLANNER_RESPONSE),
        )
        for chunk, rows in groupby(steps, key=lambda r: r[0] // _SEARCH_CHUNK_STEPS):
            bodies = (bytearray(), bytearray())
            offsets = ([], [])
            for row in rows:
                for event in ag._project_events((ag._StepRow(*row),)):
                    if event.kind != EventKind.MESSAGE or not event.text:
                        continue
                    role = 0 if event.role == Role.USER else 1
                    offsets[role].append((row[0], len(bodies[role])))
                    bodies[role].extend(event.text.encode())
                    bodies[role].append(10)
            if not any(bodies):
                continue
            start = chunk * _SEARCH_CHUNK_STEPS
            db.execute(
                insert,
                (
                    cid,
                    chunk,
                    start,
                    min(last, start + _SEARCH_CHUNK_STEPS - 1),
                    0,
                    0,
                    0,
                    0,
                    *(json.dumps(o, separators=(",", ":")).encode() for o in offsets),
                    "",
                    "",
                    "",
                    *(b.decode() for b in bodies),
                ),
            )


def _trajectory_id(
    conversation_id: str,
    source_id: str | None,
    title: str,
    project_id: str,
    messages: tuple[Event, ...],
    original_uris: tuple[str, ...] = (),
) -> str:
    # Empty folders keep the v1 global signature and do not depend on editable project settings.
    digest = hashlib.sha256(
        json.dumps([conversation_id, source_id, title, project_id, original_uris]).encode()
    )
    for event in messages:
        digest.update(
            json.dumps([event.role.value, event.timestamp, event.text], ensure_ascii=False).encode()
        )
    return str(uuid.UUID(bytes=digest.digest()[:16], version=4))


def _recorded_uris(data: bytes, *, summary: bool = False) -> tuple[str, ...]:
    fields = ag._decode_message(data)
    if summary:
        return tuple(
            ag._required_text(ag._decode_message(item), 1, "workspace")
            for item in ag._bytes_values(fields, 9)
        )
    return tuple(uri.decode() for uri in ag._bytes_values(fields, 7))


def _existing_trajectory(
    path: Path,
    conversation_id: str,
    trajectory_id: str,
    legacy_sign: Callable[[tuple[str, ...]], str],
    current_uris: tuple[str, ...],
    raw_summary: bytes | None,
) -> tuple[str, bytes | None] | None:
    if path.is_symlink() or not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        native = {
            r[0]
            for r in db.execute(
                "SELECT trajectory_id FROM trajectory_meta WHERE cascade_id=? "
                "AND trajectory_type=4 AND source=1",
                (conversation_id,),
            )
        }
        if not native:
            return None
        if trajectory_id in native and raw_summary is not None:
            return trajectory_id, None
        row = db.execute("SELECT data FROM trajectory_metadata_blob WHERE id='main'").fetchone()
        metadata = row[0] if row else None
        if trajectory_id in native:
            return trajectory_id, metadata
    # Older writers signed the ordered folder list. Treat the metadata only as
    # a candidate for that signature, never as proof that an import is ours.
    candidates = [current_uris]
    for data, summary in ((metadata, False), (raw_summary, True)):
        if isinstance(data, bytes):
            with suppress(SessionMigrateError, UnicodeError):
                candidates.append(_recorded_uris(data, summary=summary))
    for uris in dict.fromkeys(candidates):
        if uris and (match := legacy_sign(uris)) in native:
            return match, metadata
    return None


def default_import_title(title: str) -> str:
    return title.strip()[:120].rstrip() or "Codex"


def import_snapshot(
    session: Session,
    home: Path,
    *,
    title: str,
    project_id: str = "",
    workspace_uris: tuple[str, ...] = (),
) -> dict:
    """Use the same native identity for single and batch imports of a visible snapshot."""
    identity = json.dumps(
        ["session-migrate/desktop", session.session_id, session.source_sha256, project_id, title],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    conversation_id = str(uuid.UUID(bytes=hashlib.sha256(identity).digest()[:16], version=4))
    return create_desktop_conversation(
        session,
        home,
        conversation_id=conversation_id,
        title=title,
        project_id=project_id,
        workspace_uris=workspace_uris,
    )


def create_desktop_conversation(
    session: Session,
    home: Path,
    *,
    conversation_id: str,
    title: str,
    project_id: str = "",
    workspace_uris: tuple[str, ...] = (),
    timestamp: str | None = None,
) -> dict:
    """Import visible turns using a caller-stable new UUID. An identical retry keeps later edits."""
    ag._require_uuid4(conversation_id, "Antigravity Desktop conversation ID")
    if session.source_format != AgentFormat.CODEX or not title.strip():
        raise SessionMigrateError("请选择 Codex 会话并填写标题。")
    project_id = project_id or _GLOBAL
    uris = tuple(workspace_uris)
    for uri in uris:
        loc = urlsplit(uri)
        if (
            loc.scheme != "file"
            or loc.netloc not in ("", "localhost")
            or not loc.path.startswith("/")
        ):
            raise SessionMigrateError("请选择已注册的本地项目。")
    if project_id == _GLOBAL and uris:
        raise SessionMigrateError("全局会话不能带有项目目录。")

    messages = tuple(
        event
        for event in session.events
        if event.kind == EventKind.MESSAGE
        and event.role in (Role.USER, Role.ASSISTANT)
        and event.text
    )
    user_indices = [i for i, event in enumerate(messages) if event.role == Role.USER]
    if not user_indices:
        raise SessionMigrateError("该会话没有可导入的用户消息。")
    sign = partial(_trajectory_id, conversation_id, session.session_id, title, project_id, messages)
    trajectory_id = sign()
    home = home.expanduser().resolve()
    index = home / "conversation_summaries.db"
    directory = home / "conversations"
    dest = directory / (conversation_id + ".db")
    annotation = home / "annotations" / (conversation_id + ".pbtxt")
    if (
        index.is_symlink()
        or not index.is_file()
        or directory.is_symlink()
        or not directory.is_dir()
    ):
        raise SessionMigrateError("未找到已初始化的 Antigravity Desktop 历史。")

    now = valid_rfc3339(timestamp) or ag._utc_now()
    started = valid_rfc3339(session.started_at) or now
    cwd = Path(unquote(urlsplit(uris[0]).path)) if uris else home
    modified = ag._timestamp_proto(now, with_nanos=True)
    created = ag._timestamp_proto(started, with_nanos=True)
    varint, field, text = ag._field_varint, ag._field_bytes, ag._field_text

    def workspace_metadata(folders, project):
        workspaces = [text(1, uri) for uri in folders]
        metadata = b"".join(field(1, workspace) for workspace in workspaces)
        metadata += field(2, created) + text(6, conversation_id)
        metadata += b"".join(text(7, uri) for uri in folders) + text(18, project) + varint(25, 1)
        return workspaces, metadata

    workspaces, metadata = workspace_metadata(uris, project_id)
    preview = messages[user_indices[-1]].text[:16384]

    def raw_summary(tid: str) -> bytes:
        return (
            text(1, title)
            + varint(2, len(messages))
            + field(3, modified)
            + text(4, tid)
            + varint(5, 1)
            + field(7, created)
            + b"".join(field(9, w) for w in workspaces)
            + field(10, modified)
            + field(15, text(1, preview) + field(7, modified))
            + varint(16, user_indices[-1])
            + field(17, metadata)
            + varint(22, 4)
            + varint(28, 4)
        )

    encoded, _ = ag.serialize(
        replace(session, events=messages),
        session_id=conversation_id,
        trajectory_id=trajectory_id,
        desktop_display=True,
        cli_version="1.5.19",
        cwd=cwd,
        timestamp=started,
    )
    with tempfile.TemporaryDirectory(prefix="session-migrate-new-desktop-") as temp:
        stage = Path(temp) / "new.db"
        stage.write_bytes(encoded)
        with closing(sqlite3.connect(stage)) as donor, donor:
            donor.execute("UPDATE trajectory_meta SET source=1")
            donor.execute("UPDATE trajectory_metadata_blob SET data=? WHERE id='main'", (metadata,))
        data = stage.read_bytes()

    values = {
        "conversation_id": conversation_id,
        "title": title,
        "preview": preview,
        "step_count": len(messages),
        "last_modified_time": ag._parse_timestamp(now).isoformat(sep=" "),
        "workspace_uris": ",".join(uris),
        "status": "CASCADE_RUN_STATUS_IDLE",
        "source": "",
        "project_id": project_id,
        "last_user_input_time": ag._parse_timestamp(now).isoformat(sep=" "),
        "last_user_input_step_index": user_indices[-1],
        "app_data_dir": "antigravity",
        "raw_summary": raw_summary(trajectory_id),
    }
    result = dict(
        conversation_id=conversation_id, title=title, project_id=project_id, messages=len(messages)
    )
    try:
        with closing(sqlite3.connect(index.as_uri() + "?mode=rw", uri=True, timeout=10)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN IMMEDIATE")
            published = []
            try:
                table = db.execute("PRAGMA table_info(conversation_summaries)").fetchall()
                if not values.keys() <= {col[1] for col in table} or not any(
                    col[1] == "conversation_id" and col[5] == 1 for col in table
                ):
                    raise SessionMigrateError("Antigravity Desktop 历史索引结构不兼容。")
                row = db.execute(
                    "SELECT title,project_id,raw_summary FROM conversation_summaries "
                    "WHERE conversation_id=?",
                    (conversation_id,),
                ).fetchone()
                if row is not None or os.path.lexists(dest):
                    matched = _existing_trajectory(
                        dest, conversation_id, trajectory_id, sign, uris, row[2] if row else None
                    )
                    if matched is None:
                        raise SessionMigrateError(
                            "该会话 ID 已存在，但无法验证为此快照的导入。现有历史已保留。"
                        )
                    if row is not None:
                        _index_search(db, dest, conversation_id)
                        db.commit()
                        return {**result, "title": row[0], "project_id": row[1], "created": False}
                    # Recover a file published before an interrupted index commit.
                    tid, stored = matched
                    if not isinstance(stored, bytes):
                        raise SessionMigrateError("无法还原已有会话的项目元数据。现有历史已保留。")
                    fields = ag._decode_message(stored)
                    if ag._optional_text(fields, 6) != conversation_id:
                        raise SessionMigrateError("已有会话的项目元数据与会话编号不符。")
                    original_project = ag._required_text(fields, 18, "project")
                    original_uris = _recorded_uris(stored)
                    workspaces, metadata = workspace_metadata(original_uris, original_project)
                    values.update(
                        project_id=original_project,
                        workspace_uris=",".join(original_uris),
                        raw_summary=raw_summary(tid),
                    )
                    result["project_id"] = original_project
                else:
                    if annotation.parent.is_symlink() or os.path.lexists(annotation):
                        raise SessionMigrateError("该会话的原生注解已被占用。")
                    published.append((dest, write_private_atomic(dest, data)))
                db.execute(
                    f"INSERT INTO conversation_summaries ({','.join(values)}) "
                    f"VALUES ({','.join('?' for _ in values)})",
                    tuple(values.values()),
                )
                _index_search(db, dest, conversation_id)
                if published:
                    # Desktop rebuilds the sidebar title from a textproto annotation on open.
                    # Only a newly published conversation may acquire one here.
                    if annotation.parent.is_symlink():
                        raise SessionMigrateError("原生注解目录已发生变化。")
                    label = "title:" + json.dumps(title, ensure_ascii=False) + "\n"
                    published.append((annotation, write_private_atomic(annotation, label.encode())))
                db.commit()
            except BaseException:
                if published:
                    unpublished = db.in_transaction
                    if not unpublished:
                        # SQLite may roll back on its own. Another writer may then
                        # have recovered our file before we regain the index lock.
                        db.execute("BEGIN IMMEDIATE")
                        unpublished = (
                            db.execute(
                                "SELECT 1 FROM conversation_summaries WHERE conversation_id=?",
                                (conversation_id,),
                            ).fetchone()
                            is None
                        )
                    if unpublished:
                        for path, identity in reversed(published):
                            ag._unlink_if_same_file(path, identity)
                db.rollback()
                raise
    except (OSError, sqlite3.Error) as exc:
        raise SessionMigrateError("无法写入 Antigravity Desktop 历史。") from exc
    return {**result, "created": True}
