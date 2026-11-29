import hashlib
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from session_migrate import desktop_create
from session_migrate.desktop_create import create_desktop_conversation
from session_migrate.errors import SessionMigrateError
from session_migrate.formats import antigravity as ag
from session_migrate.formats import codex
from session_migrate.model import EventKind, Role

SOURCE = Path(__file__).parent / "fixtures/codex-0.153.4/paginated.jsonl"


def init_store(home: Path) -> None:
    (home / "conversations").mkdir(mode=0o700, parents=True)
    index = home / "conversation_summaries.db"
    ag._ensure_summary_database(index, current=True)
    with closing(sqlite3.connect(index)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)


def create(home, cid, **kwargs):
    return create_desktop_conversation(
        codex.parse(SOURCE), home, conversation_id=cid, title="合成导入", **kwargs
    )


@pytest.mark.parametrize("project", [False, True])
def test_new_native_conversation_project_and_visible_turns(tmp_path, project):
    init_store(tmp_path)
    cid = str(uuid4())
    project_id = str(uuid4()) if project else "outside-of-project"
    uris = ((tmp_path / "workspace 空间").as_uri(),) if project else ()
    created = create(tmp_path, cid, project_id=project_id if project else "", workspace_uris=uris)
    assert created == {
        "conversation_id": cid,
        "project_id": project_id,
        "title": "合成导入",
        "messages": 4,
        "created": True,
    }
    dest = tmp_path / "conversations" / (cid + ".db")
    assert dest.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(dest)) as conversation:
        assert conversation.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conversation.execute("PRAGMA user_version").fetchone() == (1,)
        tid, cascade_id, kind, source = conversation.execute(
            "SELECT * FROM trajectory_meta"
        ).fetchone()
        assert (cascade_id, kind, source) == (cid, 4, 1)
        metadata = conversation.execute(
            "SELECT data FROM trajectory_metadata_blob WHERE id='main'"
        ).fetchone()[0]
        assert ag._required_text(ag._decode_message(metadata), 18, "project") == project_id
        rows = conversation.execute(
            "SELECT idx,step_type,status,metadata,step_payload FROM steps ORDER BY idx"
        )
        events = list(ag._project_events(tuple(ag._StepRow(*row) for row in rows)))
        visible = [(e.role, e.text) for e in events if e.kind == EventKind.MESSAGE]
        assert visible == [
            (e.role, e.text) for e in codex.parse(SOURCE).events if e.kind == EventKind.MESSAGE
        ]
    with closing(sqlite3.connect(tmp_path / "conversation_summaries.db")) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT * FROM conversation_summaries WHERE conversation_id=?", (cid,)
        ).fetchone()
        assert row["project_id"] == project_id
        assert row["workspace_uris"] == (uris[0] if uris else "")
        assert (row["app_data_dir"], row["status"], row["step_count"]) == (
            "antigravity",
            "CASCADE_RUN_STATUS_IDLE",
            4,
        )
        assert row["last_user_input_step_index"] == max(
            i for i, (r, _) in enumerate(visible) if r == Role.USER
        )
        fields = ag._decode_message(row["raw_summary"])
        assert ag._required_text(fields, 4, "trajectory") == tid
        assert ag._required_bytes(fields, 17, "metadata") == metadata
        assert [
            ag._required_text(ag._decode_message(f.value), 1, "URI")
            for f in fields
            if f.number == 9
        ] == list(uris)


def test_concurrent_retry_and_same_title_leave_native_edits_intact(tmp_path):
    init_store(tmp_path)
    first, second = str(uuid4()), str(uuid4())
    with ThreadPoolExecutor(3) as workers:
        imported = list(workers.map(lambda cid: create(tmp_path, cid), [first, first, second]))
    assert sum(result["created"] for result in imported) == 2
    dest = tmp_path / "conversations" / (first + ".db")
    with closing(sqlite3.connect(dest)) as db, db:
        db.execute("INSERT INTO executor_metadata VALUES(3, X'01')")
    before = dest.read_bytes()
    with closing(sqlite3.connect(tmp_path / "conversation_summaries.db")) as db, db:
        db.execute(
            "UPDATE conversation_summaries SET title='Native rename' WHERE conversation_id=?",
            (first,),
        )
    retried = create(tmp_path, first)
    assert not retried["created"] and retried["title"] == "Native rename"
    assert dest.read_bytes() == before
    with pytest.raises(SessionMigrateError):
        create_desktop_conversation(
            codex.parse(SOURCE), tmp_path, conversation_id=first, title="different request"
        )
    assert dest.read_bytes() == before


