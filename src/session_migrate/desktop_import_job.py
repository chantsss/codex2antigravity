"""Run a user-selected import outside the desktop app's process lifecycle."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from session_migrate.conversion import load_session
from session_migrate.desktop_import import import_desktop_conversation
from session_migrate.desktop_slot import (
    PROXY_ENV_KEYS,
    SlotRequest,
    find_new_slot,
    new_slot_request,
    quit_desktop,
    reopen_desktop,
    slot_title,
)
from session_migrate.errors import SessionMigrateError
from session_migrate.model import AgentFormat

_ACTIVE = {"waiting", "confirm", "applying"}
_WAIT_SECONDS = 600
_PROXY_FILE = "reopen-proxy.json"


def job_root() -> Path:
    return Path.home() / "Library/Application Support/session-migrate/desktop-imports"


def _write(path: Path, data: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _take_proxy_env(job: Path) -> dict[str, str] | None:
    path = job / _PROXY_FILE
    try:
        stream = path.open(encoding="utf-8")
    except FileNotFoundError:
        return None  # A worker from before proxy handoff, or an already cancelled job.
    with stream:
        path.unlink(missing_ok=True)
        try:
            env = json.load(stream)
        except (ValueError, UnicodeError):
            raise SessionMigrateError("无法读取此次导入的代理设置。") from None
    if not isinstance(env, dict) or any(
        k not in PROXY_ENV_KEYS or not isinstance(v, str) or "\x00" in v for k, v in env.items()
    ):
        raise SessionMigrateError("无法读取此次导入的代理设置。")
    return env


@contextmanager
def _locked(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def status(root: Path) -> dict:
    with _locked(root):
        return _current(root)


def _current(root: Path) -> dict:
    state = root / "latest.json"
    if not state.exists():
        return {"phase": "idle"}
    record = _read(state)
    if record["phase"] in _ACTIVE and time.time() > record["expires"]:
        record.update(phase="error", message="上次导入已超时。请重新选择会话。")
        _write(state, record)
        (root / record["job"] / "source.jsonl").unlink(missing_ok=True)
        (root / record["job"] / _PROXY_FILE).unlink(missing_ok=True)
    return record


def _update(job: Path, phase: str, **fields) -> bool:
    with _locked(job.parent):
        record = _current(job.parent)
        if record.get("job") != job.name or record["phase"] not in _ACTIVE:
            return False
        record.update(phase=phase, **fields)
        _write(job.parent / "latest.json", record)
        return True


def cancel(root: Path, job_id: str) -> None:
    with _locked(root):
        row = _current(root)
        if row.get("job") != job_id or row["phase"] not in ("waiting", "confirm"):
            raise SessionMigrateError("当前导入无法取消。")
        row.update(phase="cancelled", message="导入已取消。")
        _write(root / "latest.json", row)
        (root / job_id / "source.jsonl").unlink(missing_ok=True)
        (root / job_id / _PROXY_FILE).unlink(missing_ok=True)


def begin(root: Path, source: Path, title: str, mode: str, count: int) -> dict:
    if mode not in ("project", "clipboard") or not 0 < len(title.strip()) <= 120:
        raise SessionMigrateError("请选择导入方式，并填写 1–120 个字符的标题。")
    request = new_slot_request(title)
    with _locked(root):
        if _current(root)["phase"] in _ACTIVE:
            raise SessionMigrateError("已有导入进行中。完成或取消后可继续。")
        job = root / str(uuid.uuid4())
        job.mkdir(mode=0o700)
        try:
            shutil.copyfile(source, job / "source.jsonl")
            (job / "source.jsonl").chmod(0o600)
            _write(job / "request.json", request.to_dict())
            _write(job / _PROXY_FILE, {k: os.environ[k] for k in PROXY_ENV_KEYS if k in os.environ})
            if mode == "clipboard":
                subprocess.run(
                    ["/usr/bin/pbcopy"],
                    input=request.prompt.encode("utf-8"),
                    env={**os.environ, "LC_ALL": "en_US.UTF-8"},
                    check=True,
                )
            _write(
                root / "latest.json",
                {
                    "phase": "waiting",
                    "job": job.name,
                    "mode": mode,
                    "title": request.title,
                    "messages": count,
                    "expires": time.time() + _WAIT_SECONDS + 360,
                    "message": "等待新会话回复 READY，随后会弹出导入确认。",
                },
            )
            # launchd owns this one-shot process, so Desktop can quit during the import.
            subprocess.run(
                [
                    "/bin/launchctl",
                    "submit",
                    "-l",
                    "local.session-migrate." + job.name,
                    "--",
                    sys.executable,
                    "-m",
                    "session_migrate.desktop_import_job",
                    str(job),
                ],
                check=True,
                capture_output=True,
                timeout=10,
            )
        except BaseException:
            shutil.rmtree(job)
            _write(root / "latest.json", {"phase": "error", "message": "未能启动本地导入。"})
            raise
    return {"job": job.name, "prompt": request.prompt}


def _confirm(title: str, count: int) -> bool:
    # The source title is passed as an argument, never interpolated into AppleScript.
    message = (
        f"将 {count} 条用户和助手消息导入「{title}」。\n\n"
        "Antigravity 将正常退出并重新打开。请先保存工作，等正在运行的任务结束。"
    )
    script = """
