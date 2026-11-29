import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from offline_provider import offline_provider

from session_migrate.formats import antigravity
from session_migrate.model import EventKind, Role


@pytest.mark.parametrize(
    ("version", "binary_env"),
    [
        pytest.param("1.5.19", "SESSION_MIGRATE_ANTIGRAVITY_BIN", id="1.5.19"),
        pytest.param("1.4.12", "SESSION_MIGRATE_ANTIGRAVITY_LEGACY_BIN", id="1.4.12"),
    ],
)
def test_codex_transfer_resumes_same_conversation_on_macos(
    tmp_path: Path, version: str, binary_env: str
) -> None:
    """Discover a Codex rollout by UUID, then use the Darwin client to find and continue it."""
    if sys.platform != "darwin" or platform.machine() != "arm64":
        pytest.skip("requires the pinned Apple Silicon Antigravity binary")
    binary = os.environ.get(binary_env)
    if not binary:
        pytest.skip(f"set {binary_env} to the pinned macOS {version} binary")

    home, work = tmp_path / "home", tmp_path / "workspace"
    work.mkdir()
    app = antigravity.app_data_home(home)
    app.mkdir(parents=True)
    (app / "settings.json").write_text(json.dumps({"modelProvider": "gemini"}))
    source_id = "20000000-0000-4000-8000-000000000000"
    source_root = home / ".codex"
    rollout = source_root / "sessions/2026/08/17" / f"rollout-fixture-{source_id}.jsonl"
    rollout.parent.mkdir(parents=True)
    shutil.copyfile(Path(__file__).parent / "fixtures/codex-0.144.4/basic.jsonl", rollout)
    env = {
        "HOME": str(home),
        "PATH": os.defpath,
        "AGY_CLI_DISABLE_AUTO_UPDATE": "1",
        "AGY_CLI_HIDE_ACCOUNT_INFO": "1",
        "TERM": "dumb",
    }

    def run(*argv: str) -> str:
        result = subprocess.run(
            argv,
            env=env,
            cwd=work,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    report = json.loads(
        run(
            sys.executable,
            "-m",
            "session_migrate",
            "transfer",
            source_id,
            "--from",
            "codex",
            "--to",
            "antigravity",
            "--target-cli",
            binary,
            "--session-id",
            source_id,
            "--cwd",
            str(work),
        )
    )
    manifest = json.loads(Path(report["manifest"]).read_text())
    assert manifest["source"]["session_id"] == manifest["target"]["session_id"] == source_id
    assert manifest["target"]["cli_version"] == version
    conversation = Path(report["output"])
    assert conversation == app / "conversations" / f"{source_id}.db"
    if version == "1.5.19":
        assert source_id in run(binary, "conversations", "list", "--limit=0")
    else:  # 1.4.12 exposes its picker index on disk without a list subcommand.
        with sqlite3.connect(
            (app / "conversation_summaries.db").as_uri() + "?mode=ro", uri=True
        ) as db:
            assert db.execute("SELECT conversation_id FROM conversation_summaries").fetchall() == [
                (source_id,)
            ]

    def messages() -> list[tuple[Role | None, str | None]]:
        session = antigravity.parse_session(conversation)
        assert session.session_id == source_id
        return [(e.role, e.text) for e in session.events if e.kind == EventKind.MESSAGE]

    prior = messages()
    user_text = "Continue after the synthetic compaction."
    assistant_text = "The synthetic post-compaction fixture is complete."
    assert prior[-2:] == [(Role.USER, user_text), (Role.ASSISTANT, assistant_text)]
    followup, reply = "CODEX_TO_AGY_FOLLOWUP", "CODEX_TO_AGY_LOCAL_REPLY"
    with offline_provider(reply) as provider:
        env.update(
            GEMINI_API_KEY="session-migrate-offline-key",
            GOOGLE_GEMINI_BASE_URL=f"http://127.0.0.1:{provider.server_port}",
            NO_PROXY="127.0.0.1,localhost",
        )
        response = json.loads(
            run(binary, f"--conversation={source_id}", "--output-format=json", "--print", followup)
        )
    assert response["conversation_id"] == source_id
    assert reply in response["response"]
    for _, request in provider.requests:
        wire = [
            (c.get("role"), p["text"])
            for c in request.get("contents", [])
            for p in c.get("parts", [])
            if "text" in p
        ]
        if all(
            any(role == expected and marker in text for role, text in wire)
            for expected, marker in (
                ("user", user_text),
                ("model", assistant_text),
                ("user", followup),
            )
        ):
            break
    else:
        pytest.fail("the local Gemini provider never received the Codex turns with their roles")
    assert messages() == [*prior, (Role.USER, followup), (Role.ASSISTANT, reply)]