@pytest.mark.parametrize("failure", ["ABORT", "ROLLBACK"])
def test_failed_index_write_cleans_file_and_recovers_interrupted_publication(tmp_path, failure):
    init_store(tmp_path)
    cid = str(uuid4())
    index = tmp_path / "conversation_summaries.db"
    with closing(sqlite3.connect(index)) as db, db:
        db.execute(
            "CREATE TRIGGER interrupted BEFORE INSERT ON conversation_summaries "
            f"BEGIN SELECT RAISE({failure},'interrupted'); END"
        )
    with pytest.raises(SessionMigrateError):
        create(tmp_path, cid)
    dest = tmp_path / "conversations" / (cid + ".db")
    assert not dest.exists()
    with closing(sqlite3.connect(index)) as db, db:
        assert db.execute("SELECT COUNT(*) FROM conversation_summaries").fetchone() == (0,)
        db.execute("DROP TRIGGER interrupted")
    assert create(tmp_path, cid)["created"]
    before = dest.read_bytes()
    with closing(sqlite3.connect(index)) as db, db:
        db.execute("DELETE FROM conversation_summaries WHERE conversation_id=?", (cid,))
    assert create(tmp_path, cid)["created"]
    assert dest.read_bytes() == before


def test_existing_foreign_file_or_index_is_never_overwritten(tmp_path):
    init_store(tmp_path)
    cid = str(uuid4())
    dest = tmp_path / "conversations" / (cid + ".db")
    dest.write_bytes(b"existing unrelated file")
    with pytest.raises(SessionMigrateError):
        create(tmp_path, cid)
    assert dest.read_bytes() == b"existing unrelated file"
    dest.unlink()
    create(tmp_path, cid)
    dest.unlink()
    with pytest.raises(SessionMigrateError):
        create(tmp_path, cid)
    assert not dest.exists()
    with closing(sqlite3.connect(tmp_path / "conversation_summaries.db")) as db:
        assert db.execute("SELECT COUNT(*) FROM conversation_summaries").fetchone() == (1,)


def init_search(home):
    init_store(home)
    path = home / "conversation_summaries.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE VIRTUAL TABLE conversations_fts USING fts5("
            "conversation_id UNINDEXED,chunk_index UNINDEXED,chunk_first_step UNINDEXED,"
            "chunk_last_step UNINDEXED,last_modified_time UNINDEXED,step_count UNINDEXED,"
            "last_step_created_at UNINDEXED,archived UNINDEXED,user_step_byte_offsets UNINDEXED,"
            "agent_step_byte_offsets UNINDEXED,title,workspace,project,user_body,agent_body,"
            "tokenize='unicode61 remove_diacritics 2',prefix='1 2 3')"
        )
    return path


def test_native_fts_search_matches_title_role_text_and_utf8_step_offsets(tmp_path, monkeypatch):
    index = init_search(tmp_path)
    monkeypatch.setattr(desktop_create, "_SEARCH_CHUNK_STEPS", 3)
    cid = str(uuid4())
    source = codex.parse(SOURCE)
    visible = [e for e in source.events if e.kind == EventKind.MESSAGE]
    turns = ["雪问 AAA", "étude answer", "élève zebra", "another chunk"]
    stamp = "2026-01-01T00:00:00.123456Z"
    selected = replace(
        source,
        events=tuple(
            replace(e, text=t, timestamp=stamp) for e, t in zip(visible, turns, strict=True)
        ),
    )
    create_desktop_conversation(
        selected, tmp_path, conversation_id=cid, title="Zürich search", timestamp=stamp
    )
    with closing(sqlite3.connect(index)) as db:

        def hits(expression):
            return db.execute(
                "SELECT conversation_id,chunk_index FROM conversations_fts "
                "WHERE conversations_fts MATCH ?",
                (expression,),
            ).fetchall()

        assert hits("title:zurich") == [(cid, -1)]
        assert hits("user_body:zeb*") == [(cid, 0)]
        assert hits("agent_body:etude") == [(cid, 0)]
        assert hits("agent_body:another") == [(cid, 1)]
        assert not hits("agent_body:zebra")
        assert db.execute(
            "SELECT step_count,last_step_created_at,last_modified_time FROM conversations_fts "
            "WHERE conversation_id=? AND chunk_index=-1",
            (cid,),
        ).fetchone() == (4, 1767225600123456000, 1767225600123456000)
        row = db.execute(
            "SELECT chunk_first_step,chunk_last_step,user_body,user_step_byte_offsets,"
            "agent_body,agent_step_byte_offsets FROM conversations_fts "
            "WHERE conversation_id=? AND chunk_index=0",
            (cid,),
        ).fetchone()
        assert row == (
            0,
            2,
            turns[0] + "\n" + turns[2] + "\n",
            b"[[0,0],[2,11]]",
            turns[1] + "\n",
            b"[[1,0]]",
        )
        assert json.loads(row[3])[1][1] == len((turns[0] + "\n").encode())


