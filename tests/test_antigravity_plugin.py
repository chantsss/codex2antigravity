"""Exercise the installed plugin's MCP stdio entry point against a disposable home."""

import json
import os
import select
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from test_desktop_create import init_search, init_store

from session_migrate import desktop_import_job as jobs
from session_migrate.formats import antigravity, codex
from session_migrate.model import EventKind, Role

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/codex-import"
FIXTURE = Path(__file__).parent / "fixtures/codex-0.153.4/paginated.jsonl"
THREAD = "30000000-0000-4000-8000-000000000000"
SLOT = "4a000000-0000-4000-8000-000000000001"
TITLE = "Synthetic import 研究"
MESSAGES = [
    ("user", "Remember synthetic migrator nonce BETA-2048."),
    ("assistant", "I will remember the synthetic nonce."),
    ("user", "Continue after the synthetic compaction."),
    ("assistant", "The synthetic post-compaction fixture is complete."),
]
APP_PROXY = {
    "HTTP_PROXY": "http://synthetic:proxy-canary@127.0.0.1:8001",
    "HTTPS_PROXY": "http://127.0.0.1:8002",
    "ALL_PROXY": "socks5://127.0.0.1:8003",
    "NO_PROXY": "localhost,127.0.0.1",
    "http_proxy": "http://127.0.0.1:8004",
    "https_proxy": "http://127.0.0.1:8005",
    "all_proxy": "socks5://127.0.0.1:8006",
    "no_proxy": "",
}


class Client:
    def __init__(self, child):
        self.child = child
        self.seq = 0

    def send(self, **fields):
        self.child.stdin.write(json.dumps({"jsonrpc": "2.0", **fields}) + "\n")
        self.child.stdin.flush()

    def request(self, method, **params):
        self.seq += 1
        self.send(id=self.seq, method=method, params=params)
        assert select.select([self.child.stdout], [], [], 8)[0], f"timeout: {method}"
        reply = json.loads(self.child.stdout.readline())
        assert (reply["jsonrpc"], reply["id"]) == ("2.0", self.seq)
        assert "error" not in reply, reply
        return reply["result"]

    def tool(self, name, **arguments):
        return self.request("tools/call", name=name, arguments=arguments)

    def view(self, name, **arguments):
        result = self.tool(name, **arguments)
        assert not result.get("isError"), result
        assert not result["content"]
        return result["_meta"]["view"]

    def initialize(self, capabilities):
        init = self.request(
            "initialize",
            protocolVersion="2025-11-25",
            clientInfo={"name": "synthetic MCP host", "version": "1"},
            capabilities=capabilities,
        )
        assert init["protocolVersion"] == "2025-11-25"
        self.send(method="notifications/initialized")
        return {t["name"]: t for t in self.request("tools/list")["tools"]}


