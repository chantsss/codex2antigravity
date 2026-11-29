import json
import shutil
import sqlite3
import subprocess

import pytest

from session_migrate import codex_picker, jsonl
from session_migrate.codex_picker import (
    export_codex_session,
    list_codex_sessions,
    load_codex_session,
)
from session_migrate.errors import SessionMigrateError
from session_migrate.formats import codex
from session_migrate.jsonl import encode_jsonl
from session_migrate.model import EventKind

T = "10000000-0000-4000-8000-000000000001"
A = "20000000-0000-4000-8000-000000000002"
B = "30000000-0000-4000-8000-000000000003"
C = "40000000-0000-4000-8000-000000000004"


def rollout(home, thread, segment=None, *, archive=False):
    d = home / ("archived_sessions" if archive else "sessions/2026/11/29")
    d.mkdir(parents=True, exist_ok=True)
    suffix = f"_{segment}" if segment else ""
    return d / f"rollout-2026-11-29T11-00-00-{thread}{suffix}.jsonl"


def meta(thread, ordinal=0, parent=None):
    body = {"id": thread, "history_mode": "paginated", "cwd": "/test 猫", "cli_version": "demo"}
    if parent:
        body["history_base"] = {
            "thread_id": parent[0],
            "end_ordinal_exclusive": ordinal,
            "end_byte_offset": parent[1],
        }
    return {"type": "session_meta", "ordinal": ordinal, "payload": body}


def message(ordinal, text, *, user=False, phase="final_answer"):
    item = {
        "type": "UserMessage" if user else "AgentMessage",
        "content": [{"type": "text", "text": text}],
        "phase": phase,
    }
    return {
        "type": "event_msg",
        "ordinal": ordinal,
        "payload": {"type": "item_completed", "item": item},
    }


def index(home, *rows):
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute(
            "create table threads (id text, title text, rollout_path text, archived integer, "
            "source text, cwd text, updated_at integer)"
        )
        db.executemany("insert into threads values (?,?,?,?,?,?,?)", rows)


def listing(thread, filepath, archived=False, source="cli"):
    return thread, "same title", str(filepath), int(archived), source, "/myproject", 1000


def test_select_archived_by_id_without_inspecting_body(tmp_path):
    main = rollout(tmp_path, T)
    other = rollout(tmp_path, A, archive=True)
    sub = rollout(tmp_path, B)
    for dest in (main, other, sub):
        dest.write_bytes(b"invalid body: picker should read only native metadata")
    index(
        tmp_path,
        listing(T, main),
        listing(A, other, True),
        listing(B, sub, source='{"subagent": "thread_spawn"}'),
    )
    choices = list_codex_sessions(tmp_path)
    assert {(e.session_id, e.title, e.archived, e.cwd) for e in choices} == {
        (T, "same title", False, "/myproject"),
        (A, "same title", True, "/myproject"),
    }


def test_selected_branch_respects_each_parent_boundary_and_ignores_sibling(tmp_path):
    root = rollout(tmp_path, T, archive=True)
    prefix = encode_jsonl([meta(T), message(1, "質問", user=True)])
    root.write_bytes(prefix + encode_jsonl([message(2, "discarded")]))
    first = rollout(tmp_path, T, A)
    parent = encode_jsonl([meta(T, 2, (T, len(prefix))), message(3, "answer")])
    first.write_bytes(parent + encode_jsonl([message(4, "discarded-2")]))
    last = rollout(tmp_path, T, B)
    tail = encode_jsonl(
        [
            meta(T, 4, (A, len(parent))),
            message(5, "new", user=True),
            message(6, "private", phase="analysis"),
            {
                "type": "response_item",
                "ordinal": 7,
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "provider context"}],
                },
            },
        ]
    )
    last.write_bytes(tail)
    fork = rollout(tmp_path, T, "40000000-0000-4000-8000-000000000004")
    fork.write_bytes(encode_jsonl([meta(T, 2, (T, len(prefix))), message(3, "sibling")]))
    with pytest.raises(SessionMigrateError, match="ambiguous"):
        load_codex_session(tmp_path, T)
    index(tmp_path, listing(T, last))
    target = tmp_path / "private" / "export.jsonl"
    assert export_codex_session(tmp_path, T, target) == 3
    assert target.stat().st_mode & 0o777 == 0o600
    assert [
        (e.role.value, e.text) for e in codex.parse(target).events if e.kind == EventKind.MESSAGE
    ] == [("user", "質問"), ("assistant", "answer"), ("user", "new")]
    raw = target.read_bytes()
    for secret in (b"private", b"discarded", b"provider context", b"sibling"):
        assert secret not in raw
    with pytest.raises(SessionMigrateError, match="refusing to overwrite"):
        export_codex_session(tmp_path, T, target)