def test_retry_backfills_fts_from_current_native_title_and_continued_steps(tmp_path):
    index = init_search(tmp_path)
    cid = str(uuid4())
    create(tmp_path, cid)
    dest = tmp_path / "conversations" / (cid + ".db")
    source = codex.parse(SOURCE)
    events = [e for e in source.events if e.kind == EventKind.MESSAGE]
    with closing(sqlite3.connect(dest)) as db, db:
        tid = db.execute("SELECT trajectory_id FROM trajectory_meta").fetchone()[0]
        extended = replace(source, events=(*events, replace(events[-1], text="followupmarker")))
        data, _ = ag.serialize(
            extended, session_id=cid, trajectory_id=tid, cwd=tmp_path, desktop_display=True
        )
        with ag._database_from_bytes(data) as donor:
            step = donor.execute("SELECT * FROM steps WHERE idx=4").fetchone()
            db.execute("INSERT INTO steps VALUES(?,?,?,?,?,?,?,?,?,?,?)", step)
    with closing(sqlite3.connect(index)) as db, db:
        db.execute("DELETE FROM conversations_fts WHERE conversation_id=?", (cid,))
        db.execute(
            "UPDATE conversation_summaries SET title='CurrentName' WHERE conversation_id=?", (cid,)
        )
    assert not create(tmp_path, cid)["created"]
    assert not create(tmp_path, cid)["created"]
    with closing(sqlite3.connect(index)) as db:
        for expression in ("title:CurrentName", "agent_body:followupmarker"):
            assert db.execute(
                "SELECT conversation_id FROM conversations_fts WHERE conversations_fts MATCH ?",
                (expression,),
            ).fetchall() == [(cid,)]
        assert db.execute("SELECT count(*) FROM conversations_fts").fetchone() == (2,)


def test_search_index_shares_summary_transaction(tmp_path, monkeypatch):
    index = init_search(tmp_path)
    cid = str(uuid4())
    publish = desktop_create._index_search

    def fail_after_publication(*args):
        publish(*args)
        raise sqlite3.OperationalError("simulated search failure")

    monkeypatch.setattr(desktop_create, "_index_search", fail_after_publication)
    with pytest.raises(SessionMigrateError):
        create(tmp_path, cid)
    assert not (tmp_path / "conversations" / (cid + ".db")).exists()
    with closing(sqlite3.connect(index)) as db:
        assert db.execute("SELECT count(*) FROM conversations_fts").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM conversation_summaries").fetchone() == (0,)


def test_native_title_annotation_is_private_and_never_replaces_later_state(tmp_path):
    init_store(tmp_path)
    cid = str(uuid4())
    title = '标题 "quoted"\\line\n第二行\t🙂'

    def publish():
        return create_desktop_conversation(
            codex.parse(SOURCE), tmp_path, conversation_id=cid, title=title
        )

    assert publish()["created"]
    path = tmp_path / "annotations" / (cid + ".pbtxt")
    document = path.read_text()
    assert document.startswith('title:"') and document.endswith("\n")
    assert len(document.splitlines()) == 1
    assert json.loads(document.removeprefix("title:")) == title
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    native = b"last_user_view_time:{seconds:123}\n"
    path.write_bytes(native)
    assert not publish()["created"]
    assert path.read_bytes() == native
    path.unlink()
    assert not publish()["created"]
    assert not path.exists()


def test_preexisting_native_annotation_blocks_fresh_conversation(tmp_path):
    index = init_search(tmp_path)
    cid = str(uuid4())
    path = tmp_path / "annotations" / (cid + ".pbtxt")
    path.parent.mkdir()
    native = b'title:"unrelated native conversation"\n'
    path.write_bytes(native)
    with pytest.raises(SessionMigrateError):
        create(tmp_path, cid)
    assert path.read_bytes() == native
    assert not (tmp_path / "conversations" / (cid + ".db")).exists()
    with closing(sqlite3.connect(index)) as db:
        assert db.execute("SELECT count(*) FROM conversation_summaries").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM conversations_fts").fetchone() == (0,)


