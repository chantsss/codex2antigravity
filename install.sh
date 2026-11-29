#!/bin/sh
set -eu
repo=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "$repo/scripts/install-antigravity-plugin.sh" "$@"
