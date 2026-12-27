"""The `## Integration verification` section of a repository's AGENTS.md.

Governance `GIT_WORKFLOW.md` § Project verification section defines its lines;
`validate_workspace.py` checks them and `integration_target.py` reads its verifier
argv file and timeout from them.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

HEADING = "## Integration verification"
ARGV_FILE_LINE = re.compile(r"^\s*(?:[-*]\s+)?Verifier argv file:\s*`?([^`\s]+)`?\s*$", re.MULTILINE)
TIMEOUT_LINE = re.compile(r"^\s*(?:[-*]\s+)?Verifier timeout:\s*`?(\d+(?:\.\d+)?)`?(?:\s*s(?:econds)?)?\s*$", re.MULTILINE)
DEFAULT_TIMEOUT = 300.0
LINE_HINT = "add the line Verifier argv file: <path> to that section on main"


def file_hint(argv_file: str) -> str:
    return f"commit {argv_file} on main, or correct the path in AGENTS.md"


@dataclass(frozen=True)
class Declaration:
    """The section's verifier lines; ``None`` for a line the section lacks."""

    argv_file: str | None
    timeout: float | None


def section(text: str) -> str | None:
    """The body of the section, up to the next `## ` heading."""
    match = re.search(rf"^{re.escape(HEADING)}\s*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return match.group(1) if match else None


def declaration(text: str) -> Declaration | None:
    """The verifier lines of AGENTS.md ``text``, or ``None`` when it has no section."""
    body = section(text)
    if body is None:
        return None
    argv_file = ARGV_FILE_LINE.search(body)
    timeout = TIMEOUT_LINE.search(body)
    return Declaration(
        argv_file.group(1) if argv_file else None,
        float(timeout.group(1)) if timeout else None,
    )


def parse_argv(text: str) -> list[str]:
    """The verifier argv ``text`` holds, a JSON array of non-empty strings; ValueError says what is wrong."""
    try:
        argv = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("the verifier argv must be a JSON array of executable and arguments") from exc
    if not isinstance(argv, list) or not argv or not all(isinstance(item, str) and item for item in argv):
        raise ValueError("the verifier argv must be a non-empty JSON array of strings")
    return argv