@pytest.fixture
def client(tmp_path, monkeypatch, request):
    profile = getattr(request, "param", None)
    for key, value in APP_PROXY.items():
        if profile == "no-proxy" or (profile == "mixed" and key != "HTTPS_PROXY"):
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("IMPORTER_ONLY", "unrelated-env-canary")
    monkeypatch.setenv("HOME", str(tmp_path))
    source_home = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(source_home))
    monkeypatch.setenv("PLUGIN_ROOT", str(PLUGIN))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    rollout = source_home / "sessions/2026/08/17" / f"rollout-2026-08-17T13-00-00-{THREAD}.jsonl"
    rollout.parent.mkdir(parents=True)
    shutil.copyfile(FIXTURE, rollout)
    (source_home / "session_index.jsonl").write_text(
        json.dumps({"id": THREAD, "thread_name": TITLE}) + "\n"
    )

    # Run the checked-in launcher as mcp_config.json specifies. Keep OS clipboard
    # and launchd calls in the disposable home.
    install = tmp_path / "Library/Application Support/session-migrate/antigravity-plugin"
    install.mkdir(parents=True)
    (install / "venv").symlink_to(sys.prefix, target_is_directory=True)
    (tmp_path / "sitecustomize.py").write_text(
        "import json, os, subprocess\n"
        "from pathlib import Path\n"
        "def run(argv, **kwargs):\n"
        "    if argv == ['/usr/bin/pbcopy']:\n"
        "        assert kwargs['env']['LC_ALL'] == 'en_US.UTF-8'\n"
        "        (Path.home() / 'clipboard').write_bytes(kwargs['input'])\n"
        "        return subprocess.CompletedProcess(argv, 0)\n"
        "    if argv[0:2] == ['/usr/bin/osascript', '-l']:\n"
        "        with (Path.home() / 'desktop-quits').open('a') as f: f.write('quit\\n')\n"
        "        return subprocess.CompletedProcess(argv, 0, stdout='requested')\n"
        "    if argv[0] == '/usr/bin/pgrep':\n"
        "        return subprocess.CompletedProcess(argv, 1)\n"
        "    if argv[0] in ('/usr/bin/open', '/bin/ps'):\n"
        "        return subprocess.CompletedProcess(argv, 0, stdout='')\n"
        "    assert argv[:2] == ['/bin/launchctl', 'submit'], argv\n"
        "    if argv[3].startswith('local.session-migrate.batch.'):\n"
        "        subprocess.Popen(argv[5:-1], stdin=subprocess.DEVNULL,\n"
        "            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "        return subprocess.CompletedProcess(argv, 0)\n"
        "    (Path.home() / 'submitted.json').write_text(json.dumps(argv))\n"
        "    return subprocess.CompletedProcess(argv, 0)\n"
        "subprocess.run = run\n"
    )
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join((str(tmp_path), str(PLUGIN.parents[1] / "src")))
    )
    launch = json.loads((PLUGIN / "mcp_config.json").read_text())["mcpServers"]["importer"]
    command = [launch["command"], *(os.path.expandvars(arg) for arg in launch["args"])]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    ) as child:
        try:
            yield Client(child)
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
            assert child.returncode == 0


def prepare(client, home, mode):
    tools = client.initialize({"extensions": {"io.modelcontextprotocol/ui": {}}})
    assert set(tools) == {
        "open_importer",
        "sessions",
        "preview",
        "import_session",
        "begin",
        "status",
        "cancel",
        "project_list",
        "project_preview",
        "project_import",
        "project_import_sidebar",
        "project_status",
        "project_retry",
    }
    assert all(
        t["_meta"]["ui"]["visibility"] == ["app"] for n, t in tools.items() if n != "open_importer"
    )
    opener = tools["open_importer"]["_meta"]
    assert {e["type"] for e in opener["com.google.antigravity/ui"]["entrypoints"]} == {
        "global",
        "aux_pane",
    }
    uri = opener["ui"]["resourceUri"]
    (resource,) = client.request("resources/list")["resources"]
    assert resource["uri"] == uri
    (html,) = client.request("resources/read", uri=uri)["contents"]
    assert html["mimeType"] == "text/html;profile=mcp-app"
    assert html["text"] == (PLUGIN / "picker.html").read_text()
    assert not client.tool("open_importer").get("isError")
    assert client.view("sessions", query="missing")["total"] == 0
    results = client.view("sessions", query="SynTHETIC work")
    assert [(s["session_id"], s["title"]) for s in results["sessions"]] == [(THREAD, TITLE)]
    preview = client.view("preview", session_id=THREAD)
    assert (preview["users"], preview["assistants"]) == (2, 2)
    assert (preview["first"], preview["last"]) == (MESSAGES[0][1], MESSAGES[-1][1])
    args = {"ticket": preview["ticket"], "title": TITLE, "mode": mode}
    started = client.view("begin", **args)
    if mode == "clipboard":
        assert (home / "clipboard").read_text(encoding="utf-8") == started["prompt"]
        assert TITLE in started["prompt"]
    assert client.tool("begin", **args)["isError"]
    assert not list(home.glob("codex-import-preview-*/*"))
    job = jobs.job_root() / started["job"]
    assert job.parent.is_relative_to(home)
    command = json.loads((home / "submitted.json").read_text())
    assert command[:5] == [
        "/bin/launchctl",
        "submit",
        "-l",
        "local.session-migrate." + job.name,
        "--",
    ]
    assert command[-3:] == ["-m", "session_migrate.desktop_import_job", str(job)]
    assert (job / "source.jsonl").stat().st_mode & 0o777 == 0o600
    assert b"INTERNAL ENVIRONMENT" not in (job / "source.jsonl").read_bytes()
    assert client.view("status")["phase"] == "waiting"
    return job, started["prompt"]


