import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PACKAGER = REPO / "scripts/package-antigravity-plugin.py"


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "release checkout"
    root.mkdir()
    for name in ("install-antigravity-plugin.sh", "download-antigravity-cli-macos.sh"):
        (root / "scripts").mkdir(exist_ok=True)
        shutil.copy2(REPO / "scripts" / name, root / "scripts" / name)
    shutil.copytree(REPO / "plugins/codex-import", root / "plugins/codex-import")
    runtime = root / "src/session_migrate"
    runtime.mkdir(parents=True)
    (runtime / "__init__.py").write_text("")
    (runtime / "antigravity_plugin.py").write_text("print('synthetic MCP module ready')\n")
    for name in ("README.md", "README.zh-CN.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        (root / name).write_text("synthetic " + name + "\n")
    subprocess.run(["git", "init", "-q", root], check=True)
    subprocess.run(["git", "-C", root, "add", "src"], check=True)
    # Ordinary development files must never become release inputs.
    (runtime / "secret.py").write_text("secret = 'synthetic credential'\n")
    (root / "plugins/codex-import/history.jsonl").write_text("synthetic private history")
    (root / ".env").write_text("SYNTHETIC=secret\n")
    return root


def build(root):
    subprocess.run([sys.executable, PACKAGER, "--source", root], capture_output=True, check=True)
    (archive,) = (root / "dist").glob("*.tar.gz")
    return archive


def test_release_contents_permissions_and_reproducibility(checkout):
    archive = build(checkout)
    before = archive.read_bytes()
    meta = json.loads((checkout / "plugins/codex-import/plugin.json").read_text())
    folder = f"codex2antigravity-macos-v{meta['version']}"
    assert archive.name == folder + ".tar.gz"
    with tarfile.open(archive) as tar:
        actual = {str(Path(info.name).relative_to(folder)): info.mode for info in tar.getmembers()}
        assert set(actual) == {
            "install.sh",
            "LICENSE",
            "README.md",
            "README.zh-CN.md",
            "THIRD_PARTY_NOTICES.md",
            "scripts/download-antigravity-cli-macos.sh",
            "src/session_migrate/__init__.py",
            "src/session_migrate/antigravity_plugin.py",
            "plugins/codex-import/plugin.json",
            "plugins/codex-import/mcp_config.json",
            "plugins/codex-import/picker.html",
            "plugins/codex-import/scripts/serve.sh",
            "plugins/codex-import/README.md",
        }
        assert all(
            mode == (0o755 if name.endswith(".sh") else 0o644) for name, mode in actual.items()
        )
    os.utime(checkout / "README.md", (100, 100))
    assert build(checkout).read_bytes() == before
    (checkout / "README.zh-CN.md").unlink()
    with pytest.raises(subprocess.CalledProcessError):
        build(checkout)
    assert archive.read_bytes() == before


def test_installer_runs_from_an_extracted_archive_without_a_checkout_or_network(checkout, tmp_path):
    archive = build(checkout)
    dest = tmp_path / "unzipped"
    subprocess.run(["tar", "-xzf", str(archive), "-C", str(tmp_path)], check=True)
    folder = tmp_path / archive.name.removesuffix(".tar.gz")
    folder.rename(dest)
    shutil.rmtree(checkout)
    fakehome = tmp_path / "isolated home"
    fakehome.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "uname").write_text("#!/bin/sh\nprintf 'Darwin\\n'\n")
    installer = bindir / "agy"
    installer.write_text(
        '#!/bin/sh\nset -eu\ncase "$2" in\n'
        '  validate) test "$3" = --strict && test -f "$4/plugin.json";;\n'
        '  install) target="$HOME/.gemini/config/plugins"; mkdir -p "$target"\n'
        '           cp -R "$3" "$target/";;\n'
        "  *) exit 1;;\nesac\n"
    )
    (bindir / "uname").chmod(0o755)
    installer.chmod(0o755)
    env = dict(
        HOME=str(fakehome),
        TMPDIR=str(tmp_path),
        PATH=str(bindir) + os.pathsep + os.defpath,
        PYTHON=sys.executable,
        LANG="C",
    )
    subprocess.run(
        [str(dest / "install.sh")], env=env, cwd=tmp_path, check=True, capture_output=True
    )
    launcher = fakehome / ".gemini/config/plugins/codex-import/scripts/serve.sh"
    assert (
        subprocess.check_output([str(launcher)], env=env, text=True).strip()
        == "synthetic MCP module ready"
    )


def test_unverified_download_is_rejected_before_extraction(tmp_path):
    bindir = tmp_path / "fake"
    bindir.mkdir()
    for name, body in {
        "uname": 'case "$1" in -s) echo Darwin;; -m) echo arm64;; esac',
        "curl": "echo synthetic-corrupt-download > antigravity.tar.gz",
        "tar": "exit 99",
    }.items():
        script = bindir / name
        script.write_text("#!/bin/sh\n" + body + "\n")
        script.chmod(0o755)
    dest = tmp_path / "scratch"
    result = subprocess.run(
        [REPO / "scripts/download-antigravity-cli-macos.sh", dest],
        env={**os.environ, "PATH": str(bindir) + os.pathsep + os.defpath},
        capture_output=True,
    )
    assert result.returncode not in (0, 99)
    assert not (dest / "antigravity").exists()
