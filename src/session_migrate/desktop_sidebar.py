"""Check and, while Desktop is closed, register specified imports in its sidebar cache."""

from __future__ import annotations

import os
import plistlib
import sqlite3
import subprocess
import sys
import time
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from session_migrate.errors import SessionMigrateError
from session_migrate.formats import antigravity as ag

_CACHE = "agyhub_summaries_proto.pb"
_ROOT = "app_data_dir='antigravity' AND parent_conversation_id='' AND nesting_depth=0"


class _DesktopStillRunning(SessionMigrateError):
    pass


def _require_closed(home: Path) -> None:
    if sys.platform != "darwin":
        raise SessionMigrateError("侧栏登记仅支持 macOS。")
    try:
        listing = subprocess.run(
            ["/bin/ps", "-U", str(os.getuid()), "-o", "comm="],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise SessionMigrateError("无法确认 Antigravity Desktop 已完全退出。") from exc
    for line in listing.splitlines():
        executable = Path(line.strip())
        name = executable.name.casefold()
        active = name == "antigravity" or executable.is_relative_to(home / "bin")
        if not active and name.startswith(("language_server", "antigravity helper", "agyhub")):
            for bundle in executable.parents:
                if bundle.suffix.lower() != ".app":
                    continue
                if bundle.name.casefold() == "antigravity.app":
                    active = True
                    break
                try:
                    with (bundle / "Contents/Info.plist").open("rb") as info:
                        bundle_id = plistlib.load(info).get("CFBundleIdentifier", "").lower()
                except (OSError, ValueError, plistlib.InvalidFileException):
                    continue
                if bundle_id == "com.google.antigravity" or bundle_id.startswith(
                    "com.google.antigravity."
                ):
                    active = True
                    break
        if active:
            raise _DesktopStillRunning(
                "请正常退出 Antigravity Desktop，并等后台服务退出后再登记侧栏。"
            )


def wait_for_desktop_exit(home: Path, timeout: float = 15) -> None:
    """Allow helpers to finish after the main app accepts its normal quit request."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            _require_closed(home)
        except _DesktopStillRunning:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)
        else:
            return


def _keys(data: bytes) -> set[str]:
    found = set()
    for item in ag._decode_message(data):
        if item.number != 1:
            continue
        if item.wire_type != 2 or not isinstance(item.value, bytes):
            raise SessionMigrateError("无法识别侧栏缓存条目。")
        entry = ag._decode_message(item.value)
        key = ag._required_text(entry, 1, "sidebar key")
        # Validate the protobuf envelope without decoding titles, previews or other strings.
        ag._decode_message(ag._required_bytes(entry, 2, "sidebar summary"))
        if key in found:
            raise SessionMigrateError("侧栏缓存包含重复条目。")
        found.add(key)
    return found


def _targets(conversation_ids: Sequence[str]) -> list[str]:
    ids = list(dict.fromkeys(conversation_ids))
    for cid in ids:
        ag._require_uuid4(cid, "Antigravity Desktop conversation ID")
    return ids


def _report(
    state: str, ids: list[str], *, existing=0, missing=(), unavailable=(), can_sync=False, added=0
):
    return dict(
        state=state,
        total=len(ids),
        existing=existing,
        missing=len(missing),
        missing_ids=list(missing),
        unavailable_ids=list(unavailable),
        can_sync=can_sync,
        added=added,
    )


def _inspect(db: sqlite3.Connection, home: Path, project: str, ids: list[str]):
    cache = home / _CACHE
    try:
        previous, identity = ag._summary_cache_snapshot(cache)
        cached = _keys(previous or b"")
    except (OSError, SessionMigrateError):
        return _report("cache_invalid", ids), None, None

    eligible = set()
    for offset in range(0, len(ids), 400):
        group = ids[offset : offset + 400]
        matches = db.execute(
            "SELECT conversation_id,typeof(raw_summary)='blob' AND length(raw_summary)>0 "
            f"FROM conversation_summaries WHERE {_ROOT} AND project_id=? "
            f"AND conversation_id IN ({','.join('?' for _ in group)})",
            (project, *group),
        )
        for cid, has_raw in matches:
            path = home / "conversations" / (cid + ".db")
            if cid in cached or (
                has_raw
                and path.is_file()
                and not path.is_symlink()
                and not path.parent.is_symlink()
            ):
                eligible.add(cid)
    missing = [cid for cid in ids if cid in eligible and cid not in cached]
    unavailable = [cid for cid in ids if cid not in eligible]
    state = "unavailable" if unavailable else ("ready" if previous else "cache_missing")
    allowed = bool(missing) and not unavailable
    if not previous and allowed:
        # An absent cache gives no baseline for the other projects in a shared store.
        count = db.execute(f"SELECT count(*) FROM conversation_summaries WHERE {_ROOT}").fetchone()[
            0
        ]
        allowed = count == len(eligible)
    return (
        _report(
            state,
            ids,
            existing=len(eligible) - len(missing),
            missing=missing,
            unavailable=unavailable,
            can_sync=allowed,
        ),
        previous,
        identity,
    )


def _index(home: Path, mode: str):
    index = home / "conversation_summaries.db"
    if index.is_symlink() or not index.is_file():
        raise SessionMigrateError("无法读取该 Antigravity Desktop 的历史索引。")
    db = sqlite3.connect(index.as_uri() + "?mode=" + mode, uri=True, timeout=5)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def missing_sidebar_entries(home: Path, project_id: str, conversation_ids: Sequence[str]) -> dict:
    """Read the persisted cache; an open Desktop process may have newer state in memory."""
    ids = _targets(conversation_ids)
    if not ids:
        return _report("empty", ids)
    home = home.expanduser().resolve()
    try:
        with closing(_index(home, "ro")) as db:
            db.execute("BEGIN")
            report, _, _ = _inspect(db, home, project_id or "outside-of-project", ids)
            return report
    except (OSError, sqlite3.Error, SessionMigrateError):
        return _report("unavailable", ids, unavailable=ids)


def _entry(db: sqlite3.Connection, home: Path, project: str, cid: str) -> bytes:
    row = db.execute(
        f"SELECT raw_summary FROM conversation_summaries WHERE {_ROOT} AND project_id=? "
        "AND conversation_id=?",
        (project, cid),
    ).fetchone()
    if not row or not isinstance(row[0], bytes):
        raise SessionMigrateError("所选会话缺少原生摘要，侧栏缓存未写入。")
    fields = ag._decode_message(row[0])
    tid = ag._required_text(fields, 4, "sidebar trajectory")
    meta = ag._decode_message(ag._required_bytes(fields, 17, "sidebar trajectory metadata"))
    path = home / "conversations" / (cid + ".db")
    if (
        ag._optional_text(meta, 6) != cid
        or ag._optional_text(meta, 18) != project
        or path.parent.is_symlink()
        or path.is_symlink()
        or not path.is_file()
    ):
        raise SessionMigrateError("所选会话的原生摘要、项目或本地文件不匹配。")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as target:
        target.execute("PRAGMA trusted_schema=OFF")
        if not target.execute(
            "SELECT 1 FROM trajectory_meta WHERE trajectory_id=? AND cascade_id=? "
            "AND trajectory_type=4 AND source=1",
            (tid, cid),
        ).fetchone():
            raise SessionMigrateError("所选会话的原生轨迹不匹配，侧栏缓存未写入。")
    return ag._field_bytes(1, ag._field_text(1, cid) + ag._field_bytes(2, row[0]))


def sync_project_sidebar(home: Path, project_id: str, conversation_ids: Sequence[str]) -> dict:
    """Append only absent requested entries, preserving every byte of existing entries."""
    ids = _targets(conversation_ids)
    if not ids:
        return _report("empty", ids)
    home = home.expanduser().resolve()
    project = project_id or "outside-of-project"
    _require_closed(home)
    try:
        with closing(_index(home, "rw")) as db:
            db.execute("BEGIN IMMEDIATE")
            report, previous, identity = _inspect(db, home, project, ids)
            if report["state"] == "cache_invalid":
                raise SessionMigrateError("侧栏缓存损坏或正在变化，原文件已保留。")
            if report["unavailable_ids"]:
                raise SessionMigrateError("部分会话已移动或不在所选项目中，侧栏缓存未写入。")
            if not report["missing"]:
                return report
            if not report["can_sync"]:
                raise SessionMigrateError("当前缺少完整的原生侧栏缓存，不能只登记这个项目。")
            appended = bytearray(previous or b"")
            for cid in report["missing_ids"]:
                appended.extend(_entry(db, home, project, cid))
                if len(appended) > ag.MAX_NATIVE_BYTES:
                    raise SessionMigrateError("侧栏缓存超过大小限制，原文件已保留。")
            _require_closed(home)
            ag._replace_summary_cache(home / _CACHE, bytes(appended), identity)
            return _report("ready", ids, existing=len(ids), added=report["missing"])
    except (OSError, sqlite3.Error) as exc:
        raise SessionMigrateError("无法安全登记到 Antigravity Desktop 侧栏。") from exc