@pytest.mark.parametrize("cut", ["inside", "too_few", "missing", "cycle"])
def test_invalid_lineage_never_exports_partial_history(tmp_path, cut):
    root = rollout(tmp_path, T)
    h = encode_jsonl([meta(T)])
    prefix = h + encode_jsonl([message(1, "one", user=True)])
    root.write_bytes(prefix)
    tail = rollout(tmp_path, T, A)
    parent_id = {"missing": B, "cycle": A}.get(cut, T)
    off = len(prefix) - 1 if cut == "inside" else len(h) if cut == "too_few" else len(prefix)
    tail.write_bytes(encode_jsonl([meta(T, 2, (parent_id, off)), message(3, "tail")]))
    index(tmp_path, listing(T, tail))
    target = tmp_path / "export.jsonl"
    with pytest.raises(SessionMigrateError):
        export_codex_session(tmp_path, T, target)
    assert not target.exists()


def test_legacy_prefers_visible_user_text_and_provider_only_assistant(tmp_path):
    path = rollout(tmp_path, T, archive=True)

    def provider(role, text):
        return {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": role,
                "content": [{"type": "input_text", "text": text}],
            },
        }

    path.write_bytes(
        encode_jsonl(
            [
                {"type": "session_meta", "payload": {"id": T, "cwd": "/w"}},
                provider("user", "internal environment"),
                provider("user", "visible"),
                {"type": "event_msg", "payload": {"type": "user_message", "message": "visible"}},
                provider("assistant", "public answer"),
                provider("developer", "secret"),
            ]
        )
    )
    (tmp_path / "session_index.jsonl").write_text(
        json.dumps({"id": T, "thread_name": "archived title"}) + "\n"
    )
    assert [(e.title, e.archived) for e in list_codex_sessions(tmp_path)] == [
        ("archived title", True)
    ]
    assert [e.text for e in load_codex_session(tmp_path, T).events] == ["visible", "public answer"]


def test_missing_selected_tip_never_imports_abandoned_parent(tmp_path):
    root = rollout(tmp_path, T)
    root.write_bytes(encode_jsonl([meta(T), message(1, "superseded", user=True)]))
    index(tmp_path, listing(T, rollout(tmp_path, T, A)))
    with pytest.raises(SessionMigrateError, match="selected rollout is missing"):
        load_codex_session(tmp_path, T)


@pytest.mark.skipif(not shutil.which("zstd"), reason="the zstd utility is optional")
def test_compressed_archived_parent_uses_uncompressed_logical_offset(tmp_path):
    root = rollout(tmp_path, T, archive=True)
    prefix = encode_jsonl([meta(T), message(1, "雪", user=True)])
    compressed = subprocess.check_output(
        ["zstd", "-qc"], input=prefix + encode_jsonl([message(2, "old branch")])
    )
    root.with_suffix(".jsonl.zst").write_bytes(compressed)
    tip = rollout(tmp_path, T, B, archive=True)
    tail = encode_jsonl([meta(T, 2, (T, len(prefix))), message(3, "new answer")])
    tip.with_suffix(".jsonl.zst").write_bytes(subprocess.check_output(["zstd", "-qc"], input=tail))
    # Codex's state DB can retain the logical path through an archive/compression pass.
    index(tmp_path, listing(T, tip, True))
    assert list_codex_sessions(tmp_path)[0].archived
    assert [e.text for e in load_codex_session(tmp_path, T).events] == ["雪", "new answer"]


def test_fallback_list_never_uses_user_message_as_title(tmp_path):
    path = rollout(tmp_path, T)
    path.write_bytes(encode_jsonl([meta(T), message(1, "private user prompt", user=True)]))
    entries = list_codex_sessions(tmp_path)
    assert len(entries) == 1 and entries[0].title == T
    assert "private user prompt" not in repr(entries)


