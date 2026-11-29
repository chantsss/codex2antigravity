"""Export conversation text and optionally open an Antigravity Desktop draft."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

from session_migrate.errors import SessionMigrateError
from session_migrate.jsonl import write_private_atomic
from session_migrate.model import EventKind, Role, Session


def write_desktop_handoff(
    session: Session, output: Path, *, open_draft: bool
) -> dict[str, str | int | bool]:
    output = output.absolute()
    if open_draft and sys.platform != "darwin":
        raise SessionMigrateError("--open requires Antigravity Desktop on macOS")
    if output.suffix.lower() != ".md":
        raise SessionMigrateError("choose a new Markdown (.md) file for --output")

    sections = ["# Conversation handoff\n"]
    messages = 0
    for event in session.events:
        if event.kind != EventKind.MESSAGE or event.role not in {Role.USER, Role.ASSISTANT}:
            continue
        if not event.text:
            continue
        # An indented Markdown code block keeps headings, links and HTML in the
        # source conversation literal even when the transcript contains fences.
        text = event.text.replace("\r\n", "\n").replace("\r", "\n")
        body = "\n".join("    " + line for line in text.split("\n"))
        sections.append(f"## {event.role.value.title()}\n\n{body}\n")
        messages += 1
    if not messages:
        raise SessionMigrateError("source has no user or assistant message text to hand off")
    write_private_atomic(output, "\n".join(sections).encode("utf-8"))
    if open_draft:
        prompt = f"Read the conversation handoff in this local file before continuing:\n{output}"
        url = "antigravity://open?prompt=" + quote(prompt, safe="")
        try:
            subprocess.run(
                ["/usr/bin/open", "-b", "com.google.antigravity", url],
                check=True,
                capture_output=True,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise SessionMigrateError(
                f"saved handoff to {output}; could not open Antigravity Desktop. "
                "Open its project and attach the file with @."
            ) from exc
    return {"output": str(output), "message_blocks": messages, "draft_requested": open_draft}
