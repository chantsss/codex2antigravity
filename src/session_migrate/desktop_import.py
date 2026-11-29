"""Install staged Codex turns into one existing Antigravity Desktop placeholder."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from session_migrate.errors import SessionMigrateError
from session_migrate.formats.antigravity_desktop import STEP_TABLES, stage_codex_conversation
from session_migrate.jsonl import write_private_atomic
from session_migrate.model import Session


def _require_desktop_closed() -> None:
    if sys.platform != "darwin":
        raise SessionMigrateError("applying a Desktop import requires macOS")
    state = subprocess.run(
        ["/usr/bin/pgrep", "-u", str(os.getuid()), "-x", "Antigravity"], capture_output=True
    )
    if state.returncode == 0:
        raise SessionMigrateError("quit Antigravity Desktop before applying the import")
    if state.returncode != 1:
        raise SessionMigrateError("could not verify that Antigravity Desktop has exited")


def import_desktop_conversation(
    session: Session, slot: Path, *, placeholder: str, apply: bool, backup: Path | None
) -> dict[str, object]:
    if apply != (backup is not None):
        raise SessionMigrateError("--apply and --backup must be supplied together")
    if slot.is_symlink() or not slot.is_file():
        raise SessionMigrateError("--slot must identify a regular Desktop conversation database")
    if backup is not None and backup.resolve() in {
        Path(str(slot.resolve()) + suffix) for suffix in ("", "-wal", "-shm", "-journal")
    }:
        raise SessionMigrateError("choose a backup path separate from the database and its journal")
    result: dict[str, object] = {"conversation_id": slot.stem, "applied": False}
    with tempfile.TemporaryDirectory(prefix="session-migrate-desktop-") as directory:
        staged = Path(directory) / "staged.db"
        if not apply:
            result["messages"], _ = stage_codex_conversation(
                session, slot, staged, expected_placeholder_user=placeholder
            )
            return result

        assert backup is not None
        _require_desktop_closed()
        try:
            identity = slot.stat()
            uri = slot.resolve().as_uri() + "?mode=rw"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as target, target:
                target.execute("PRAGMA trusted_schema=OFF")
                # Readers can take a consistent snapshot while this writer
                # reservation prevents a second import or an intervening turn.
                target.execute("BEGIN IMMEDIATE")
                count, original = stage_codex_conversation(
                    session, slot, staged, expected_placeholder_user=placeholder
                )
                if slot.is_symlink() or not os.path.samestat(identity, slot.stat()):
                    raise SessionMigrateError("Desktop conversation path changed during import")
                write_private_atomic(backup, original)
                target.execute("ATTACH DATABASE ? AS staged", (staged.as_uri() + "?mode=ro",))
                for table in STEP_TABLES:
                    target.execute(f"DELETE FROM main.{table}")
                    target.execute(f"INSERT INTO main.{table} SELECT * FROM staged.{table}")
                _require_desktop_closed()
                if slot.is_symlink() or not os.path.samestat(identity, slot.stat()):
                    raise SessionMigrateError("Desktop conversation path changed during import")
            result.update(messages=count, applied=True, backup=str(backup.absolute()))
        except (sqlite3.Error, OSError) as exc:
            raise SessionMigrateError(f"could not apply Desktop import: {exc}") from exc
    return result
