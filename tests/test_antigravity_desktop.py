import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from session_migrate.cli import main
from session_migrate.errors import SessionMigrateError
from session_migrate.formats import antigravity, codex
from session_migrate.formats.antigravity_desktop import stage_codex_conversation
from session_migrate.model import EventKind, Role

PAGINATED = Path(__file__).parent / "fixtures" / "codex-0.153.4" / "paginated.jsonl"
CID = "a1000000-0000-4000-8000-000000000001"
TID = "b2000000-0000-4000-8000-000000000002"
MARKER = "SYNTHETIC_PLACEHOLDER"


@pytest.fixture
def slot(tmp_path: Path) -> Path:
    source = codex.parse(PAGINATED)
    user = next(event for event in source.events if event.role == Role.USER and event.text)
    placeholder = replace(source, events=(replace(user, text=MARKER),))
    slot = tmp_path / f"{CID}.db"
    data, _ = antigravity.serialize(placeholder, session_id=CID, trajectory_id=TID, cwd=tmp_path)
    slot.write_bytes(data)
    with closing(sqlite3.connect(slot)) as db, db:
        db.execute("PRAGMA user_version=1")
        db.execute("UPDATE trajectory_meta SET source=1")
        db.execute("UPDATE trajectory_metadata_blob SET data=?", (b"opaque workspace binding",))
        db.execute("INSERT INTO gen_metadata VALUES (0, ?, 10)", (b"stale slot reply",))
    return slot


def test_stage_preserves_slot_and_replaces_only_message_history(tmp_path: Path, slot: Path) -> None:
    source = codex.parse(PAGINATED)
    original = slot.read_bytes()
    output = tmp_path / "staged" / slot.name
    count, backup = stage_codex_conversation(source, slot, output, expected_placeholder_user=MARKER)
    assert count == 4
    assert MARKER.encode() in backup
    assert slot.read_bytes() == original
    assert output.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(output)) as db:
        assert db.execute("SELECT trajectory_id,cascade_id FROM trajectory_meta").fetchall() == [
            (TID, CID)
        ]
        assert db.execute("SELECT data FROM trajectory_metadata_blob").fetchone() == (
            b"opaque workspace binding",
        )
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM gen_metadata").fetchone() == (0,)
        rows = [
            antigravity._StepRow(*row)
            for row in db.execute(
                "SELECT idx,step_type,status,metadata,step_payload FROM steps ORDER BY idx"
            )
        ]
        for row in rows:
            meta = antigravity._decode_message(row.metadata)
            assert antigravity._step_timestamp(row.metadata)
            assert antigravity._optional_text(meta, 12)
            assert antigravity._optional_varint(meta, 3) == (4 if row.step_type == 14 else 2)
            outer = antigravity._decode_message(row.payload)
            payload = antigravity._decode_message(
                antigravity._required_bytes(outer, 19 if row.step_type == 14 else 20, "message")
            )
            if row.step_type == 14:
                item = antigravity._decode_message(
                    antigravity._required_bytes(payload, 3, "user item")
                )
                assert antigravity._optional_text(item, 1) == antigravity._optional_text(payload, 2)
            else:
                assert antigravity._optional_text(payload, 1) == antigravity._optional_text(
                    payload, 8
                )
        assert all(TID.encode() in row.metadata and CID.encode() in row.metadata for row in rows)
        assert [
            (e.role, e.text)
            for e in antigravity._project_events(rows)
            if e.kind == EventKind.MESSAGE
        ] == [(e.role, e.text) for e in source.events if e.kind == EventKind.MESSAGE]
    assert b"SYNTHETIC_PLACEHOLDER" not in output.read_bytes()
    with pytest.raises(SessionMigrateError, match="refusing to overwrite"):
        stage_codex_conversation(source, slot, slot, expected_placeholder_user=MARKER)
    assert slot.read_bytes() == original
    with pytest.raises(SessionMigrateError, match="does not match"):
        stage_codex_conversation(
            source, slot, tmp_path / "wrong.db", expected_placeholder_user="wrong"
        )
    assert not (tmp_path / "wrong.db").exists()


def test_desktop_import_cli_preview_apply_and_backup(
    tmp_path: Path, slot: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("session_migrate.desktop_import._require_desktop_closed", lambda: None)
    args = ["desktop-import", str(PAGINATED), "--slot", str(slot), "--placeholder", MARKER]
    original = slot.read_bytes()
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "applied": False,
        "messages": 4,
        "conversation_id": CID,
    }
    assert slot.read_bytes() == original

    collision = tmp_path / "existing.db"
    collision.write_bytes(b"keep")
    assert main([*args, "--apply", "--backup", str(collision)]) == 2
    assert slot.read_bytes() == original
    assert collision.read_bytes() == b"keep"
    capsys.readouterr()

    backup = tmp_path / "backup.db"
    assert main([*args, "--apply", "--backup", str(backup)]) == 0
    assert json.loads(capsys.readouterr().out)["applied"]
    assert backup.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(slot)) as written:
        assert written.execute("SELECT step_type FROM steps ORDER BY idx").fetchall() == [
            (14,),
            (15,),
            (14,),
            (15,),
        ]
    assert main([*args, "--apply", "--backup", str(tmp_path / "retry.db")]) == 2
    assert not (tmp_path / "retry.db").exists()
    with closing(sqlite3.connect(backup)) as saved, closing(sqlite3.connect(slot)) as target:
        saved.backup(target)
        assert target.execute("SELECT count(*) FROM steps").fetchone() == (1,)
    assert main(args) == 0


def test_rejects_database_with_wrong_slot_id(tmp_path: Path) -> None:
    session = codex.parse(PAGINATED)
    data, _ = antigravity.serialize(session, session_id=CID, trajectory_id=TID, cwd=tmp_path)
    wrong = tmp_path / f"{TID}.db"
    wrong.write_bytes(data)
    output = tmp_path / "new.db"
    with pytest.raises(SessionMigrateError, match="conversation ID"):
        stage_codex_conversation(session, wrong, output, expected_placeholder_user=MARKER)
    assert not output.exists()


def test_desktop_preserves_fractional_pre_epoch_message_time(tmp_path: Path, slot: Path) -> None:
    source = codex.parse(PAGINATED)
    timestamp = "1969-12-31T23:59:59.500000Z"
    source = replace(
        source,
        started_at=timestamp,
        events=tuple(replace(event, timestamp=timestamp) for event in source.events),
    )
    output = tmp_path / "early.db"
    stage_codex_conversation(source, slot, output, expected_placeholder_user=MARKER)
    with closing(sqlite3.connect(output)) as db:
        stamps = [
            antigravity._step_timestamp(row[0]) for row in db.execute("SELECT metadata FROM steps")
        ]
    assert stamps == [timestamp] * 4
