#!/bin/sh
# Installed by session-migrate: antigravity-desktop/codex-import
set -eu
exec "$HOME/Library/Application Support/session-migrate/antigravity-plugin/venv/bin/python" \
  -m session_migrate.antigravity_plugin
