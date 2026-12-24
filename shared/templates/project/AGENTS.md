# AGENTS.md

What this project is, and its rules.

## Environment

In a new clone or worktree, `uv sync --locked` builds `.venv`. Once per
clone, `git config core.hooksPath .githooks` installs the pre-push gate.

## Integration verification

- Verifier argv file: scripts/integration-verify.json

The verifier runs the whole test suite; a range that changes only Markdown
runs no test.

## Task records

- Task prefix: MP
