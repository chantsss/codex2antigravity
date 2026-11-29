from pathlib import Path

import pytest

from session_migrate import desktop_sidebar_refresh as refresh
from session_migrate.errors import SessionMigrateError


@pytest.mark.parametrize("state", ["ready", "cache_invalid"])
def test_no_restart_for_already_visible_or_unreadable_cache(tmp_path, monkeypatch, state):
    refresh.prepare_reopen(tmp_path, "job")
    monkeypatch.setattr(
        refresh, "missing_sidebar_entries", lambda *a: dict(state=state, missing=0, can_sync=False)
    )
    monkeypatch.setattr(refresh, "quit_desktop", lambda: pytest.fail("unexpected restart"))
    if state == "ready":
        refresh.refresh_for_batch(tmp_path, "job", tmp_path, "p", ["c"])
    else:
        with pytest.raises(SessionMigrateError):
            refresh.refresh_for_batch(tmp_path, "job", tmp_path, "p", ["c"])
    assert not (tmp_path / "job.reopen").exists()


@pytest.mark.parametrize("fail", [False, True])
def test_normal_quit_sync_reopen_even_after_write_failure(tmp_path, monkeypatch, fail):
    refresh.prepare_reopen(tmp_path, "job")
    monkeypatch.setattr(
        refresh, "missing_sidebar_entries", lambda *a: dict(state="ready", missing=1, can_sync=True)
    )
    calls = []
    monkeypatch.setattr(refresh, "quit_desktop", lambda: calls.append("quit") or True)
    monkeypatch.setattr(refresh, "wait_for_desktop_exit", lambda _: calls.append("exited"))
    monkeypatch.setattr(refresh, "reopen_desktop", lambda _: calls.append("open"))

    def publish(home: Path, project, ids):
        assert (home, project, ids) == (tmp_path, "p", ["c"])
        calls.append("sync")
        if fail:
            raise SessionMigrateError("write failed")
        return {"state": "ready", "missing": 0}

    monkeypatch.setattr(refresh, "sync_project_sidebar", publish)
    if fail:
        with pytest.raises(SessionMigrateError, match="write failed"):
            refresh.refresh_for_batch(tmp_path, "job", tmp_path, "p", ["c"])
    else:
        refresh.refresh_for_batch(tmp_path, "job", tmp_path, "p", ["c"])
    assert calls == ["quit", "exited", "sync", "open"]
    assert not (tmp_path / "job.reopen").exists()
