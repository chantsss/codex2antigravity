import hashlib
import json
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from test_desktop_create import init_store

from session_migrate import desktop_batch as batch
from session_migrate.codex_picker import export_codex_session
from session_migrate.conversion import load_session
from session_migrate.desktop_create import default_import_title, import_snapshot
from session_migrate.errors import SessionMigrateError
from session_migrate.jsonl import encode_jsonl
from session_migrate.model import AgentFormat


def seed(home, sid, text):
    folder = home / "sessions/2026/11/29"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"rollout-2026-11-29T12-00-00-{sid}.jsonl"
    records = [
        {"type": "session_meta", "payload": {"id": sid, "cwd": "/example"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": text}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "Synthetic reply"}},
    ]
    path.write_bytes(encode_jsonl(records))
    return path


@pytest.fixture
def paths(tmp_path, monkeypatch):
    root = tmp_path / "batch"
    source = tmp_path / "codex"
    target = tmp_path / "desktop"
    init_store(target)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    launched = []
    monkeypatch.setattr(batch, "_launch", lambda _, job: launched.append(job))
    options = dict(source_home=source, desktop_home=target, project_id="", source_project="Example")
    return root, options, launched


def start(root, options, members, ticket=None):
    return batch.start(root, **options, ticket=ticket or str(uuid4()), members=members)


def test_empty_project_and_duplicate_preview_are_durable(paths):
    root, options, launched = paths
    assert batch.status(root) == {"phase": "idle"}
    ticket = str(uuid4())
    empty = start(root, options, [], ticket)
    assert empty["phase"] == "done" and empty["total"] == 0
    assert batch.status(root) == start(root, options, [], ticket) == batch.retry(root, empty["job"])
    assert not launched
    sid = str(uuid4())
    with pytest.raises(SessionMigrateError):
        start(root, options, [(sid, "changed preview")], ticket)
    with pytest.raises(SessionMigrateError):
        start(root, options, [(sid, "A"), (sid, "B")])
    assert (root / "batches.sqlite").stat().st_mode & 0o777 == 0o600


def test_bulk_single_identity_partial_repair_and_new_source_revision(paths, tmp_path, monkeypatch):
    root, options, launched = paths
    source, target = options["source_home"], options["desktop_home"]
    good, broken, last = [str(uuid4()) for _ in range(3)]
    raw_title = "   " + "🧪" * 121 + "  "
    seed(source, good, "protected private text")
    seed(source, last, "private final text")
    snapshot = tmp_path / "single.jsonl"
    export_codex_session(source, good, snapshot)
    single = import_snapshot(
        load_session(snapshot, AgentFormat.CODEX), target, title=default_import_title(raw_title)
    )
    assert single["created"]
    located = target / "conversations" / (single["conversation_id"] + ".db")
    with closing(sqlite3.connect(located)) as db, db:
        db.execute("INSERT INTO executor_metadata VALUES(2,X'77')")
    native_bytes = located.read_bytes()
    members = [(good, raw_title), (broken, "Missing"), (last, "Last")]
    token, other_token = str(uuid4()), str(uuid4())
    with ThreadPoolExecutor(2) as executor:
        a, b = executor.map(lambda t: start(root, options, members, t), (token, other_token))
    job = a["job"]
    assert a["job"] == b["job"] and launched == [job] and a["phase"] == "queued"
    entered, release = threading.Event(), threading.Event()
    original = batch._import_member
    seen = []

    def observe(record, item, path):
        seen.append(item["sid"])
        assert not list(path.parent.glob("*.jsonl"))
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
        return original(record, item, path)

    monkeypatch.setattr(batch, "_import_member", observe)
    with ThreadPoolExecutor(2) as executor:
        first_worker = executor.submit(batch.work, root, job)
        assert entered.wait(10)
        assert batch.status(root)["phase"] == "running"
        assert batch.status(root)["current_title"] == "🧪" * 120
        executor.submit(batch.work, root, job).result(timeout=5)
        assert batch.retry(root, job)["phase"] == "running" and launched == [job]
        release.set()
        first_worker.result(timeout=15)
    partial = batch.status(root, job)
    assert (partial["phase"], partial["existing"], partial["created"], partial["failed"]) == (
        "partial",
        1,
        1,
        1,
    )
    assert partial["errors"][0]["session_id"] == broken and partial["errors"][0]["message"]
    assert seen == [good, broken, last]
    assert not list(root.glob("*.work"))
    seed(source, broken, "repaired member")
    assert batch.retry(root, job)["phase"] == "queued"
    batch.work(root, job)
    done = batch.status(root, job)
    assert done["phase"] == "done" and (done["created"], done["existing"], done["failed"]) == (
        2,
        1,
        0,
    )
    assert seen == [good, broken, last, broken]
    assert start(root, options, members, other_token) == done
    assert located.read_bytes() == native_bytes
    assert b"protected private text" not in (root / "batches.sqlite").read_bytes()
    seed(source, good, "changed after preview")
    new_job = start(root, options, members)["job"]
    assert new_job != job
    batch.work(root, new_job)
    revised = batch.status(root)
    assert (revised["created"], revised["existing"], revised["failed"]) == (1, 2, 0)
    assert located.read_bytes() == native_bytes
    assert len(list((target / "conversations").glob("*.db"))) == 4


def test_worker_can_resume_committed_item_after_process_exit_and_source_changes(paths):
    root, options, _ = paths
    sid = str(uuid4())
    seed(options["source_home"], sid, "first version")
    job = start(root, options, [(sid, "Retry")])["job"]
    crash = """
import os,sys
from pathlib import Path
from session_migrate import desktop_batch as b
original=b.import_snapshot
def exit_after_native_commit(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(41)
b.import_snapshot=exit_after_native_commit
b.work(Path(sys.argv[1]), sys.argv[2])
"""
    assert subprocess.run([sys.executable, "-c", crash, str(root), job]).returncode == 41
    assert batch.status(root, job)["phase"] == "interrupted"
    retained = list(root.glob("*.work/*.jsonl"))
    assert len(retained) == 1 and retained[0].stat().st_mode & 0o777 == 0o600
    seed(options["source_home"], sid, "updated in the meantime")
    assert batch.retry(root, job)["phase"] == "queued"
    subprocess.run(
        [sys.executable, "-m", "session_migrate.desktop_batch", str(root), job], check=True
    )
    code = """
import json, sys
from pathlib import Path
from session_migrate.desktop_batch import status
print(json.dumps(status(Path(sys.argv[1]))))
"""
    latest = json.loads(subprocess.check_output([sys.executable, "-c", code, str(root)]))
    assert (latest["job"], latest["phase"], latest["existing"]) == (job, "done", 1)
    assert len(list((options["desktop_home"] / "conversations").glob("*.db"))) == 1
    assert not retained[0].exists()


def test_dispatch_failure_recovers_and_large_failure_lists_are_pageable(paths, monkeypatch):
    root, options, _ = paths
    members = [(str(uuid4()), f"Missing {i}") for i in range(55)]

    def unavailable(*_):
        raise OSError("synthetic launch failure")

    monkeypatch.setattr(batch, "_launch", unavailable)
    error = start(root, options, members)
    assert error["phase"] == "error" and error["message"]
    monkeypatch.setattr(batch, "_launch", lambda *args: None)
    assert batch.retry(root, error["job"])["phase"] == "queued"
    batch.work(root, error["job"])
    first = batch.status(root)
    last = batch.status(root, error["job"], error_offset=50)
    assert first["failed"] == last["failed"] == 55
    assert [e["session_id"] for e in first["errors"] + last["errors"]] == [s for s, _ in members]


def test_workspace_io_failure_is_reported_and_recoverable(paths):
    root, options, _ = paths
    sid = str(uuid4())
    seed(options["source_home"], sid, "disk test")
    job = start(root, options, [(sid, "Disk")])["job"]
    stage = root / (job + ".work")
    stage.write_text("unexpected file")
    batch.work(root, job)
    state = batch.status(root, job)
    assert (state["phase"], state["pending"]) == ("error", 1) and state["message"]
    assert stage.read_text() == "unexpected file"
    stage.unlink()
    assert batch.retry(root, job)["phase"] == "queued"
    batch.work(root, job)
    assert batch.status(root)["created"] == 1


def test_macos_dispatch_hands_over_to_launchd_with_only_worker_arguments(tmp_path, monkeypatch):
    calls = []
    job = str(uuid4())
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    batch._launch(tmp_path, job)
    (command,) = calls
    assert command[:3] == ["/bin/launchctl", "submit", "-l"]
    assert command[3].startswith("local.session-migrate.batch.")
    assert command[4:] == [
        "--",
        sys.executable,
        "-m",
        "session_migrate.desktop_batch",
        str(tmp_path),
        job,
        command[3],
    ]


@pytest.fixture
def sidebar(monkeypatch):
    events = []

    def prepare(root, job):
        events.append(("prepare", job))
        (root / (job + ".handoff")).write_text("synthetic")

    def discard(root, job):
        events.append(("discard", job))
        (root / (job + ".handoff")).unlink(missing_ok=True)

    def refresh(root, job, target, project_id, ids):
        assert batch.status(root, job)["phase"] == "running"
        assert not batch.status(root, job)["sidebar_confirmed"]
        assert (root / (job + ".handoff")).is_file()
        assert all((target / "conversations" / (cid + ".db")).is_file() for cid in ids)
        events.append(("refresh", list(ids)))

    monkeypatch.setattr(batch.desktop_sidebar_refresh, "prepare_reopen", prepare)
    monkeypatch.setattr(batch.desktop_sidebar_refresh, "discard_reopen", discard)
    monkeypatch.setattr(batch.desktop_sidebar_refresh, "refresh_for_batch", refresh)
    return events


def test_sidebar_is_opt_in_and_refresh_failure_can_retry_without_reimport(
    paths, sidebar, monkeypatch
):
    root, options, launched = paths
    ids = [str(uuid4()), str(uuid4())]
    seed(options["source_home"], ids[0], "synthetic")
    members = [(sid, "title") for sid in ids]
    legacy = start(root, options, members)
    optin = {**options, "refresh_sidebar": True}
    with ThreadPoolExecutor(2) as executor:
        a, b = executor.map(lambda _: start(root, optin, members), range(2))
    job = a["job"]
    assert job == b["job"] != legacy["job"]
    assert (a["sidebar_requested"], legacy["sidebar_requested"]) == (True, False)
    assert launched == [legacy["job"], job]
    assert sidebar == [("prepare", job)]

    calls = []
    import_member = batch._import_member

    def track_member(record, item, path):
        calls.append(item["sid"])
        return import_member(record, item, path)

    saved_refresh = batch.desktop_sidebar_refresh.refresh_for_batch

    def failure(*args):
        saved_refresh(*args)
        raise SessionMigrateError("synthetic refresh failure")

    monkeypatch.setattr(batch, "_import_member", track_member)
    monkeypatch.setattr(batch.desktop_sidebar_refresh, "refresh_for_batch", failure)
    batch.work(root, job)
    error = batch.status(root, job)
    assert (error["phase"], error["created"], error["failed"], error["sidebar_confirmed"]) == (
        "error",
        1,
        1,
        False,
    )
    assert "只刷新侧栏" in error["message"]
    first_refresh = sidebar[1]
    assert first_refresh[0] == "refresh" and len(first_refresh[1]) == 1
    assert sidebar[-1] == ("discard", job) and not list(root.glob("*.handoff"))
    assert calls == ids
    with closing(sqlite3.connect(root / "batches.sqlite")) as db:
        assert db.execute(
            "SELECT destination_id FROM items WHERE job=? ORDER BY seq", (job,)
        ).fetchall() == [(first_refresh[1][0],), ("",)]

    seed(options["source_home"], ids[1], "now fixed")
    with monkeypatch.context() as m:

        def temporarily_unavailable(*_):
            raise OSError("retry could not launch")

        m.setattr(batch, "_launch", temporarily_unavailable)
        assert batch.retry(root, job)["phase"] == "error"
        assert not list(root.glob("*.handoff"))
    monkeypatch.setattr(batch.desktop_sidebar_refresh, "refresh_for_batch", saved_refresh)
    assert batch.retry(root, job)["phase"] == "queued"
    batch.work(root, job)
    partial = batch.status(root, job)
    assert (partial["phase"], partial["sidebar_confirmed"]) == ("partial", True)
    assert calls == ids
    assert sidebar[-3:] == [("prepare", job), first_refresh, ("discard", job)]
    batch.retry(root, job)
    batch.work(root, job)
    done = batch.status(root, job)
    assert done["phase"] == "done" and done["sidebar_confirmed"]
    assert calls == [*ids, ids[1]] and len(sidebar[-2][1]) == 2
    assert not list(root.glob("*.handoff"))


def test_explicit_empty_all_failed_and_launch_failure_leave_no_handoff(paths, sidebar, monkeypatch):
    root, opts, _ = paths
    opts = {**opts, "refresh_sidebar": True}
    empty = start(root, opts, [])
    assert empty["phase"] == "done" and not empty["sidebar_confirmed"] and sidebar == []
    missing = start(root, opts, [(str(uuid4()), "missing")])["job"]
    batch.work(root, missing)
    assert sidebar == [("prepare", missing), ("discard", missing)]
    assert batch.status(root, missing)["failed"] == 1

    def unavailable(*_):
        raise OSError("unavailable")

    monkeypatch.setattr(batch, "_launch", unavailable)
    result = start(root, opts, [(str(uuid4()), "cannot dispatch")])
    assert result["phase"] == "error"
    assert sidebar[-2:] == [("prepare", result["job"]), ("discard", result["job"])]
    assert not list(root.glob("*.handoff"))


def test_existing_chat_moved_elsewhere_is_not_returned_as_sidebar_member(paths, sidebar, tmp_path):
    root, opts, _ = paths
    sids = [str(uuid4()), str(uuid4())]
    for sid in sids:
        seed(opts["source_home"], sid, "synthetic")
    snapshot = tmp_path / "selected.jsonl"
    export_codex_session(opts["source_home"], sids[0], snapshot)
    target = opts["desktop_home"]
    first = import_snapshot(load_session(snapshot, AgentFormat.CODEX), target, title="title")
    moved_id = first["conversation_id"]
    original = (target / "conversations" / (moved_id + ".db")).read_bytes()
    with closing(sqlite3.connect(target / "conversation_summaries.db")) as db, db:
        db.execute(
            "UPDATE conversation_summaries SET project_id='moved' WHERE conversation_id=?",
            (moved_id,),
        )
    job = start(root, {**opts, "refresh_sidebar": True}, [(s, "title") for s in sids])["job"]
    batch.work(root, job)
    status = batch.status(root, job)
    assert status["phase"] == "partial" and status["failed"] == 1 and status["sidebar_confirmed"]
    assert "移到其他项目" in status["errors"][0]["message"]
    assert status["errors"][0]["session_id"] == sids[0] and len(sidebar[-2][1]) == 1
    assert moved_id not in sidebar[-2][1]
    assert (target / "conversations" / (moved_id + ".db")).read_bytes() == original
    with closing(sqlite3.connect(target / "conversation_summaries.db")) as db:
        assert db.execute(
            "SELECT project_id FROM conversation_summaries WHERE conversation_id=?", (moved_id,)
        ).fetchone() == ("moved",)


def test_existing_ledger_migration_and_legacy_ticket_compatibility(paths, sidebar):
    root, options, _ = paths
    tid = str(uuid4())
    root.mkdir()
    with closing(sqlite3.connect(root / "batches.sqlite")) as db:
        previous = batch._SCHEMA.replace(
            ",\n    sidebar_requested INTEGER NOT NULL DEFAULT 0, "
            "sidebar_pending INTEGER NOT NULL DEFAULT 0",
            "",
        ).replace("    destination_id TEXT NOT NULL DEFAULT '',\n", "")
        db.executescript(previous)
        assert "sidebar_requested" not in {r[1] for r in db.execute("pragma table_info(jobs)")}
        assert "destination_id" not in {r[1] for r in db.execute("pragma table_info(items)")}

        spec = [
            str(options["source_home"]),
            str(options["desktop_home"]),
            "",
            [],
            options["source_project"],
            [],
        ]
        fp = hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()
        old = str(uuid4())
        with db:
            db.execute(
                "INSERT INTO jobs VALUES(?,?,'done',0,?,?,'','[]',?,'')",
                (
                    old,
                    fp,
                    str(options["source_home"]),
                    str(options["desktop_home"]),
                    options["source_project"],
                ),
            )
            db.execute("INSERT INTO tickets VALUES (?,?)", (tid, old))
    with ThreadPoolExecutor(2) as pool:
        rows = list(pool.map(lambda _: start(root, options, [], tid), range(2)))
    assert all(row["job"] == old and not row["sidebar_requested"] for row in rows)
    with pytest.raises(SessionMigrateError):
        start(root, {**options, "refresh_sidebar": True}, [], tid)
    assert not sidebar
