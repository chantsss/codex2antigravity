import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest

from session_migrate import desktop_slot
from session_migrate.errors import SessionMigrateError
from session_migrate.formats import antigravity, codex
from session_migrate.model import EventKind, Role

PAGINATED = Path(__file__).parent / "fixtures" / "codex-0.153.4" / "paginated.jsonl"


def write_slot(home: Path, prompt: str, *, cid: str | None = None) -> Path:
    source = codex.parse(PAGINATED)
    events = tuple(
        replace(
            next(e for e in source.events if e.kind == EventKind.MESSAGE and e.role == role),
            text=text,
        )
        for role, text in ((Role.USER, prompt), (Role.ASSISTANT, "READY"))
    )
    cid = cid or str(uuid4())
    path = home / "conversations" / f"{cid}.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    data, _ = antigravity.serialize(
        replace(source, events=events), session_id=cid, cwd=home, desktop_display=True
    )
    path.write_bytes(data)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE trajectory_meta SET source=1")
    return path


def test_only_new_native_slots_with_a_matching_finished_reply_are_selected(tmp_path: Path) -> None:
    old = write_slot(tmp_path, "old")
    req = desktop_slot.new_slot_request("研究 & 原生迁移", tmp_path)
    assert req == desktop_slot.SlotRequest.from_dict(json.loads(json.dumps(req.to_dict())))
    write_slot(tmp_path, req.prompt, cid=old.stem)
    write_slot(tmp_path, f"A different user message mentioning {req.token}")
    assert desktop_slot.find_new_slot(req) is None
    slot = write_slot(tmp_path, req.prompt)
    with closing(sqlite3.connect(slot)) as db, db:
        db.execute("UPDATE steps SET status=1 WHERE step_type=15")
    assert desktop_slot.find_new_slot(req) is None
    with closing(sqlite3.connect(slot)) as db, db:
        db.execute("UPDATE steps SET status=3 WHERE step_type=15")
    assert desktop_slot.find_new_slot(req) == slot
    write_slot(tmp_path, req.prompt)
    with pytest.raises(SessionMigrateError, match="two chats"):
        desktop_slot.find_new_slot(req)


def test_request_round_trip_and_native_title_are_scoped_to_the_slot(tmp_path: Path) -> None:
    req = desktop_slot.new_slot_request("a\nb", tmp_path)
    assert req.title == "a b"
    assert req.token != desktop_slot.new_slot_request("a b", tmp_path).token
    with pytest.raises(SessionMigrateError):
        desktop_slot.SlotRequest.from_dict({**req.to_dict(), "existing": ["bad"]})
    slot = write_slot(tmp_path, req.prompt)
    assert desktop_slot.slot_title(slot) is None
    with closing(sqlite3.connect(tmp_path / "conversation_summaries.db")) as db, db:
        db.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT)")
        db.executemany(
            "INSERT INTO conversation_summaries VALUES (?,?)",
            [(str(uuid4()), "other title"), (slot.stem, "selected title")],
        )
    assert desktop_slot.slot_title(slot) == "selected title"


def test_app_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    mac = Mock(return_value="closed")
    monkeypatch.setattr(desktop_slot, "_mac", mac)
    assert not desktop_slot.quit_desktop()
    mac.return_value = "refused"
    with pytest.raises(SessionMigrateError, match="quit request"):
        desktop_slot.quit_desktop()
    mac.return_value = "requested"
    process = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(desktop_slot.subprocess, "run", process)
    with pytest.raises(SessionMigrateError, match="still running"):
        desktop_slot.quit_desktop(timeout=0)
    process.return_value.returncode = 1
    assert desktop_slot.quit_desktop()
    desktop_slot.reopen_desktop()
    mac.assert_called_with(["/usr/bin/open", "-b", "com.google.antigravity"], env=None)
