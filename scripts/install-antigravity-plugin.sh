#!/bin/sh
# Install the native picker from a source checkout or an extracted release.
set -eu

if [ "$(uname -s)" != Darwin ]; then
  printf '%s\n' 'The Antigravity Desktop importer requires macOS.' >&2
  exit 1
fi
case "${1:-}" in
  ""|--download-cli) ;;
  *) printf 'Usage: %s [--download-cli]\n' "$0" >&2; exit 2 ;;
esac
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -f "$here/plugins/codex-import/plugin.json" ]; then
  repo=$here
else
  repo=$(CDPATH= cd -- "$here/.." && pwd)
fi
installed="$HOME/.gemini/config/plugins/codex-import"
runtime="$HOME/Library/Application Support/session-migrate/antigravity-plugin/venv"
owner='# Installed by session-migrate: antigravity-desktop/codex-import'
if [ -L "$installed" ] || { [ -e "$installed" ] && ! grep -Fqx "$owner" "$installed/scripts/serve.sh" 2>/dev/null; }; then
  printf 'An existing plugin already owns %s. It was left untouched.\n' "$installed" >&2
  exit 1
fi

umask 077
scratch=$(mktemp -d "${TMPDIR:-/tmp}/session-migrate-plugin.XXXXXXXX")
cleanup() {
  rm -rf "$scratch"
}
trap cleanup EXIT

agy=${AGY_BIN:-}
if [ -z "$agy" ]; then agy=$(command -v agy || true); fi
if [ -z "$agy" ]; then
  if [ "${1:-}" != --download-cli ]; then
    printf '%s\n' 'Set AGY_BIN to a local Antigravity CLI or rerun with --download-cli.' >&2
    exit 1
  fi
  "$repo/scripts/download-antigravity-cli-macos.sh" "$scratch/cli"
  agy="$scratch/cli/antigravity"
fi

# Use a local Python. No package indexes or build backend are needed.
python=${PYTHON:-}
if [ -z "$python" ]; then
  for candidate in "$runtime/bin/python" "$repo/.venv/bin/python" python3 python3.14 python3.13 python3.12 python3.11; do
    if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
      python=$candidate
      break
    fi
  done
fi
if [ -z "$python" ] || ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  printf '%s\n' 'Set PYTHON to a local Python 3.11+ interpreter.' >&2
  exit 1
fi

bundle="$scratch/codex-import"
cp -R "$repo/plugins/codex-import" "$bundle"
"$python" - "$repo/src/session_migrate" "$bundle/lib/session_migrate" <<'PY'
from pathlib import Path
from shutil import copyfile
import sys

source, destination = map(Path, sys.argv[1:])
for file in source.rglob("*.py"):
    target = destination / file.relative_to(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    copyfile(file, target)
PY
export AGY_CLI_DISABLE_AUTO_UPDATE=1
"$agy" plugin validate --strict "$bundle"
if [ ! -x "$runtime/bin/python" ]; then
  mkdir -p "$(dirname "$runtime")"
  "$python" -m venv --without-pip "$runtime"
fi
site_dir=$("$runtime/bin/python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
printf '%s\n' "$installed/lib" > "$site_dir/session-migrate-desktop.pth"
"$agy" plugin install "$bundle"
printf '%s\n' 'In Antigravity Desktop open Plugins > 导入 Codex 会话.'
