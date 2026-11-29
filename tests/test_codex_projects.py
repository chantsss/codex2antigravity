import json
import sqlite3
from dataclasses import replace

import pytest

from session_migrate.codex_picker import CodexChoice, list_codex_sessions, load_codex_session
from session_migrate.codex_projects import list_codex_projects
from session_migrate.errors import SessionMigrateError


def choice(sid, cwd="", *, pid=None, archived=False):
    return CodexChoice(sid, "same chat title", str(cwd), "", archived, pid)


def save(home, state):
    (home / ".codex-global-state.json").write_text(json.dumps(state))


def registry(home, projects):
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute("CREATE TABLE projects(id TEXT, name TEXT, position INTEGER)")
        db.execute("CREATE TABLE project_roots(project_id TEXT, position INTEGER, path TEXT)")
        for n, (pid, name, roots) in enumerate(projects):
            db.execute("INSERT INTO projects VALUES(?,?,?)", (pid, name, n))
            db.executemany(
                "INSERT INTO project_roots VALUES(?,?,?)",
                [(pid, j, str(p)) for j, p in enumerate(roots)],
            )


def test_current_and_legacy_project_ids_use_explicit_membership_before_working_directory(tmp_path):
    a, b, c = (tmp_path / n for n in ("outer", "elsewhere", "third"))
    registry(
        tmp_path, [("new-a", "原生名称", [a, b]), ("new-b", "second", [c]), ("empty", "空项目", [])]
    )
    save(
        tmp_path,
        {
            "local-projects": {
                "old-a": {"id": "old-a", "name": "原生名称", "rootPaths": [str(a), str(b)]}
            },
            "app-server-project-id-by-legacy-project-id-by-host": {
                "ssh:other": {"old-a": "new-b"},
                "local:" + str(tmp_path): {"old-a": "new-a"},
            },
            "thread-project-assignments": {
                "moved": {"projectKind": "local", "projectId": "old-a"},
                "outside-but-picked": {"projectKind": "local", "projectId": "old-a"},
                "remote": {"projectKind": "remote", "projectId": "new-b"},
                "native": {"projectKind": "local", "projectId": "old-a"},
                "stale": {"projectKind": "local", "projectId": "deleted"},
            },
            "projectless-thread-ids": ["outside", "outside-but-picked"],
            "thread-project-membership-host-ids": {"other-host": "ssh:other"},
            "sidebar-project-thread-orders": {
                "old-a": {"threadIds": ["order-only", "ambiguous"]},
                "new-b": {"threadIds": ["ambiguous"]},
            },
        },
    )
    selected = [
        choice("native", a, pid="new-b"),
        choice("moved", c, archived=True),
        choice("outside-but-picked", c),
        choice("order-only", c),
        choice("oldid-on-row", c, pid="old-a"),
        choice("infer", b / "sub"),
        choice("outside", b),
        choice("remote", b),
        choice("other-host", b),
        choice("stale", b),
        choice("ambiguous", c),
        choice("missing", b, pid="removed"),
        choice("rootless", pid="empty"),
        choice("no-cwd"),
    ]
    got = {p.project_id: p for p in list_codex_projects(tmp_path, selected)}
    assert set(got) == {"new-a", "new-b", "empty"}
    assert got["new-a"].roots == (str(a), str(b))
    assert got["new-a"].name == "原生名称"
    assert [s.session_id for s in got["new-a"].sessions] == [
        "moved",
        "outside-but-picked",
        "order-only",
        "oldid-on-row",
        "infer",
    ]
    assert got["new-a"].sessions[0].archived
    assert [s.session_id for s in got["new-b"].sessions] == ["native"]
    assert [s.session_id for s in got["empty"].sessions] == ["rootless"]


def test_same_names_nested_roots_ambiguous_and_no_registered_roots(tmp_path):
    root = tmp_path / "main"
    nested = root / "nested"
    nested.mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(nested, target_is_directory=True)
    unknown_a = tmp_path / "x" / "repo"
    unknown_a.mkdir(parents=True)
    unknown_b = tmp_path / "y" / "repo"
    unknown_b.mkdir(parents=True)
    registry(
        tmp_path,
        [
            ("outer", "Same", [root]),
            ("inner", "Same", [nested]),
            ("shared1", "First", [tmp_path / "shared"]),
            ("shared2", "Second", [tmp_path / "shared"]),
        ],
    )
    sessions = [
        choice("exact", root),
        choice("nested", alias / "sub"),
        choice("amb", tmp_path / "shared" / "sub"),
        choice("u1", unknown_a),
        choice("u2", unknown_b, archived=True),
        choice("same-unknown", unknown_a),
        choice("nested-unknown", unknown_a / "sub"),
        choice("relative", "repo"),
        choice("none", ""),
    ]
    got = list_codex_projects(tmp_path, sessions)
    assert {
        (p.project_id, tuple(s.session_id for s in p.sessions))
        for p in got
        if p.project_id in ("inner", "outer")
    } == {("outer", ("exact",)), ("inner", ("nested",))}
    assert all(not p.sessions for p in got if p.project_id.startswith("shared"))
    extras = {p.roots: p for p in got if p.project_id.startswith("cwd:")}
    assert set(extras) == {(str(unknown_a),), (str(unknown_b),), (str(unknown_a / "sub"),)}
    assert extras[(str(unknown_a),)].name == extras[(str(unknown_b),)].name == "repo"
    assert [s.session_id for s in extras[(str(unknown_a),)].sessions] == ["u1", "same-unknown"]
    assert len({p.project_id for p in extras.values()}) == 3
    assert sum(len(p.sessions) for p in got) == 6
    again = list_codex_projects(tmp_path, [replace(s, title="renamed") for s in sessions])
    assert [p.project_id for p in got] == [p.project_id for p in again]


