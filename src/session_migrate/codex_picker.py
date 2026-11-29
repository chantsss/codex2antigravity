"""Local Codex thread selection and text snapshots for Desktop history import."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from session_migrate.errors import JsonlError, SessionMigrateError
from session_migrate.formats import codex
from session_migrate.jsonl import (
    DEFAULT_MAX_RECORD_BYTES,
    DEFAULT_MAX_RECORDS,
    DEFAULT_MAX_TOTAL_BYTES,
    encode_jsonl,
    iter_jsonl,
    write_private_atomic,
)
from session_migrate.model import AgentFormat, Event, EventKind, Provenance, Role, Session

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_FILENAME = re.compile(rf"rollout-.+?-({_UUID})(?:_({_UUID}))?\.jsonl(?:\.zst)?\Z", re.I)
# Native histories include tool output, images and discarded provider context.
# The transferable text snapshot still uses the ordinary JSONL size limit.
_MAX_ROLLOUT_BYTES = 1024 * 1024 * 1024


@dataclass(frozen=True)
class CodexChoice:
    session_id: str
    title: str
    cwd: str
    updated_at: str
    archived: bool
    project_id: str | None = None


def _paths(home: Path, thread_id: str = "*") -> dict[str, dict[str, Path]]:
    files: dict[str, dict[str, Path]] = defaultdict(dict)
    pattern = f"rollout-*-{thread_id}*.jsonl*" if thread_id != "*" else "rollout-*.jsonl*"
    for store in (home / "sessions", home / "archived_sessions"):
        for path in store.rglob(pattern):
            match = _FILENAME.fullmatch(path.name)
            if match is None or path.is_symlink() or not path.resolve().is_relative_to(store):
                continue
            thread, segment = match.groups()
            if thread_id != "*" and thread.lower() != thread_id:
                continue
            key = (segment or thread).lower()
            if key in files[thread.lower()]:
                other = files[thread.lower()][key]
                if path == Path(str(other) + ".zst"):
                    continue
                if other == Path(str(path) + ".zst"):
                    files[thread.lower()][key] = path
                    continue
                # An ambiguous backup must not supersede a native file on disk.
                if thread_id != "*":
                    raise SessionMigrateError(
                        "duplicate Codex rollout ID in the active/archive store"
                    )
                continue
            files[thread.lower()][key] = path
    return files


def _state_database(home: Path) -> Path | None:
    databases = [
        (int(m[1]), path)
        for path in home.glob("state_*.sqlite")
        if (m := re.fullmatch(r"state_(\d+)\.sqlite", path.name)) and not path.is_symlink()
    ]
    return max(databases)[1] if databases else None


def _indexed(home: Path, selected: str | None = None) -> dict[str, sqlite3.Row]:
    database = _state_database(home)
    if database is None:
        return {}
    try:
        uri = database.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            columns = {c[1] for c in db.execute("PRAGMA table_info(threads)")}
            if not {"id", "rollout_path"} <= columns:
                return {}
            fields = [
                f if f in columns else f"NULL AS {f}"
                for f in (
                    "id",
                    "rollout_path",
                    "project_id",
                    "name",
                    "title",
                    "cwd",
                    "archived",
                    "source",
                    "thread_source",
                    "agent_role",
                    "recency_at_ms",
                    "updated_at_ms",
                    "updated_at",
                )
            ]
            query = "SELECT " + ",".join(fields) + " FROM threads"
            if selected is not None:
                query += " WHERE id=?"
            return {
                str(r["id"]).lower(): r for r in db.execute(query, (selected,) if selected else ())
            }
    except sqlite3.Error as exc:
        raise SessionMigrateError(
            "cannot read the Codex session index; retry after Codex is ready"
        ) from exc


def _lines(path: Path, end: int | None = None) -> Iterator[bytes]:
    """Read a bounded physical prefix; Codex offsets refer to uncompressed JSONL."""
    process = None
    try:
        if path.suffix == ".zst":
            zstd = shutil.which("zstd") or shutil.which(
                "zstd", path="/opt/homebrew/bin:/usr/local/bin"
            )
            if not zstd:
                raise SessionMigrateError(
                    "this archived Codex rollout requires the zstd executable"
                )
            process = subprocess.Popen(
                [zstd, "-qdc", "--", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
            stream = process.stdout
            assert stream is not None
            length = end
        else:
            stream = path.open("rb")
            length = os.fstat(stream.fileno()).st_size if end is None else end
        with stream:
            pos = 0
            while length is None or pos < length:
                cap = DEFAULT_MAX_RECORD_BYTES + 1
                raw = stream.readline(cap if length is None else min(length - pos, cap))
                if not raw:
                    if length is not None or (process is not None and process.wait() != 0):
                        raise SessionMigrateError("missing or unreadable Codex rollout prefix")
                    break
                pos += len(raw)
                if len(raw) >= cap or pos > _MAX_ROLLOUT_BYTES:
                    raise SessionMigrateError("Codex rollout exceeds the size limit")
                if end is not None and not raw.endswith(b"\n"):
                    raise SessionMigrateError("Codex parent byte offset cuts a record")
                yield raw
    except OSError as exc:
        raise SessionMigrateError("cannot open Codex rollout") from exc
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
            process.wait()


def _header(path: Path) -> dict:
    with closing(_lines(path)) as lines:
        raw = next(lines, b"")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise SessionMigrateError("invalid Codex rollout header") from exc
    if (
        not isinstance(value, dict)
        or value.get("type") != "session_meta"
        or not isinstance(value.get("payload"), dict)
    ):
        raise SessionMigrateError("missing Codex rollout session metadata")
    return value


def _is_subagent(source: object) -> bool:
    return "subagent" in str(source).lower() or "sub_agent" in str(source).lower()


def list_codex_sessions(home: Path, *, include_missing: bool = False) -> list[CodexChoice]:
    """List names, projects and dates without reading any conversation bodies."""
    home = home.expanduser().resolve()
    rows = _indexed(home)
    names = {}
    title_index = home / "session_index.jsonl"
    if title_index.is_file() and not title_index.is_symlink():
        try:
            for item in iter_jsonl(title_index):
                record = item.value
                if isinstance(record.get("id"), str) and isinstance(record.get("thread_name"), str):
                    names[record["id"].lower()] = record["thread_name"]
        except JsonlError:
            # An actively appended optional name index may have a partial tail.
            pass
    result = []
    found = _paths(home)
    if include_missing:
        for thread in rows:
            if re.fullmatch(_UUID, thread, re.I):
                found.setdefault(thread, {})
    for thread, files in found.items():
        row = rows.get(thread)
        path = max(files.values(), key=lambda p: p.name, default=None)
        try:
            if row:
                if (
                    row["agent_role"]
                    or _is_subagent(row["source"])
                    or _is_subagent(row["thread_source"])
                ):
                    continue
                name = row["name"] or names.get(thread) or row["title"]
                cwd = row["cwd"]
                project_id = row["project_id"]
                archived = (
                    bool(row["archived"])
                    if row["archived"] is not None
                    else path is not None and path.is_relative_to(home / "archived_sessions")
                )
                ms = row["recency_at_ms"] or row["updated_at_ms"]
                stamp = ms / 1000 if ms else row["updated_at"]
            else:
                assert path is not None
                if path.suffix == ".zst":
                    # Keep archives discoverable by their indexed title even on hosts
                    # without a decompressor. No folder membership is inferred here.
                    try:
                        meta = _header(path)["payload"]
                    except SessionMigrateError:
                        meta = {}
                else:
                    meta = _header(path)["payload"]
                if (
                    _is_subagent(meta.get("source"))
                    or _is_subagent(meta.get("thread_source"))
                    or meta.get("agent_role")
                    or meta.get("subagent_history_start_ordinal") is not None
                ):
                    continue
                name = names.get(thread)
                cwd = meta.get("cwd")
                project_id = meta.get("project_id")
                archived = path.is_relative_to(home / "archived_sessions")
                stamp = None
            if stamp is None:
                stamp = path.stat().st_mtime if path is not None else 0
            date = datetime.fromtimestamp(stamp, tz=UTC).isoformat()
        except (OSError, ValueError, TypeError, SessionMigrateError):
            # One stale/unreadable rollout must not hide the other choices.
            continue
        result.append(
            CodexChoice(
                thread,
                str(name or thread),
                str(cwd or ""),
                date,
                archived,
                project_id if isinstance(project_id, str) and project_id else None,
            )
        )
    return sorted(result, key=lambda e: (e.updated_at, e.session_id), reverse=True)


def _visible(event: Event) -> bool:
    return (
        event.kind == EventKind.MESSAGE
        and event.role in (Role.USER, Role.ASSISTANT)
        and bool(event.text)
    )


def _parent_segment(owner: str, segment: str, header: dict) -> tuple[str, str, int] | None:
    meta = header["payload"]
    base = meta.get("history_base")
    if base is None:
        return None
    if not isinstance(base, dict) or not isinstance(base.get("thread_id"), str):
        raise SessionMigrateError("invalid Codex history_base")
    # history_base.thread_id names the physical rollout, even across thread forks.
    parent = base["thread_id"].lower()
    ordinal, end = base.get("end_ordinal_exclusive"), base.get("end_byte_offset")
    if (
        not re.fullmatch(_UUID, parent)
        or type(ordinal) is not int
        or type(end) is not int
        or min(ordinal, end) < 0
        or header.get("ordinal") != ordinal
    ):
        raise SessionMigrateError("invalid Codex parent byte or ordinal boundary")
    fork_parent = meta.get("forked_from_id")
    if fork_parent is not None:
        fork_cut = meta.get("forked_from_ordinal_exclusive")
        if type(fork_cut) is int and fork_cut == ordinal:
            if (
                not isinstance(fork_parent, str)
                or not re.fullmatch(_UUID, fork_parent)
                or fork_parent == owner
            ):
                raise SessionMigrateError("Codex 分叉记录中的父会话 ID 无效。")
            owner = fork_parent
        elif segment == owner:
            raise SessionMigrateError("Codex 分叉起点与父分段边界不一致。")
        # Later segments can retain the original fork metadata at an earlier ordinal.
    return owner, parent, end


def load_codex_session(home: Path, session_id: str) -> Session:
    """Snapshot the selected branch, including the exact prefixes inherited at forks."""
    home = home.expanduser().resolve()
    thread = session_id.lower()
    if not re.fullmatch(_UUID, thread):
        raise SessionMigrateError("invalid Codex thread ID")
    files = _paths(home, thread).get(thread, {})
    if not files:
        raise SessionMigrateError("the selected Codex rollout is no longer in its store")

    def header_for(owner: str, path: Path) -> dict:
        header = _header(path)
        meta = header["payload"]
        if (
            (meta.get("id") or meta.get("session_id")) != owner
            or ("session_id" in meta and meta["session_id"] != owner)
            or _is_subagent(meta.get("source"))
            or _is_subagent(meta.get("thread_source"))
            or meta.get("subagent_history_start_ordinal") is not None
        ):
            raise SessionMigrateError(
                "Codex rollout identity or thread type does not match the selection"
            )
        return header

    def main_thread(owner: str) -> sqlite3.Row | None:
        entry = _indexed(home, owner).get(owner)
        if entry and (
            entry["agent_role"]
            or _is_subagent(entry["source"])
            or _is_subagent(entry["thread_source"])
        ):
            raise SessionMigrateError("select a main Codex thread")
        return entry

    row = main_thread(thread)
    current = None
    if row and row["rollout_path"]:
        active = Path(row["rollout_path"]).expanduser()
        current = next((key for key, path in files.items() if path == active), None)
        if current is None:
            # Codex keeps the logical basename across archive moves and compression.
            old_name = _FILENAME.fullmatch(active.name)
            if old_name and old_name[1].lower() == thread:
                old_key = (old_name[2] or old_name[1]).lower()
                current = old_key if old_key in files else None
            if current is None:
                raise SessionMigrateError(
                    "Codex's selected rollout is missing; cannot identify its active branch"
                )
    if current is None:
        parents = set()
        for key, path in files.items():
            parent = _parent_segment(thread, key, header_for(thread, path))
            if parent is not None and parent[0] == thread:
                parents.add(parent[1])
        leaves = files.keys() - parents
        if len(leaves) != 1:
            raise SessionMigrateError(
                "ambiguous Codex branches; open the intended chat in Codex and retry"
            )
        current = leaves.pop()
    tip = files[current]
    owner = thread
    chain = []
    seen = set()
    end = None
    while True:
        if (owner, current) in seen:
            raise SessionMigrateError("Codex 历史分段相互引用，无法还原会话。")
        seen.add((owner, current))
        header = header_for(owner, files[current])
        chain.append((files[current], header, end))
        if owner == thread:
            selected_root = header
        parent = _parent_segment(owner, current, header)
        if parent is None:
            break
        parent_owner, current, end = parent
        if parent_owner != owner:
            owner = parent_owner
            main_thread(owner)
            files = _paths(home, owner).get(owner, {})
        if current not in files:
            raise SessionMigrateError("在本机 Codex 历史和归档中找不到该会话引用的上一段记录。")

    root = chain[-1][1]
    mode = root["payload"].get("history_mode") or "legacy"
    if mode not in {"legacy", "paginated"} or (mode == "legacy" and len(chain) != 1):
        raise SessionMigrateError("unsupported Codex history mode")
    events: list[Event] = []
    legacy_provider: list[Event] = []
    digest = hashlib.sha256()
    total = 0
    text_bytes = 0
    ordinal = 0
    for path, header, end in reversed(chain):
        if (header["payload"].get("history_mode") or "legacy") != mode:
            raise SessionMigrateError("inconsistent Codex history modes")
        with closing(_lines(path, end)) as lines:
            for index, raw in enumerate(lines):
                total += len(raw)
                if total > _MAX_ROLLOUT_BYTES or ordinal >= DEFAULT_MAX_RECORDS:
                    raise SessionMigrateError("Codex rollout exceeds the size limit")
                try:
                    record = json.loads(raw)
                except (ValueError, UnicodeError) as exc:
                    raise SessionMigrateError(
                        "incomplete or invalid Codex rollout; retry after the turn finishes"
                    ) from exc
                if not isinstance(record, dict):
                    raise SessionMigrateError("invalid Codex rollout record")
                if (index == 0 and record != header) or (
                    index > 0 and record.get("type") == "session_meta"
                ):
                    raise SessionMigrateError("Codex rollout metadata changed during import")
                digest.update(raw)
                if mode == "paginated" and (
                    type(record.get("ordinal")) is not int or record["ordinal"] != ordinal
                ):
                    raise SessionMigrateError(
                        "Codex parent byte offset and logical ordinals disagree"
                    )
                prov = Provenance(ordinal, record.get("type"))
                ordinal += 1
                payload = record.get("payload")
                if not isinstance(payload, dict):
                    continue
                ts = record.get("timestamp")
                target = events
                if (
                    mode == "paginated"
                    and record.get("type") == "event_msg"
                    and payload.get("type") == "item_completed"
                ):
                    item = payload.get("item")
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "AgentMessage" and item.get("phase") not in (
                        None,
                        "commentary",
                        "final_answer",
                    ):
                        continue
                    new_events = codex._paginated_completed_item_events(payload, ts, prov)
                elif (
                    mode == "legacy"
                    and record.get("type") == "event_msg"
                    and payload.get("type") in {"user_message", "agent_message"}
                ):
                    text = payload.get("message")
                    if not isinstance(text, str) or not text:
                        continue
                    role = Role.USER if payload["type"] == "user_message" else Role.ASSISTANT
                    new_events = (
                        Event(EventKind.MESSAGE, prov, role=role, timestamp=ts, text=text),
                    )
                elif (
                    mode == "legacy"
                    and record.get("type") == "response_item"
                    and payload.get("type") == "message"
                    and payload.get("channel") in (None, "final", "commentary")
                    and payload.get("phase") in (None, "final_answer", "commentary")
                ):
                    new_events = codex._response_item_events(payload, ts, prov)
                    target = legacy_provider
                else:
                    continue
                for event in new_events:
                    if _visible(event):
                        text_bytes += len(event.text.encode("utf-8"))
                        if text_bytes > DEFAULT_MAX_TOTAL_BYTES:
                            raise SessionMigrateError("可迁移的 Codex 对话文字超过大小限制。")
                        target.append(event)
    if legacy_provider:
        ui_roles = {e.role for e in events}
        events.extend(e for e in legacy_provider if e.role not in ui_roles)
        events.sort(key=lambda e: e.provenance.record_index)
    if not any(e.role == Role.USER for e in events):
        raise SessionMigrateError("the selected Codex thread has no user message text")
    meta = selected_root["payload"]
    return Session(
        source_format=AgentFormat.CODEX,
        source_path=tip,
        source_sha256=digest.hexdigest(),
        session_id=thread,
        cwd=Path(meta["cwd"]) if isinstance(meta.get("cwd"), str) else None,
        started_at=meta.get("timestamp") or selected_root.get("timestamp"),
        cli_version=meta.get("cli_version"),
        model=None,
        title=(row["name"] or row["title"]) if row else None,
        events=tuple(events),
        raw_record_count=ordinal,
    )


def export_codex_session(home: Path, session_id: str, output: Path) -> int:
    """Create a private, standalone Codex rollout containing only the visible text."""
    session = load_codex_session(home, session_id)
    header = {
        "id": session.session_id,
        "timestamp": session.started_at,
        "cli_version": session.cli_version,
    }
    if session.cwd:
        header["cwd"] = str(session.cwd)
    records = [{"type": "session_meta", "payload": header, "timestamp": session.started_at}]
    for event in session.events:
        kind = "user_message" if event.role == Role.USER else "agent_message"
        records.append(
            {
                "type": "event_msg",
                "timestamp": event.timestamp,
                "payload": {"type": kind, "message": event.text},
            }
        )
    write_private_atomic(output, encode_jsonl(records))
    return len(session.events)
