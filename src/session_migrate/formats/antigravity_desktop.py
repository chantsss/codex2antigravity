"""Stage Codex text in a copy of an existing Antigravity Desktop conversation."""

from __future__ import annotations

import sqlite3
import tempfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from session_migrate.errors import SessionMigrateError
from session_migrate.formats import antigravity
from session_migrate.jsonl import write_private_atomic
from session_migrate.model import AgentFormat, EventKind, Role, Session

STEP_TABLES = (
    "steps",
    "gen_metadata",
    "executor_metadata",
    "parent_references",
    "battle_mode_infos",
)


def stage_codex_conversation(
    session: Session, slot_db: Path, output: Path, *, expected_placeholder_user: str
) -> tuple[int, bytes]:
    """Prepare a new SQLite file and return its message count and the original slot snapshot."""
    if session.source_format != AgentFormat.CODEX:
        raise SessionMigrateError("Desktop conversation staging requires a Codex source")
    if not expected_placeholder_user.strip():
        raise SessionMigrateError("the expected user message for the placeholder must be nonempty")
    messages = tuple(
        event
        for event in session.events
        if event.kind == EventKind.MESSAGE
        and event.role in {Role.USER, Role.ASSISTANT}
        and event.text
    )
    slot_bytes = antigravity.snapshot_database_bytes(slot_db)
    with tempfile.TemporaryDirectory(prefix="session-migrate-desktop-") as directory:
        stage = Path(directory) / "staged.db"
        stage.write_bytes(slot_bytes)
        try:
            with closing(sqlite3.connect(stage)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                antigravity._validate_conversation_schema(db)
                identities = db.execute(
                    "SELECT trajectory_id, cascade_id, trajectory_type, source FROM trajectory_meta"
                ).fetchall()
                if len(identities) != 1 or identities[0][1] != slot_db.stem:
                    raise SessionMigrateError(
                        "choose a single-trajectory slot named for its conversation ID"
                    )
                trajectory_id, conversation_id, trajectory_type, source = identities[0]
                if (trajectory_type, source) != (4, 1):
                    raise SessionMigrateError(
                        "slot is not a recognized Antigravity Desktop conversation"
                    )
                if not isinstance(trajectory_id, str):
                    raise SessionMigrateError("invalid Antigravity Desktop trajectory ID")
                user_rows = db.execute(
                    "SELECT idx, step_type, status, metadata, step_payload, step_format FROM steps "
                    "WHERE step_type=? ORDER BY idx LIMIT 2",
                    (antigravity.STEP_TYPE_USER_INPUT,),
                ).fetchall()
                if len(user_rows) != 1:
                    raise SessionMigrateError("slot must contain exactly one readable user message")
                _, _, _, metadata, payload, step_format = user_rows[0]
                if (
                    step_format != 0
                    or not isinstance(payload, bytes)
                    or (metadata is not None and not isinstance(metadata, bytes))
                ):
                    raise SessionMigrateError("slot contains an unsupported user message encoding")
                user_events = antigravity._project_events(
                    (antigravity._StepRow(*user_rows[0][:5]),)
                )
                user_texts = [e.text for e in user_events if e.kind == EventKind.MESSAGE]
                if user_texts != [expected_placeholder_user]:
                    raise SessionMigrateError("the placeholder user message does not match")
                encoded, _ = antigravity.serialize(
                    replace(session, events=messages),
                    session_id=conversation_id,
                    trajectory_id=trajectory_id,
                    desktop_display=True,
                    cwd=session.cwd or Path.cwd(),
                )
                # Use the slot's two IDs in *every step*. Keep both native identity
                # tables intact and discard runtime metadata tied to the old steps.
                with antigravity._database_from_bytes(encoded) as donor:
                    steps = donor.execute("SELECT * FROM steps ORDER BY idx")
                    marks = ",".join("?" for _ in steps.description)
                    db.execute("PRAGMA journal_mode=DELETE")
                    db.execute("PRAGMA secure_delete=ON")
                    with db:
                        for table in STEP_TABLES:
                            db.execute(f"DELETE FROM {table}")
                        db.executemany(f"INSERT INTO steps VALUES ({marks})", steps)
                if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise SessionMigrateError(
                        "staged Desktop conversation failed SQLite integrity check"
                    )
        except sqlite3.Error as exc:
            raise SessionMigrateError("cannot stage Antigravity Desktop conversation") from exc
        write_private_atomic(output, stage.read_bytes())
    return len(messages), slot_bytes
