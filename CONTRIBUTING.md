# Contributing to codex2antigravity

This fork develops the macOS desktop importer. For a reproducible bug report, include the Antigravity Desktop version, the plugin version, the action you took, and what appeared in the sidebar. An example built with synthetic messages helps others reproduce an import without sharing your chat history.

To run the tests from a source checkout with uv:

```sh
uv sync --locked
env HOME="$(mktemp -d)" .venv/bin/python -m pytest -q tests
.venv/bin/ruff check .
```

The original terminal-format project accepts contributions in its own repository. [Upstream session-migrate](https://github.com/xhluca/session-migrate)
