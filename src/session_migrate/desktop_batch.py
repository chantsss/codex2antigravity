"""Durable project imports. Each worker holds one private visible-text snapshot at a time."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from session_migrate import desktop_sidebar_refresh
from session_migrate.codex_picker import export_codex_session
from session_migrate.conversion import load_session
from session_migrate.desktop_create import default_import_title, import_snapshot
from session_migrate.errors import SessionMigrateError
from session_migrate.model import AgentFormat

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, phase TEXT NOT NULL, updated REAL NOT NULL,
    source_home TEXT NOT NULL, desktop_home TEXT NOT NULL, project_id TEXT NOT NULL,
    workspace_uris TEXT NOT NULL, source_project TEXT NOT NULL, message TEXT NOT NULL DEFAULT '',
    sidebar_requested INTEGER NOT NULL DEFAULT 0, sidebar_pending INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tickets (ticket TEXT PRIMARY KEY, job TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
    job TEXT NOT NULL, seq INTEGER NOT NULL, sid TEXT NOT NULL, title TEXT NOT NULL,
    phase TEXT NOT NULL DEFAULT 'pending', message TEXT NOT NULL DEFAULT '',
    destination_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(job,seq), UNIQUE(job,sid)
);
CREATE INDEX IF NOT EXISTS items_phase ON items(job,phase,seq);
"""