on run argv
    activate
    display dialog (item 1 of argv) with title "导入 Codex 会话" ¬
        buttons {"取消", "导入并重开"} default button "取消" ¬
        cancel button "取消" giving up after 240
    if gave up of result then return "cancel"
    return "apply"
end run
"""
    result = subprocess.run(
        ["/usr/bin/osascript", "-e", script, message], capture_output=True, text=True, timeout=250
    )
    if result.returncode and "-128" not in result.stderr:
        raise SessionMigrateError("macOS 未能打开导入确认窗口。")
    return result.returncode == 0 and result.stdout.strip() == "apply"


def work(job: Path) -> None:
    backup = job / "before-import.db"
    reopen = False
    installed = False
    proxy_env = None
    try:
        proxy_env = _take_proxy_env(job)
        request = SlotRequest.from_dict(_read(job / "request.json"))
        deadline = time.monotonic() + _WAIT_SECONDS
        slot = None
        while time.monotonic() < deadline:
            row = status(job.parent)
            if row.get("job") != job.name or row["phase"] != "waiting":
                return
            slot = find_new_slot(request)
            if slot is not None:
                break
            time.sleep(1)
        if slot is None:
            raise SessionMigrateError("未在十分钟内找到准备好的新会话。请重新导入。")
        session = load_session(job / "source.jsonl", AgentFormat.CODEX)
        check = import_desktop_conversation(
            session, slot, placeholder=request.prompt, apply=False, backup=None
        )
        title = slot_title(slot) or request.title
        if not _update(job, "confirm", message="请在 macOS 确认窗口中选择是否导入。"):
            return
        if not _confirm(title, int(check["messages"])):
            _update(job, "cancelled", message="导入已取消。")
            return
        if not _update(job, "applying", message="正在备份并写入原生历史。"):
            return
        reopen = quit_desktop()
        import_desktop_conversation(
            session, slot, placeholder=request.prompt, apply=True, backup=backup
        )
        installed = True
        _update(
            job,
            "done",
            target_title=title,
            conversation_id=slot.stem,
            backup=str(backup),
            message=f"在历史列表打开「{title}」即可继续。",
        )
    except Exception as exc:
        _update(job, "error", message=str(exc))
    finally:
        (job / _PROXY_FILE).unlink(missing_ok=True)
        (job / "source.jsonl").unlink(missing_ok=True)
        (job / "request.json").unlink(missing_ok=True)
        if reopen or installed:
            try:
                reopen_desktop(proxy_env)
            except SessionMigrateError:
                with _locked(job.parent):
                    row = _current(job.parent)
                    if row.get("job") == job.name:
                        row["message"] += " 请从访达重新打开 Antigravity。"
                        _write(job.parent / "latest.json", row)


if __name__ == "__main__":
    selected = Path(sys.argv[1])
    try:
        work(selected)
    finally:
        # A submitted launchd label outlives its process until it is unregistered.
        os.execl("/bin/launchctl", "launchctl", "remove", "local.session-migrate." + selected.name)
