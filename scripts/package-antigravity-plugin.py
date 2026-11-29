#!/usr/bin/env python3
"""Build the standalone codex2antigravity installer from a release checkout."""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tarfile
import tempfile
from pathlib import Path

PLUGIN_FILES = ("plugin.json", "mcp_config.json", "picker.html", "README.md", "scripts/serve.sh")


def create_package(source: Path, output_dir: Path) -> Path:
    source = source.resolve()
    plugin = Path("plugins/codex-import")
    version = json.loads((source / plugin / "plugin.json").read_bytes())["version"]
    if not isinstance(version, str) or not re.fullmatch(
        r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?", version
    ):
        raise ValueError("plugin.json must contain a release version")

    files = {
        Path(name): Path(name)
        for name in (
            "README.md",
            "README.zh-CN.md",
            "LICENSE",
            "THIRD_PARTY_NOTICES.md",
            "scripts/download-antigravity-cli-macos.sh",
        )
    }
    files[Path("install.sh")] = Path("scripts/install-antigravity-plugin.sh")
    files.update({plugin / item: plugin / item for item in PLUGIN_FILES})
    # A development checkout may contain local debug scripts or private fixtures.
    # Only version-controlled Python modules belong in the release.
    listing = subprocess.check_output(
        ["git", "-C", str(source), "ls-files", "-z", "--", "src/session_migrate"]
    )
    modules = [Path(os.fsdecode(name)) for name in listing.split(b"\0") if name.endswith(b".py")]
    if Path("src/session_migrate/antigravity_plugin.py") not in modules:
        raise ValueError("build from a Git checkout with the plugin runtime tracked")
    files.update({module: module for module in modules})
    name = f"codex2antigravity-macos-v{version}"
    output_dir.mkdir(parents=True, exist_ok=True)
    archive = output_dir / (name + ".tar.gz")
    with tempfile.NamedTemporaryFile(dir=output_dir, delete=False) as output:
        staged = Path(output.name)
        try:
            with (
                gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as gz,
                tarfile.open(fileobj=gz, mode="w") as tar,
            ):
                for dest, rel in sorted(files.items()):
                    path = source / rel
                    if not stat.S_ISREG(path.lstat().st_mode) or path.resolve() != path:
                        raise ValueError(f"expected a regular file in the release checkout: {rel}")
                    body = path.read_bytes()
                    member = tarfile.TarInfo(f"{name}/{dest.as_posix()}")
                    member.size = len(body)
                    member.mode = 0o755 if dest.suffix == ".sh" else 0o644
                    tar.addfile(member, io.BytesIO(body))
            output.flush()
            staged.chmod(0o644)
            os.replace(staged, archive)
        finally:
            staged.unlink(missing_ok=True)
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output-dir", type=Path, help="default: dist/ inside the source checkout")
    options = parser.parse_args()
    path = create_package(options.source, options.output_dir or options.source / "dist")
    print(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path}")