@contextmanager
def _database(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = root / "batches.sqlite"
    os.close(os.open(file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
    with closing(sqlite3.connect(file, timeout=10, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.executescript(_SCHEMA)
        additions = (
            ("jobs", "sidebar_requested", "INTEGER NOT NULL DEFAULT 0"),
            ("jobs", "sidebar_pending", "INTEGER NOT NULL DEFAULT 0"),
            ("items", "destination_id", "TEXT NOT NULL DEFAULT ''"),
        )
        if any(
            name not in {c[1] for c in db.execute(f"PRAGMA table_info({table})")}
            for table, name, _ in additions
        ):
            # Two Desktop/plugin processes can encounter the old ledger simultaneously.
            with db:
                db.execute("BEGIN IMMEDIATE")
                for table, name, declaration in additions:
                    if name not in {c[1] for c in db.execute(f"PRAGMA table_info({table})")}:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        yield db


def _uuid(value: str) -> str:
    try:
        if value == str(uuid.UUID(value)):
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise SessionMigrateError("无效的会话或任务编号。")


@contextmanager
def _worker_lock(root: Path, job: str):
    path = root / (job + ".lock")
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+b") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def _phase(root: Path, record: sqlite3.Row) -> str:
    phase = record["phase"]
    if phase == "sidebar_error":
        return "error"
    if phase in ("running", "refreshing") or (
        phase == "queued" and time.time() - record["updated"] > 60
    ):
        with _worker_lock(root, record["id"]) as free:
            if free:
                return "interrupted"
    return "running" if phase == "refreshing" else phase


def _launch(root: Path, job: str) -> None:
    command = [sys.executable, "-m", "session_migrate.desktop_batch", str(root), job]
    if sys.platform == "darwin":
        label = f"local.session-migrate.batch.{uuid.uuid4()}"
        subprocess.run(
            ["/bin/launchctl", "submit", "-l", label, "--", *command, label],
            check=True,
            capture_output=True,
            timeout=8,
        )
    else:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def _dispatch(root: Path, job: str, refresh_sidebar: bool) -> None:
    try:
        if refresh_sidebar:
            desktop_sidebar_refresh.prepare_reopen(root, job)
        _launch(root, job)
    except (OSError, subprocess.SubprocessError, SessionMigrateError):
        if refresh_sidebar:
            desktop_sidebar_refresh.discard_reopen(root, job)
        with _database(root) as db:
            db.execute(
                "UPDATE jobs SET phase='error', message=? WHERE id=? AND phase='queued'",
                ("后台导入未能启动，请重试。", job),
            )


def start(
    root: Path,
    *,
    ticket: str,
    members: list[tuple[str, str]],
    source_home: Path,
    desktop_home: Path,
    project_id: str,
    workspace_uris: tuple[str, ...] = (),
    source_project: str = "",
    refresh_sidebar: bool = False,
) -> dict:
    _uuid(ticket)
    entries = [(_uuid(sid), default_import_title(title)) for sid, title in members]
    if len({sid for sid, _ in entries}) != len(entries):
        raise SessionMigrateError("项目预览包含重复的会话。")
    source, desktop = str(source_home.resolve()), str(desktop_home.resolve())
    spec = [source, desktop, project_id, workspace_uris, source_project, sorted(entries)]
    if refresh_sidebar:
        spec.append("refresh-sidebar")
    fingerprint = hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()
    launch = False
    with _database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            "SELECT j.id,j.fingerprint FROM tickets t JOIN jobs j ON j.id=t.job WHERE ticket=?",
            (ticket,),
        ).fetchone()
        if previous:
            if previous["fingerprint"] != fingerprint:
                raise SessionMigrateError("此项目预览已用于其他导入。")
            job = previous["id"]
        else:
            other = db.execute(
                "SELECT id FROM jobs WHERE fingerprint=? "
                "AND phase IN ('queued','running','refreshing') LIMIT 1",
                (fingerprint,),
            ).fetchone()
            job = other["id"] if other else str(uuid.uuid4())
            if not other:
                db.execute(
                    "INSERT INTO jobs(id,fingerprint,phase,updated,source_home,desktop_home,"
                    "project_id,workspace_uris,source_project,sidebar_requested) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        job,
                        fingerprint,
                        "queued" if entries else "done",
                        time.time(),
                        source,
                        desktop,
                        project_id,
                        json.dumps(workspace_uris),
                        source_project,
                        int(refresh_sidebar),
                    ),
                )
                db.executemany(
                    "INSERT INTO items(job,seq,sid,title) VALUES(?,?,?,?)",
                    ((job, seq, sid, title) for seq, (sid, title) in enumerate(entries)),
                )
                launch = bool(entries)
            db.execute("INSERT INTO tickets VALUES(?,?)", (ticket, job))
        db.commit()
    if launch:
        _dispatch(root, job, refresh_sidebar)
    return status(root, job)


def status(root: Path, job: str = "", *, error_offset: int = 0) -> dict:
    if job:
        _uuid(job)
    with _database(root) as db:
        db.execute("BEGIN")
        record = (
            db.execute("SELECT * FROM jobs WHERE id=?", (job,))
            if job
            else db.execute("SELECT * FROM jobs ORDER BY rowid DESC LIMIT 1")
        ).fetchone()
        if record is None:
            if job:
                raise SessionMigrateError("找不到这个批量导入任务。")
            return {"phase": "idle"}
        job = record["id"]
        phase = _phase(root, record)
        counts = dict(
            db.execute("SELECT phase,count(*) FROM items WHERE job=? GROUP BY phase", (job,))
        )
        current = db.execute(
            "SELECT title FROM items WHERE job=? AND phase='running' LIMIT 1", (job,)
        ).fetchone()
        errors = [
            dict(row)
            for row in db.execute(
                "SELECT sid AS session_id,title,message FROM items WHERE job=? AND phase='failed' "
                "ORDER BY seq LIMIT 50 OFFSET ?",
                (job, max(0, error_offset)),
            )
        ]
        return dict(
            job=job,
            phase=phase,
            source_project=record["source_project"],
            project_id=record["project_id"],
            sidebar_requested=bool(record["sidebar_requested"]),
            sidebar_confirmed=bool(
                record["sidebar_requested"]
                and phase in ("done", "partial")
                and (counts.get("created") or counts.get("existing"))
            ),
            total=sum(counts.values()),
            created=counts.get("created", 0),
            existing=counts.get("existing", 0),
            failed=counts.get("failed", 0),
            pending=counts.get("pending", 0) + counts.get("running", 0),
            current_title=current[0] if current else "",
            errors=errors,
            message=record["message"],
        )


def retry(root: Path, job: str) -> dict:
    _uuid(job)
    launch = False
    with _database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        record = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if record is None:
            raise SessionMigrateError("找不到这个批量导入任务。")
        if _phase(root, record) in ("partial", "error", "interrupted"):
            if not record["sidebar_pending"]:
                db.execute(
                    "UPDATE items SET phase='pending',message='' WHERE job=? AND phase='failed'",
                    (job,),
                )
            db.execute(
                "UPDATE jobs SET phase='queued',updated=?,message='' WHERE id=?", (time.time(), job)
            )
            launch = True
        db.commit()
    if launch:
        _dispatch(root, job, bool(record["sidebar_requested"]))
    return status(root, job)


def _import_member(record: sqlite3.Row, item: sqlite3.Row, path: Path) -> tuple[str, str]:
    # A complete, atomically published snapshot survives a crash between the
    # native commit and our item checkpoint, even if the Codex source changes.
    if item["phase"] != "running" or not path.is_file():
        path.unlink(missing_ok=True)
        export_codex_session(Path(record["source_home"]), item["sid"], path)
    session = load_session(path, AgentFormat.CODEX)
    if session.session_id != item["sid"]:
        raise SessionMigrateError("源快照与所选会话编号不符。")
    result = import_snapshot(
        session,
        Path(record["desktop_home"]),
        title=item["title"],
        project_id=record["project_id"],
        workspace_uris=tuple(json.loads(record["workspace_uris"])),
    )
    if record["sidebar_requested"] and result["project_id"] != (
        record["project_id"] or "outside-of-project"
    ):
        raise SessionMigrateError("会话已被移到其他项目，已保留原历史。")
    return ("created" if result["created"] else "existing"), _uuid(result["conversation_id"])


def work(root: Path, job: str) -> None:
    _uuid(job)
    with _worker_lock(root, job) as acquired:
        if not acquired:
            return
        with _database(root) as db:
            record = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            if not record or record["phase"] not in ("queued", "running", "refreshing"):
                return
            db.execute("UPDATE jobs SET phase='running',updated=? WHERE id=?", (time.time(), job))
            try:
                phase = _run(db, root, record)
                message = ""
            except SessionMigrateError as exc:
                phase = "sidebar_error"
                message = "会话已写入，侧栏刷新未完成。重试将只刷新侧栏。" + str(exc)[:360]
            except (OSError, sqlite3.Error):
                phase = "error"
                message = "后台无法读写导入进度，请检查本地磁盘后重试。"
            finally:
                if record["sidebar_requested"]:
                    desktop_sidebar_refresh.discard_reopen(root, job)
            db.execute(
                "UPDATE jobs SET phase=?,updated=?,message=?,"
                "sidebar_pending=CASE WHEN ? THEN 0 ELSE sidebar_pending END WHERE id=?",
                (phase, time.time(), message, phase in ("done", "partial"), job),
            )


def _run(db: sqlite3.Connection, root: Path, record: sqlite3.Row) -> str:
    job = record["id"]
    stage = root / (job + ".work")
    stage.mkdir(mode=0o700, exist_ok=True)
    item = db.execute("SELECT * FROM items WHERE job=? AND phase='running'", (job,)).fetchone()
    for old in stage.iterdir():
        if not item or old.name != item["sid"] + ".jsonl":
            old.unlink()
    while True:
        if item is None:
            item = db.execute(
                "SELECT * FROM items WHERE job=? AND phase='pending' ORDER BY seq LIMIT 1",
                (job,),
            ).fetchone()
        if not item:
            break
        seq = item["seq"]
        path = stage / (item["sid"] + ".jsonl")
        db.execute("UPDATE items SET phase='running' WHERE job=? AND seq=?", (job, seq))
        try:
            outcome, dest = _import_member(record, item, path)
            message = ""
        except Exception as exc:
            outcome, dest = "failed", ""
            message = (
                str(exc)[:500]
                if isinstance(exc, SessionMigrateError)
                else "读取快照或写入本地历史失败。"
            )
        db.execute(
            "UPDATE items SET phase=?,message=?,destination_id=? WHERE job=? AND seq=?",
            (outcome, message, dest, job, seq),
        )
        path.unlink(missing_ok=True)
        item = None
    failed = db.execute(
        "SELECT count(*) FROM items WHERE job=? AND phase='failed'", (job,)
    ).fetchone()[0]
    shutil.rmtree(stage)
    if record["sidebar_requested"]:
        ids = [
            row[0]
            for row in db.execute(
                "SELECT destination_id FROM items WHERE job=? "
                "AND phase IN ('created','existing') ORDER BY seq",
                (job,),
            )
        ]
        if ids:
            db.execute(
                "UPDATE jobs SET phase='refreshing',sidebar_pending=1,"
                "updated=?,message=? WHERE id=?",
                (time.time(), "正在刷新 Antigravity 侧栏。", job),
            )
            desktop_sidebar_refresh.refresh_for_batch(
                root, job, Path(record["desktop_home"]), record["project_id"], ids
            )
    return "partial" if failed else "done"


if __name__ == "__main__":
    try:
        work(Path(sys.argv[1]), sys.argv[2])
    finally:
        if sys.platform == "darwin" and len(sys.argv) == 4:
            os.execl("/bin/launchctl", "launchctl", "remove", sys.argv[3])