def fork_header(thread, owner, segment, ordinal, byte_offset):
    header = meta(thread, ordinal, (segment, byte_offset))
    header["payload"].update(forked_from_id=owner, forked_from_ordinal_exclusive=ordinal)
    return header


@pytest.mark.parametrize(
    "compressed",
    [False, pytest.param(True, marks=pytest.mark.skipif(not shutil.which("zstd"), reason="zstd"))],
)
def test_fork_of_named_parent_segment_with_later_child_continuation(tmp_path, compressed):
    root = rollout(tmp_path, A, archive=True)
    ancestor = meta(A)
    ancestor["payload"].update(cwd="/old-project", timestamp="2026-01-01T00:00:00Z")
    root_prefix = encode_jsonl([ancestor, message(1, "最初的问题", user=True)])
    original = root_prefix + encode_jsonl([message(2, "abandoned root answer")])
    if compressed:
        root.with_suffix(".jsonl.zst").write_bytes(
            subprocess.check_output(["zstd", "-qc"], input=original)
        )
    else:
        root.write_bytes(original)

    parent = rollout(tmp_path, A, B)
    parent_prefix = encode_jsonl([meta(A, 2, (A, len(root_prefix))), message(3, "parent answer")])
    parent.write_bytes(
        parent_prefix + encode_jsonl([message(4, "later parent message", user=True)])
    )
    parent_tip = rollout(tmp_path, A, C)
    parent_tip.write_bytes(
        encode_jsonl([meta(A), message(1, "parent's current branch", user=True)])
    )

    fork = rollout(tmp_path, T)
    header = fork_header(T, A, B, 4, len(parent_prefix))
    child_meta = {"cwd": "/fork-project", "timestamp": "2026-11-29T11:00:00Z"}
    header["payload"].update(child_meta)
    fork_prefix = encode_jsonl([header, message(5, "fork question", user=True)])
    fork.write_bytes(fork_prefix + encode_jsonl([message(6, "abandoned fork answer")]))

    tip = rollout(tmp_path, T, C)
    header = meta(T, 6, (T, len(fork_prefix)))
    # The fork's starting point can persist even on its later same-owner rollouts.
    header["payload"].update(child_meta, forked_from_id=A, forked_from_ordinal_exclusive=4)
    tip.write_bytes(encode_jsonl([header, message(7, "fork answer")]))
    index(tmp_path, listing(A, parent_tip), listing(T, tip))

    selected = load_codex_session(tmp_path, T)
    assert (selected.session_id, selected.source_path) == (T, tip)
    assert (str(selected.cwd), selected.started_at) == (child_meta["cwd"], child_meta["timestamp"])
    assert [e.text for e in selected.events] == [
        "最初的问题",
        "parent answer",
        "fork question",
        "fork answer",
    ]


@pytest.mark.parametrize(
    "issue",
    [
        "wrong-owner",
        "no-fork-id",
        "wrong-cut",
        "missing-segment",
        "subagent-header",
        "subagent-row",
    ],
)
def test_unproven_cross_thread_prefix_never_exports(tmp_path, issue):
    parent = rollout(tmp_path, A, B)
    header = meta(A)
    if issue == "subagent-header":
        header["payload"]["subagent_history_start_ordinal"] = 0
    prefix = encode_jsonl([header, message(1, "other thread", user=True)])
    if issue == "missing-segment":
        # The exact physical ID exists, but belongs to another thread.
        rollout(tmp_path, C, B).write_bytes(prefix)
    else:
        parent.write_bytes(prefix)
    tip = rollout(tmp_path, T)
    header = fork_header(T, A, B, 2, len(prefix))
    if issue == "wrong-owner":
        header["payload"]["forked_from_id"] = C
    if issue == "no-fork-id":
        del header["payload"]["forked_from_id"]
    if issue == "wrong-cut":
        header["payload"]["forked_from_ordinal_exclusive"] = 1
    tip.write_bytes(encode_jsonl([header, message(3, "child question", user=True)]))
    source = '{"subagent":"thread_spawn"}' if issue == "subagent-row" else "cli"
    index(tmp_path, listing(A, parent, source=source), listing(T, tip))
    output = tmp_path / "export.jsonl"
    with pytest.raises(SessionMigrateError):
        export_codex_session(tmp_path, T, output)
    assert not output.exists()