def test_older_saved_root_names_and_local_only_project_sections(tmp_path):
    roots = [tmp_path / "repo", tmp_path / "other"]
    save(
        tmp_path,
        {
            "local-projects": {
                "abc": {"id": "abc", "name": "Local sidebar title", "rootPaths": [str(roots[0])]}
            },
            "electron-saved-workspace-roots": list(map(str, roots)),
            "electron-workspace-root-labels": {str(roots[1]): "My folder"},
            "remote-projects": [{"id": "remote", "hostId": "ssh", "remotePath": str(roots[1])}],
        },
    )
    result = list_codex_projects(tmp_path, [choice("a", roots[0]), choice("b", roots[1])])
    assert [(p.name, len(p.sessions)) for p in result] == [
        ("Local sidebar title", 1),
        ("My folder", 1),
    ]
    assert result[1].roots == (str(roots[1]),)


def test_active_archive_and_subagent_filters_use_metadata_and_retained_archive_flag(tmp_path):
    ids = [f"40000000-0000-4000-8000-{n:012d}" for n in (1, 2, 3)]
    registry(tmp_path, [("project", "One", [])])
    with sqlite3.connect(tmp_path / "state_5.sqlite") as db:
        db.execute(
            "CREATE TABLE threads(id TEXT, rollout_path TEXT, cwd TEXT, project_id TEXT, "
            "title TEXT, archived INTEGER, source TEXT, updated_at INTEGER)"
        )
        for n, sid in enumerate(ids):
            d = tmp_path / ("archived_sessions" if n == 1 else "sessions")
            d.mkdir(exist_ok=True)
            p = d / f"rollout-2026-01-01T00-00-00-{sid}.jsonl"
            p.write_bytes(b"this body must never be read while listing")
            db.execute(
                "INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)",
                (sid, str(p), "", "project", "same", n == 1, "subagent" if n == 2 else "cli", n),
            )
    (project,) = list_codex_projects(tmp_path)
    assert [(c.session_id, c.archived) for c in project.sessions] == [
        (ids[1], True),
        (ids[0], False),
    ]


def test_malformed_sidebar_data_does_not_silently_regroup_by_cwd(tmp_path):
    (tmp_path / ".codex-global-state.json").write_text("{")
    with pytest.raises(SessionMigrateError):
        list_codex_projects(tmp_path, [choice("a", tmp_path)])


def test_known_members_with_missing_rollouts_remain_in_project_for_individual_errors(tmp_path):
    sid = "50000000-0000-4000-8000-000000000001"
    registry(tmp_path, [("saved", "Saved", [])])
    with sqlite3.connect(tmp_path / "state_5.sqlite") as db:
        db.execute(
            "CREATE TABLE threads(id TEXT, rollout_path TEXT, project_id TEXT, "
            "title TEXT, archived INTEGER)"
        )
        db.execute(
            "INSERT INTO threads VALUES(?,?,?,?,1)",
            (sid, str(tmp_path / "missing.jsonl"), "saved", "Missing"),
        )
    assert list_codex_sessions(tmp_path) == []
    (project,) = list_codex_projects(tmp_path)
    (member,) = project.sessions
    assert (member.session_id, member.archived, member.title) == (sid, True, "Missing")
    assert list_codex_sessions(tmp_path, include_missing=True) == [member]
    with pytest.raises(SessionMigrateError):
        load_codex_session(tmp_path, sid)


def test_unindexed_archive_has_native_membership_and_excludes_worker_header(tmp_path):
    registry(tmp_path, [("outside-cwd", "Assigned", [])])
    archive = tmp_path / "archived_sessions"
    archive.mkdir()
    for n, source in enumerate(("user", "subagent")):
        sid = f"60000000-0000-4000-8000-{n:012d}"
        meta = {"id": sid, "source": "cli", "thread_source": source, "project_id": "outside-cwd"}
        p = archive / f"rollout-2026-01-02T00-00-00-{sid}.jsonl"
        p.write_text(
            json.dumps({"type": "session_meta", "payload": meta})
            + "\nbody is intentionally invalid\n"
        )
    (group,) = list_codex_projects(tmp_path)
    assert [(s.session_id, s.archived) for s in group.sessions] == [
        ("60000000-0000-4000-8000-000000000000", True)
    ]
