"""Locate one new Desktop conversation by a user-approved, one-time prompt."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from session_migrate.errors import SessionMigrateError
from session_migrate.formats import antigravity
from session_migrate.model import EventKind, Role

_BUNDLE = "com.google.antigravity"
PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


def _is_id(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class SlotRequest:
    home: Path
    title: str
    token: str
    existing: frozenset[str]

    @property
    def prompt(self) -> str:
        title = json.dumps(self.title, ensure_ascii=False)
        return (
            f"请只回复 READY，不要调用工具。Codex 会话标题为 {title}。本次导入编号为 {self.token}。"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "home": str(self.home),
            "title": self.title,
            "token": self.token,
            "existing": sorted(self.existing),
        }

    @classmethod
    def from_dict(cls, value: object) -> SlotRequest:
        if isinstance(value, dict):
            home, title, token, existing = (
                value.get(key) for key in ("home", "title", "token", "existing")
            )
            if (
                isinstance(home, str)
                and Path(home).is_absolute()
                and isinstance(title, str)
                and 0 < len(title) <= 120
                and isinstance(token, str)
                and len(token) == 32
                and all(c in "0123456789abcdef" for c in token)
                and isinstance(existing, list)
                and all(_is_id(item) for item in existing)
            ):
                return cls(Path(home), title, token, frozenset(existing))
        raise SessionMigrateError("invalid Desktop import request")


def _slots(home: Path, exclude: frozenset[str] = frozenset()) -> dict[str, Path]:
    directory = home / "conversations"
    try:
        paths = list(directory.iterdir())
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise SessionMigrateError("could not list the Desktop conversations directory") from exc
    return {
        p.stem: p
        for p in paths
        if p.suffix == ".db"
        and p.stem not in exclude
        and _is_id(p.stem)
        and not p.is_symlink()
        and p.is_file()
    }


def new_slot_request(title: str, home: Path | None = None) -> SlotRequest:
    root = (home or Path.home() / ".gemini" / "antigravity").expanduser().absolute()
    single_line = " ".join(title.split())[:120] or "Codex"
    return SlotRequest(root, single_line, secrets.token_hex(16), frozenset(_slots(root)))


def _matches_slot(path: Path, request: SlotRequest) -> bool | None:
    """None for another chat, False for our pending prompt, True after its reply."""
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            # Skip other new conversations without fetching their messages into Python.
            user = db.execute(
                "SELECT idx,step_type,status,metadata,step_payload FROM steps "
                "WHERE step_type=? AND step_format=0 AND instr(step_payload,?)>0 LIMIT 1",
                (antigravity.STEP_TYPE_USER_INPUT, request.token.encode()),
            ).fetchone()
            if user is None:
                return None
            identities = db.execute("SELECT cascade_id,trajectory_type,source FROM trajectory_meta")
            if identities.fetchall() != [(path.stem, 4, 1)]:
                return None
            events = antigravity._project_events((antigravity._StepRow(*user),))
            if [e.text for e in events if e.kind == EventKind.MESSAGE] != [request.prompt]:
                return None
            user_count = db.execute(
                "SELECT count(*) FROM steps WHERE step_type=?", (antigravity.STEP_TYPE_USER_INPUT,)
            ).fetchone()
            if user_count != (1,):
                raise SessionMigrateError(
                    "the placeholder has another user turn; start a new import"
                )
            reply = db.execute(
                "SELECT idx,step_type,status,metadata,step_payload FROM steps "
                "WHERE step_type=? AND idx>? AND step_format=0 ORDER BY idx DESC LIMIT 1",
                (antigravity.STEP_TYPE_PLANNER_RESPONSE, user[0]),
            ).fetchone()
            if reply is None or reply[2] != antigravity.STEP_STATUS_DONE:
                return False
            events = antigravity._project_events((antigravity._StepRow(*reply),))
            return any(
                e.kind == EventKind.MESSAGE and e.role == Role.ASSISTANT and e.text for e in events
            )
    except sqlite3.Error:
        # A directory entry can precede the schema or the commit that registers
        # the first turn. Polling will see the completed transaction later.
        return None


def find_new_slot(request: SlotRequest) -> Path | None:
    found = []
    for path in _slots(request.home, request.existing).values():
        ready = _matches_slot(path, request)
        if ready is not None:
            found.append((path, ready))
    if len(found) > 1:
        raise SessionMigrateError("the same import prompt appears in two chats; start a new import")
    return found[0][0] if found and found[0][1] else None


def slot_title(slot: Path) -> str | None:
    """Return the native picker title for this one verified conversation."""
    if not _is_id(slot.stem):
        return None
    index = slot.parent.parent / "conversation_summaries.db"
    try:
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            row = db.execute(
                "SELECT title FROM conversation_summaries WHERE conversation_id=? LIMIT 1",
                (slot.stem,),
            ).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row and isinstance(row[0], str) and row[0] else None


def _mac(args: list[str], *, env: dict[str, str] | None = None) -> str:
    if sys.platform != "darwin":
        raise SessionMigrateError("this action requires Antigravity Desktop on macOS")
    try:
        return subprocess.run(
            args, check=True, capture_output=True, text=True, timeout=10, env=env
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise SessionMigrateError(
            "macOS could not complete the Antigravity Desktop action"
        ) from exc


def quit_desktop(timeout: float = 20) -> bool:
    """Request a normal Cocoa quit. The caller obtains confirmation before calling."""
    result = _mac(
        [
            "/usr/bin/osascript",
            "-l",
            "JavaScript",
            "-e",
            'ObjC.import("AppKit"); function run() { '
            "const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier"
            f'("{_BUNDLE}"); '
            'if (Number(apps.count) === 0) return "closed"; '
            "for (let i=0; i<apps.count; i++) { "
            'if (!apps.objectAtIndex(i).terminate) return "refused"; } '
            'return "requested"; }',
        ]
    )
    if result == "closed":
        return False
    if result != "requested":
        raise SessionMigrateError("Antigravity Desktop did not accept the quit request")
    deadline = time.monotonic() + timeout
    while True:
        state = subprocess.run(
            ["/usr/bin/pgrep", "-u", str(os.getuid()), "-x", "Antigravity"], capture_output=True
        )
        if state.returncode == 1:
            return True
        if state.returncode != 0 or time.monotonic() >= deadline:
            raise SessionMigrateError("Desktop is still running; finish its quit dialog and retry")
        time.sleep(0.25)


def reopen_desktop(proxy_env: dict[str, str] | None = None) -> None:
    # open passes its environment to the new app. Older jobs have no snapshot.
    env = None
    if proxy_env is not None:
        env = os.environ.copy()
        for key in PROXY_ENV_KEYS:
            env.pop(key, None)
            if key in proxy_env:
                env[key] = proxy_env[key]
    _mac(["/usr/bin/open", "-b", _BUNDLE], env=env)
