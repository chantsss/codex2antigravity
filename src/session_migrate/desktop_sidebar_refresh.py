"""Coordinate an explicitly requested Desktop restart around its sidebar index writer."""

from __future__ import annotations

import fcntl
import os
import subprocess
from contextlib import suppress
from pathlib import Path

from session_migrate import desktop_import_job as jobs
from session_migrate.desktop_sidebar import (
    missing_sidebar_entries,
    sync_project_sidebar,
    wait_for_desktop_exit,
)
from session_migrate.desktop_slot import PROXY_ENV_KEYS, quit_desktop, reopen_desktop
from session_migrate.errors import SessionMigrateError


def prepare_reopen(root: Path, job: str) -> None:
    handoff = root / (job + ".reopen")
    handoff.mkdir(mode=0o700, exist_ok=True)
    jobs._write(
        handoff / jobs._PROXY_FILE, {k: os.environ[k] for k in PROXY_ENV_KEYS if k in os.environ}
    )


def discard_reopen(root: Path, job: str) -> None:
    handoff = root / (job + ".reopen")
    (handoff / jobs._PROXY_FILE).unlink(missing_ok=True)
    with suppress(OSError):
        handoff.rmdir()


def refresh_for_batch(root: Path, job: str, home: Path, project_id: str, ids: list[str]) -> None:
    handoff = root / (job + ".reopen")
    try:
        env = jobs._take_proxy_env(handoff)
        with (root / "sidebar-refresh.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            check = missing_sidebar_entries(home, project_id, ids)
            if check["state"] in ("empty", "ready") and not check["missing"]:
                return
            if not check["can_sync"]:
                raise SessionMigrateError("会话已写入，但无法安全更新侧栏索引。原有历史已保留。")
            was_running = quit_desktop()
            try:
                wait_for_desktop_exit(home)
                result = sync_project_sidebar(home, project_id, ids)
                if result["state"] != "ready" or result["missing"]:
                    raise SessionMigrateError("侧栏索引未完整更新，请重试。")
            finally:
                if was_running:
                    reopen_desktop(env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SessionMigrateError("更新侧栏时未能正常关闭或重新打开 Antigravity。请重试。") from exc
    finally:
        discard_reopen(root, job)