@pytest.mark.parametrize("native_replaced", [False, True])
def test_late_commit_failure_only_unlinks_our_new_files(tmp_path, monkeypatch, native_replaced):
    index = init_search(tmp_path)
    cid = str(uuid4())
    db_path = tmp_path / "conversations" / (cid + ".db")
    annotation = tmp_path / "annotations" / (cid + ".pbtxt")
    connect = sqlite3.connect

    class FailedCommit(sqlite3.Connection):
        def commit(self):
            assert annotation.is_file() and db_path.is_file()
            assert self.execute("SELECT count(*) FROM conversations_fts").fetchone() == (2,)
            if native_replaced:
                for path in (annotation, db_path):
                    other = path.with_suffix(".replacement")
                    other.write_bytes(b"independently replaced")
                    os.replace(other, path)
            raise sqlite3.OperationalError("simulated deferred commit failure")

    def fail_commit_on_index(database, *args, **kwargs):
        if database == index.as_uri() + "?mode=rw":
            kwargs["factory"] = FailedCommit
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", fail_commit_on_index)
    with pytest.raises(SessionMigrateError):
        create(tmp_path, cid)
    for path in (annotation, db_path):
        if native_replaced:
            assert path.read_bytes() == b"independently replaced"
        else:
            assert not path.exists()
    with closing(sqlite3.connect(index)) as db:
        assert db.execute("SELECT count(*) FROM conversation_summaries").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM conversations_fts").fetchone() == (0,)


def create_prior_version(home, cid, project, folders, monkeypatch):
    # Freeze the signature from the released writer, including ordered folders.
    session = codex.parse(SOURCE)
    digest = hashlib.sha256(
        json.dumps([cid, session.session_id, "合成导入", project, folders]).encode()
    )
    for event in session.events:
        if (
            event.kind == EventKind.MESSAGE
            and event.role in (Role.USER, Role.ASSISTANT)
            and event.text
        ):
            digest.update(
                json.dumps(
                    [event.role.value, event.timestamp, event.text], ensure_ascii=False
                ).encode()
            )
    old = str(UUID(bytes=digest.digest()[:16], version=4))
    with monkeypatch.context() as m:
        m.setattr(desktop_create, "_trajectory_id", lambda *args: old)
        assert create(home, cid, project_id=project, workspace_uris=folders)["created"]
    return old


@pytest.mark.parametrize("version", ["current", "old-trajectory", "old-summary"])
def test_directory_changes_keep_renamed_moved_and_continued_import(tmp_path, monkeypatch, version):
    init_store(tmp_path)
    cid, project, moved = (str(uuid4()) for _ in range(3))
    folders = tuple((tmp_path / name).as_uri() for name in ("A", "B", "C"))
    new_folders = (folders[2], (tmp_path / "D").as_uri(), folders[0])
    if version == "current":
        assert create(tmp_path, cid, project_id=project, workspace_uris=folders)["created"]
    else:
        create_prior_version(tmp_path, cid, project, folders, monkeypatch)
    index = tmp_path / "conversation_summaries.db"
    dest = tmp_path / "conversations" / (cid + ".db")
    annotation = tmp_path / "annotations" / (cid + ".pbtxt")
    annotation.write_bytes(b'title:"Renamed natively"\n')
    # Simulate a real extra user/assistant pair linked to this native trajectory.
    session = codex.parse(SOURCE)
    messages = [e for e in session.events if e.kind == EventKind.MESSAGE]
    with closing(sqlite3.connect(dest)) as db, db:
        tid = db.execute("SELECT trajectory_id FROM trajectory_meta").fetchone()[0]
        continued = replace(
            session,
            events=(
                *messages,
                replace(messages[0], text="later question"),
                replace(messages[1], text="later answer"),
            ),
        )
        data, _ = ag.serialize(
            continued, session_id=cid, trajectory_id=tid, cwd=tmp_path, desktop_display=True
        )
        with ag._database_from_bytes(data) as staged:
            db.executemany(
                "INSERT INTO steps VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                staged.execute("SELECT * FROM steps WHERE idx>=4"),
            )
        if version != "old-trajectory":
            # The original folders are no longer in the trajectory's native metadata.
            native_meta = (
                ag._field_text(6, cid)
                + ag._field_text(7, new_folders[0])
                + ag._field_text(18, moved)
            )
            db.execute("UPDATE trajectory_metadata_blob SET data=? WHERE id='main'", (native_meta,))
    with closing(sqlite3.connect(index)) as db, db:
        db.execute(
            "UPDATE conversation_summaries SET title=?,project_id=?,workspace_uris=? "
            "WHERE conversation_id=?",
            ("Renamed natively", moved, new_folders[0], cid),
        )
        if version != "old-summary":
            db.execute(
                "UPDATE conversation_summaries SET raw_summary=NULL WHERE conversation_id=?", (cid,)
            )
        previous_row = db.execute(
            "SELECT * FROM conversation_summaries WHERE conversation_id=?", (cid,)
        ).fetchone()
    before = dest.read_bytes()
    result = create(tmp_path, cid, project_id=project, workspace_uris=new_folders)
    assert (result["created"], result["title"], result["project_id"]) == (
        False,
        "Renamed natively",
        moved,
    )
    assert dest.read_bytes() == before
    assert annotation.read_bytes() == b'title:"Renamed natively"\n'
    with closing(sqlite3.connect(index)) as db:
        assert (
            db.execute(
                "SELECT * FROM conversation_summaries WHERE conversation_id=?", (cid,)
            ).fetchone()
            == previous_row
        )


