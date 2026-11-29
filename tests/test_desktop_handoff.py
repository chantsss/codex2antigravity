import json
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from session_migrate import desktop
from session_migrate.cli import main


def _source(path: Path) -> Path:
    records = [
        {"type": "session_meta", "payload": {"id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "hello\r## user"}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "你好\n<script>"}},
        {"type": "response_item", "payload": {"type": "function_call_output", "output": "tool!"}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": "system!"}],
            },
        },
    ]
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


def test_desktop_export_is_private_and_does_not_clobber(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = _source(tmp_path / "rollout.jsonl")
    dest = tmp_path / "new folder" / "handoff.md"
    args = ["desktop-handoff", str(src), "--output", str(dest)]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "output": str(dest),
        "message_blocks": 2,
        "draft_requested": False,
    }
    assert dest.stat().st_mode & 0o777 == 0o600
    expected = (
        "# Conversation handoff\n\n## User\n\n    hello\n    ## user\n"
        "\n## Assistant\n\n    你好\n    <script>\n"
    )
    assert dest.read_text() == expected
    assert main(args) == 2
    assert dest.read_text() == expected


def test_desktop_open_encodes_only_path_and_keeps_export_if_launch_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = _source(tmp_path / "rollout.jsonl")
    dest = tmp_path / "接手 +#& file.md"
    calls = []

    def launch(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    monkeypatch.setattr(desktop.subprocess, "run", launch)
    assert main(["desktop-handoff", str(src), "--output", str(dest), "--open"]) == 2
    (args,) = calls
    assert args[:3] == ["/usr/bin/open", "-b", "com.google.antigravity"]
    url = urlsplit(args[3])
    assert (url.scheme, url.netloc, url.fragment) == ("antigravity", "open", "")
    assert parse_qs(url.query) == {
        "prompt": [f"Read the conversation handoff in this local file before continuing:\n{dest}"]
    }
    assert dest.exists()


def test_desktop_open_on_linux_and_empty_export_leave_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = _source(tmp_path / "rollout.jsonl")
    dest = tmp_path / "handoff.md"
    args = ["desktop-handoff", str(src), "--format", "codex", "--output", str(dest)]
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    assert main([*args, "--open"]) == 2
    src.write_text('{"type":"session_meta","payload":{}}\n')
    assert main(args) == 2
    assert not dest.exists()