@pytest.mark.parametrize("parent_present", [True, False], ids=["declared-parent", "missing-parent"])
def test_explicit_fork_uses_declared_owner_despite_local_segment_id_collision(
    tmp_path, parent_present
):
    declared = rollout(tmp_path, A, B)
    decoy = rollout(tmp_path, T, B)
    parent_prefix = encode_jsonl([meta(A), message(1, "true parent", user=True)])
    decoy_prefix = encode_jsonl([meta(T), message(1, "fake parent", user=True)])
    assert len(parent_prefix) == len(decoy_prefix)
    if parent_present:
        declared.write_bytes(parent_prefix)
    decoy.write_bytes(decoy_prefix)
    tip = rollout(tmp_path, T)
    header = fork_header(T, A, B, 2, len(parent_prefix))
    tip.write_bytes(encode_jsonl([header, message(3, "selected fork")]))
    index(tmp_path, listing(T, tip), listing(A, declared))

    output = tmp_path / "export.jsonl"
    if parent_present:
        assert export_codex_session(tmp_path, T, output) == 2
        assert [e.text for e in codex.parse(output).events if e.kind == EventKind.MESSAGE] == [
            "true parent",
            "selected fork",
        ]
    else:
        with pytest.raises(SessionMigrateError):
            export_codex_session(tmp_path, T, output)
        assert not output.exists()


def test_picker_budget_counts_selected_prefixes_across_files(tmp_path, monkeypatch):
    assert codex_picker._MAX_ROLLOUT_BYTES > jsonl.DEFAULT_MAX_TOTAL_BYTES
    root = rollout(tmp_path, A)
    prefix = encode_jsonl([meta(A), message(1, "keep", user=True)])
    root.write_bytes(prefix + encode_jsonl([message(2, "discard" * 100)]))
    child = rollout(tmp_path, T)
    tail = encode_jsonl([fork_header(T, A, A, 2, len(prefix)), message(3, "fork")])
    child.write_bytes(tail)
    index(tmp_path, listing(T, child))
    monkeypatch.setattr(codex_picker, "_MAX_ROLLOUT_BYTES", len(prefix) + len(tail))
    assert [e.text for e in load_codex_session(tmp_path, T).events] == ["keep", "fork"]
    monkeypatch.setattr(codex_picker, "_MAX_ROLLOUT_BYTES", len(prefix) + len(tail) - 1)
    output = tmp_path / "export.jsonl"
    with pytest.raises(SessionMigrateError):
        export_codex_session(tmp_path, T, output)
    assert not output.exists()


def test_unindexed_fork_cannot_hide_another_local_tip_with_the_same_segment_id(tmp_path):
    parent = encode_jsonl([meta(A), message(1, "parent", user=True)])
    rollout(tmp_path, A, B).write_bytes(parent)
    rollout(tmp_path, T).write_bytes(
        encode_jsonl([fork_header(T, A, B, 2, len(parent)), message(3, "fork answer")])
    )
    assert [e.text for e in load_codex_session(tmp_path, T).events] == ["parent", "fork answer"]
    rollout(tmp_path, T, B).write_bytes(encode_jsonl([meta(T), message(1, "sibling", user=True)]))
    with pytest.raises(SessionMigrateError, match="ambiguous"):
        load_codex_session(tmp_path, T)


def test_picker_keeps_visible_utf8_text_within_the_normal_output_budget(tmp_path, monkeypatch):
    path = rollout(tmp_path, T)
    path.write_bytes(encode_jsonl([meta(T), message(1, "雪雪", user=True)]))
    monkeypatch.setattr(codex_picker, "DEFAULT_MAX_TOTAL_BYTES", 6)
    assert [e.text for e in load_codex_session(tmp_path, T).events] == ["雪雪"]
    monkeypatch.setattr(codex_picker, "DEFAULT_MAX_TOTAL_BYTES", 5)
    output = tmp_path / "export.jsonl"
    with pytest.raises(SessionMigrateError):
        export_codex_session(tmp_path, T, output)
    assert not output.exists()