def test_recovered_old_file_registers_its_original_trajectory_project_and_workspaces(
    tmp_path, monkeypatch
):
    init_store(tmp_path)
    cid, project = str(uuid4()), str(uuid4())
    original = ((tmp_path / "original").as_uri(),)
    tid = create_prior_version(tmp_path, cid, project, original, monkeypatch)
    index = tmp_path / "conversation_summaries.db"
    dest = tmp_path / "conversations" / (cid + ".db")
    before = dest.read_bytes()
    with closing(sqlite3.connect(index)) as db, db:
        db.execute("DELETE FROM conversation_summaries")
    assert create(tmp_path, cid, project_id=project, workspace_uris=((tmp_path / "new").as_uri(),))[
        "created"
    ]
    assert dest.read_bytes() == before
    with closing(sqlite3.connect(index)) as db:
        actual_project, uris, raw = db.execute(
            "SELECT project_id,workspace_uris,raw_summary FROM conversation_summaries"
        ).fetchone()
        assert (actual_project, uris) == (project, original[0])
        fields = ag._decode_message(raw)
        assert ag._required_text(fields, 4, "trajectory") == tid
        assert [
            ag._required_text(ag._decode_message(w), 1, "workspace")
            for w in ag._bytes_values(fields, 9)
        ] == list(original)


def test_unrelated_native_trajectory_with_the_same_id_and_folders_is_preserved(tmp_path):
    init_store(tmp_path)
    cid, project = str(uuid4()), str(uuid4())
    original = ((tmp_path / "A").as_uri(),)
    create(tmp_path, cid, project_id=project, workspace_uris=original)
    dest = tmp_path / "conversations" / (cid + ".db")
    with closing(sqlite3.connect(dest)) as db, db:
        db.execute("UPDATE trajectory_meta SET trajectory_id=?", (str(uuid4()),))
    before = dest.read_bytes()
    with pytest.raises(SessionMigrateError, match="无法验证"):
        create(tmp_path, cid, project_id=project, workspace_uris=((tmp_path / "B").as_uri(),))
    assert dest.read_bytes() == before


def test_old_import_with_no_remaining_original_folder_evidence_fails_closed(tmp_path, monkeypatch):
    init_store(tmp_path)
    cid, project = str(uuid4()), str(uuid4())
    create_prior_version(tmp_path, cid, project, ((tmp_path / "previous").as_uri(),), monkeypatch)
    dest = tmp_path / "conversations" / (cid + ".db")
    with closing(sqlite3.connect(dest)) as db, db:
        db.execute(
            "UPDATE trajectory_metadata_blob SET data=? WHERE id='main'",
            (ag._field_text(6, cid) + ag._field_text(18, project),),
        )
    with closing(sqlite3.connect(tmp_path / "conversation_summaries.db")) as db, db:
        db.execute("UPDATE conversation_summaries SET raw_summary=NULL,workspace_uris=''")
    before = dest.read_bytes()
    with pytest.raises(SessionMigrateError, match="无法验证"):
        create(
            tmp_path, cid, project_id=project, workspace_uris=((tmp_path / "different").as_uri(),)
        )
    assert dest.read_bytes() == before
