import os
import plistlib
import sqlite3
import subprocess
import sys
from contextlib import closing
from uuid import uuid4

import pytest
from test_desktop_create import create, init_store

from session_migrate import desktop_sidebar as sidebar
from session_migrate.errors import SessionMigrateError
from session_migrate.formats import antigravity as ag


@pytest.fixture
def store(tmp_path, monkeypatch):
    init_store(tmp_path)
    monkeypatch.setattr(sidebar, "_require_closed", lambda _: None)
    return tmp_path


def raw(home, cid):
    with closing(sqlite3.connect(home / "conversation_summaries.db")) as db:
        return db.execute(
            "SELECT raw_summary FROM conversation_summaries WHERE conversation_id=?", (cid,)
        ).fetchone()[0]


def test_scoped_append_is_exact_and_idempotent_for_existing_unknown_fields(store):
    project, listed, chosen, unselected, other = [str(uuid4()) for _ in range(5)]
    for cid in (listed, chosen, unselected):
        create(store, cid, project_id=project)
    create(store, other)
    entry = ag._field_bytes(2, ag._field_text(1, "older native title")) + ag._field_varint(140, 2)
    prefix = ag._field_bytes(1, entry + ag._field_text(1, listed)) + ag._field_text(
        183, "untouched"
    )
    cache = store / "agyhub_summaries_proto.pb"
    ag.write_private_atomic(cache, prefix)
    ids = [chosen, listed, chosen]
    report = sidebar.missing_sidebar_entries(store, project, ids)
    assert (report["state"], report["total"], report["existing"], report["missing_ids"]) == (
        "ready",
        2,
        1,
        [chosen],
    )
    assert report["can_sync"] and cache.read_bytes() == prefix
    applied = sidebar.sync_project_sidebar(store, project, ids)
    assert (applied["existing"], applied["added"], applied["missing"]) == (2, 1, 0)
    appended = prefix + ag._field_bytes(
        1, ag._field_text(1, chosen) + ag._field_bytes(2, raw(store, chosen))
    )
    assert cache.read_bytes() == appended
    identity = cache.stat()
    assert sidebar.sync_project_sidebar(store, project, ids)["added"] == 0
    assert os.path.samestat(cache.stat(), identity) and cache.read_bytes() == appended
    assert not any(x.encode() in appended for x in (unselected, other))


def test_empty_missing_or_corrupt_cache_are_distinguishable(store):
    first, second = str(uuid4()), str(uuid4())
    assert sidebar.missing_sidebar_entries(store, "", [])["state"] == "empty"
    create(store, first)
    missing = sidebar.missing_sidebar_entries(store, "", [first])
    assert missing["state"] == "cache_missing" and missing["can_sync"]
    assert sidebar.sync_project_sidebar(store, "", [first])["added"] == 1
    cache = store / "agyhub_summaries_proto.pb"
    cache.unlink()
    create(store, second, project_id="another")
    missing = sidebar.missing_sidebar_entries(store, "", [first])
    assert missing["state"] == "cache_missing" and not missing["can_sync"]
    with pytest.raises(SessionMigrateError, match="完整"):
        sidebar.sync_project_sidebar(store, "", [first])
    assert not cache.exists()
    cache.write_bytes(b"broken protobuf")
    assert sidebar.missing_sidebar_entries(store, "", [first])["state"] == "cache_invalid"
    with pytest.raises(SessionMigrateError, match="缓存"):
        sidebar.sync_project_sidebar(store, "", [first])
    assert cache.read_bytes() == b"broken protobuf"


def test_wrong_project_or_inconsistent_native_trajectory_never_change_cache(store):
    ids = [str(uuid4()) for _ in range(3)]
    create(store, ids[0], project_id="selected")
    create(store, ids[1], project_id="selected")
    create(store, ids[2], project_id="elsewhere")
    cache = store / "agyhub_summaries_proto.pb"
    before = ag._field_varint(125, 1)
    cache.write_bytes(before)
    wrong = sidebar.missing_sidebar_entries(store, "selected", ids)
    assert wrong["state"] == "unavailable" and wrong["unavailable_ids"] == [ids[2]]
    with pytest.raises(SessionMigrateError, match="移动"):
        sidebar.sync_project_sidebar(store, "selected", ids)
    with closing(sqlite3.connect(store / "conversations" / (ids[1] + ".db"))) as db, db:
        db.execute("UPDATE trajectory_meta SET trajectory_id=?", (str(uuid4()),))
    with pytest.raises(SessionMigrateError, match="轨迹"):
        sidebar.sync_project_sidebar(store, "selected", ids[:2])
    assert cache.read_bytes() == before


def test_relaunch_or_external_cache_replacement_during_preparation_stops_publish(
    store, monkeypatch
):
    cid = str(uuid4())
    create(store, cid)
    cache = store / "agyhub_summaries_proto.pb"
    before = ag._field_varint(120, 1)
    cache.write_bytes(before)
    calls = []

    def reopened(_):
        if calls:
            raise SessionMigrateError("reopened")
        calls.append(None)

    monkeypatch.setattr(sidebar, "_require_closed", reopened)
    with pytest.raises(SessionMigrateError, match="reopened"):
        sidebar.sync_project_sidebar(store, "", [cid])
    assert cache.read_bytes() == before
    other = ag._field_text(126, "new native state")

    def native_replacement(_):
        if calls:
            replaced = store / "native-temporary"
            replaced.write_bytes(other)
            os.replace(replaced, cache)
        calls.append(None)

    calls.clear()
    monkeypatch.setattr(sidebar, "_require_closed", native_replacement)
    with pytest.raises(SessionMigrateError, match="changed"):
        sidebar.sync_project_sidebar(store, "", [cid])
    assert cache.read_bytes() == other


def test_closed_guard_checks_renamed_native_service_without_blocking_other_apps(
    tmp_path, monkeypatch
):
    bundle = tmp_path / "Renamed.app/Contents"
    bundle.mkdir(parents=True)
    (bundle / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.google.antigravity"})
    )
    outputs = []

    def ps(argv, **kwargs):
        assert argv == ["/bin/ps", "-U", str(os.getuid()), "-o", "comm="]
        return subprocess.CompletedProcess(argv, 0, stdout=outputs[-1])

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", ps)
    outputs.append(str(tmp_path / "Another.app/Contents/Resources/bin/language_server"))
    sidebar._require_closed(tmp_path)
    outputs.append(str(bundle / "Resources/bin/language_server"))
    with pytest.raises(SessionMigrateError, match="后台服务"):
        sidebar._require_closed(tmp_path)