def write_native_slot(home, prompt):
    slot = home / ".gemini/antigravity/conversations" / f"{SLOT}.db"
    slot.parent.mkdir(parents=True)
    source = codex.parse(FIXTURE)
    events = tuple(
        replace(
            next(e for e in source.events if e.kind == EventKind.MESSAGE and e.role == role),
            text=text,
        )
        for role, text in ((Role.USER, prompt), (Role.ASSISTANT, "READY"))
    )
    data, _ = antigravity.serialize(
        replace(source, events=events), session_id=SLOT, cwd=home, desktop_display=True
    )
    slot.write_bytes(data)
    with closing(sqlite3.connect(slot)) as db, db:
        db.execute("UPDATE trajectory_meta SET source=1")
        db.execute("PRAGMA user_version=1")
    with closing(sqlite3.connect(slot.parent.parent / "conversation_summaries.db")) as db, db:
        db.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT)")
        db.execute("INSERT INTO conversation_summaries VALUES (?,?)", (SLOT, "Native chat title"))
    return slot


def texts(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT cascade_id,source FROM trajectory_meta").fetchall() == [(SLOT, 1)]
        steps = db.execute(
            "SELECT idx,step_type,status,metadata,step_payload FROM steps ORDER BY idx"
        )
        events = antigravity._project_events(tuple(antigravity._StepRow(*row) for row in steps))
    return [(e.role.value, e.text) for e in events if e.kind == EventKind.MESSAGE]


@pytest.mark.parametrize(
    ("choice", "mode", "client"),
    [
        ("apply", "project", "proxy"),
        ("apply", "clipboard", "no-proxy"),
        ("apply", "project", "mixed"),
        ("legacy", "project", "proxy"),
        ("cancel-dialog", "project", "proxy"),
        ("cancel-picker", "project", "proxy"),
    ],
    indirect=["client"],
)
def test_native_import(client, tmp_path, monkeypatch, choice, mode):
    job, prompt = prepare(client, tmp_path, mode)
    slot = write_native_slot(tmp_path, prompt)
    shell_calls = []
    handoff = job / "reopen-proxy.json"
    expected_proxy = {k: os.environ[k] for k in APP_PROXY if k in os.environ}
    assert job.stat().st_mode & 0o777 == 0o700
    assert handoff.stat().st_mode & 0o777 == 0o600
    assert json.loads(handoff.read_text()) == expected_proxy
    for path in (job / "request.json", job.parent / "latest.json", tmp_path / "submitted.json"):
        assert "proxy-canary" not in path.read_text()
        assert "unrelated-env-canary" not in path.read_text()
    if choice == "legacy":
        handoff.unlink()
    apply = choice in ("apply", "legacy")

    # Keep slot selection, staging, validation, database commits and backups real.
    def shell(argv, **kwargs):
        shell_calls.append(argv)
        assert not handoff.exists()
        if argv[:2] == ["/usr/bin/osascript", "-e"]:
            answer = "apply" if apply else "cancel"
        elif argv[:2] == ["/usr/bin/osascript", "-l"]:
            answer = "requested"
        elif argv[0] == "/usr/bin/pgrep":
            return subprocess.CompletedProcess(argv, 1)
        elif argv[:2] == ["/usr/bin/open", "-b"]:
            assert argv == ["/usr/bin/open", "-b", "com.google.antigravity"]
            env = kwargs["env"]
            if choice == "legacy":
                assert env is None
            else:
                assert {k: env[k] for k in APP_PROXY if k in env} == expected_proxy
                assert env["WORKER_ONLY"] == "preserved"
                assert "IMPORTER_ONLY" not in env
            answer = ""
        else:
            pytest.fail(f"unexpected OS action: {argv}")
        return subprocess.CompletedProcess(argv, 0, stdout=answer, stderr="")

    if choice == "cancel-picker":
        client.view("cancel", job=job.name)
        assert not (job / "source.jsonl").exists()
        assert not handoff.exists()
    with monkeypatch.context() as m:
        for key in APP_PROXY:
            m.setenv(key, "stale-launchd-value")
        m.delenv("IMPORTER_ONLY")
        m.setenv("WORKER_ONLY", "preserved")
        m.setattr(sys, "platform", "darwin")
        m.setattr(subprocess, "run", shell)
        jobs.work(job)
    state = client.view("status")
    commands = [args[0] for args in shell_calls]
    placeholder = [("user", prompt), ("assistant", "READY")]
    if apply:
        assert state["phase"] == "done", state
        assert (state["conversation_id"], state["target_title"]) == (SLOT, "Native chat title")
        assert texts(slot) == MESSAGES
        backup = Path(state["backup"])
        assert backup == job / "before-import.db"
        assert texts(backup) == placeholder
        assert backup.stat().st_mode & 0o777 == 0o600
        assert commands[0:2] == ["/usr/bin/osascript", "/usr/bin/osascript"]
        assert "/usr/bin/pgrep" in commands
        assert commands[-1] == "/usr/bin/open"
    else:
        assert state["phase"] == "cancelled", state
        assert texts(slot) == placeholder
        assert not (job / "before-import.db").exists()
        assert commands == (["/usr/bin/osascript"] if choice == "cancel-dialog" else [])
    assert not (job / "source.jsonl").exists()
    assert not (job / "request.json").exists()
    assert not handoff.exists()


def test_launch_failure_removes_private_handoff(tmp_path, monkeypatch):
    root = tmp_path / "jobs"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HTTP_PROXY", APP_PROXY["HTTP_PROXY"])

    def reject_launch(argv, **kwargs):
        staged = Path(argv[-1]) / "reopen-proxy.json"
        assert json.loads(staged.read_text())["HTTP_PROXY"] == APP_PROXY["HTTP_PROXY"]
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(subprocess, "run", reject_launch)
    with pytest.raises(subprocess.CalledProcessError):
        jobs.begin(root, FIXTURE, TITLE, "project", len(MESSAGES))
    assert not list(root.glob("*/reopen-proxy.json"))
    assert APP_PROXY["HTTP_PROXY"] not in (root / "latest.json").read_text()
    assert jobs.status(root)["phase"] == "error"


@pytest.mark.parametrize("failure", ["timeout", "invalid-env"])
def test_pending_proxy_handoff_cleanup(client, tmp_path, failure):
    job, _ = prepare(client, tmp_path, "project")
    handoff = job / "reopen-proxy.json"
    if failure == "timeout":
        latest = job.parent / "latest.json"
        latest.write_text(json.dumps({**json.loads(latest.read_text()), "expires": 0}))
    else:
        handoff.write_text(json.dumps({"UNEXPECTED": "private-value"}))
        jobs.work(job)
    result = client.view("status")
    assert result["phase"] == "error"
    assert "private-value" not in result["message"]
    assert not handoff.exists()


def test_cli_without_ui_capabilities_cannot_access_session_data(client, tmp_path):
    assert set(client.initialize({})) == {"open_importer"}
    assert "structuredContent" not in client.tool("open_importer")
    for name, args in [
        ("sessions", {"query": ""}),
        ("preview", {"session_id": THREAD}),
        ("import_session", {"ticket": "bad", "title": TITLE, "project_id": ""}),
        ("begin", {"ticket": "bad", "title": TITLE, "mode": "project"}),
        ("status", {}),
        ("cancel", {"job": "bad"}),
        ("project_list", {"query": ""}),
        ("project_preview", {"project_id": "bad"}),
        ("project_import", {"ticket": "bad", "project_id": ""}),
        ("project_import_sidebar", {"ticket": "bad", "project_id": ""}),
        ("project_status", {"job": ""}),
        ("project_retry", {"job": "bad"}),
    ]:
        assert client.tool(name, **args)["isError"]
    assert not (tmp_path / "submitted.json").exists()


@pytest.mark.parametrize("with_project", [False, True])
def test_direct_import_from_picker(client, tmp_path, with_project):
    home = tmp_path / ".gemini/antigravity"
    init_store(home)
    expected_project = ""
    if with_project:
        projects = tmp_path / ".gemini/config/projects"
        projects.mkdir(parents=True)
        (projects / "work.json").write_text(
            json.dumps(
                {
                    "id": "work",
                    "name": "Work",
                    "projectResources": {"resources": [{"folderUri": "file:///work"}]},
                }
            )
        )
        expected_project = "work"
    client.initialize({"extensions": {"io.modelcontextprotocol/ui": {}}})
    client.view("sessions", query="Synthetic")
    preview = client.view("preview", session_id=THREAD)
    assert preview["project_id"] == expected_project
    args = {"ticket": preview["ticket"], "title": TITLE, "project_id": preview["project_id"]}
    assert client.tool("import_session", **{**args, "project_id": "unregistered"})["isError"]
    result = client.view("import_session", **args)
    assert result["created"] and result["messages"] == len(MESSAGES)
    assert result["project_id"] == (expected_project or "outside-of-project")
    assert client.view("import_session", **args)["conversation_id"] == result["conversation_id"]
    # Re-selecting the unchanged source after a lost reply still finds its original chat.
    retry = client.view("preview", session_id=THREAD)
    again = client.view("import_session", **{**args, "ticket": retry["ticket"]})
    assert not again["created"] and again["conversation_id"] == result["conversation_id"]
    slot = home / "conversations" / (result["conversation_id"] + ".db")
    with closing(sqlite3.connect(slot)) as db:
        steps = db.execute(
            "SELECT idx,step_type,status,metadata,step_payload FROM steps ORDER BY idx"
        )
        events = antigravity._project_events(tuple(antigravity._StepRow(*r) for r in steps))
        assert [(e.role.value, e.text) for e in events if e.kind == EventKind.MESSAGE] == MESSAGES
    assert not (tmp_path / "clipboard").exists()
    assert not (tmp_path / "submitted.json").exists()


@pytest.mark.parametrize(
    "sidebar",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(
                sys.platform != "darwin", reason="Desktop restart integration uses macOS actions"
            ),
        ),
    ],
)
def test_project_import_through_picker_freezes_members_and_preserves_history(
    client, tmp_path, sidebar
):
    source = tmp_path / ".codex"
    folder = tmp_path / "Project 研究"
    folder.mkdir()
    (source / ".codex-global-state.json").write_text(
        json.dumps(
            {
                "local-projects": {
                    "synthetic-project": {
                        "id": "synthetic-project",
                        "name": "Rocket 文稿",
                        "rootPaths": [str(folder)],
                    }
                }
            }
        )
    )
    home = tmp_path / ".gemini/antigravity"
    init_search(home)
    paths = source / "archived_sessions"
    paths.mkdir()

    def add_chat(root, archive=False):
        thread = str(uuid4())
        store = paths if archive else source / "sessions"
        (store / f"rollout-2026-08-17T14-00-00-{thread}.jsonl").write_text(
            FIXTURE.read_text().replace(THREAD, thread).replace('"/work"', json.dumps(str(root)))
        )
        return thread

    first, second = add_chat(folder), add_chat(folder, True)
    add_chat(tmp_path / "different project")
    client.initialize({"extensions": {"io.modelcontextprotocol/ui": {}}})

    def select():
        result = client.view("project_list", query="Project 研究")
        assert result["total"] == 1
        (row,) = result["projects"]
        return client.view("project_preview", project_id=row["id"])

    def run(preview):
        args = {"ticket": preview["ticket"], "project_id": preview["project_id"]}
        tool = "project_import_sidebar" if sidebar else "project_import"
        job = client.view(tool, **args)["job"]
        until = time.monotonic() + 12
        while time.monotonic() < until:
            state = client.view("project_status", job=job)
            if state["phase"] not in ("queued", "running"):
                break
            time.sleep(0.05)
        assert state["phase"] == "done", state
        assert client.view(tool, **args)["job"] == job
        assert state["sidebar_confirmed"] == sidebar
        assert client.view("project_status", job="")["job"] == job
        return state

    assert client.view("project_status", job="")["phase"] == "idle"
    preview = select()
    assert preview["project_id"] == "__new__"
    assert {m["session_id"] for m in preview["members"]} == {first, second}
    assert (preview["count"], preview["archived"]) == (2, 1)
    directory = tmp_path / ".gemini/config/projects"
    assert not directory.exists()
    third = add_chat(folder)
    state = run(preview)
    assert (state["total"], state["created"], state["failed"]) == (2, 2, 0)
    project = state["project_id"]
    registry = json.loads((directory / (project + ".json")).read_bytes())
    assert registry["projectResources"]["resources"] == [{"folderUri": folder.as_uri()}]
    again = select()
    assert again["project_id"] == project
    assert {m["session_id"] for m in again["members"]} == {first, second, third}
    state = run(again)
    assert (state["total"], state["created"], state["existing"]) == (3, 1, 2)
    if sidebar:
        repeated = run(select())
        assert (repeated["created"], repeated["existing"]) == (0, 3)
        assert (tmp_path / "desktop-quits").read_text().splitlines() == ["quit", "quit"]
    with closing(sqlite3.connect(home / "conversation_summaries.db")) as db:
        rows = db.execute(
            "SELECT project_id,workspace_uris,conversation_id FROM conversation_summaries"
        )
        ids = set()
        for key, uri, conversation in rows:
            assert (key, uri) == (project, folder.as_uri())
            ids.add(conversation)
        assert len(ids) == 3
        if sidebar:
            fields = antigravity._decode_message((home / "agyhub_summaries_proto.pb").read_bytes())
            assert {
                antigravity._required_text(antigravity._decode_message(entry), 1, "sid")
                for entry in antigravity._bytes_values(fields, 1)
            } == ids
        for query in ('project:"Rocket 文稿"', 'workspace:"Project 研究"'):
            assert ids == {
                row[0]
                for row in db.execute(
                    "SELECT conversation_id FROM conversations_fts WHERE conversations_fts MATCH ?",
                    (query,),
                )
            }
    for cid in ids:
        with closing(sqlite3.connect(home / "conversations" / (cid + ".db"))) as db:
            rows = db.execute(
                "SELECT idx,step_type,status,metadata,step_payload FROM steps ORDER BY idx"
            )
            events = antigravity._project_events(tuple(antigravity._StepRow(*r) for r in rows))
            assert [
                (e.role.value, e.text) for e in events if e.kind == EventKind.MESSAGE
            ] == MESSAGES
    assert not (tmp_path / "clipboard").exists()
    assert not (tmp_path / "submitted.json").exists()
