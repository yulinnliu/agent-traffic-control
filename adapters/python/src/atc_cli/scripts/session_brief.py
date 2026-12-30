"""How a Claude Code session was started, read from its transcript: the task brief that opens a writer's or a reviewer's
session, and whether a hook call comes from a lead session (docs/ENFORCEMENT.md § Mapping). The PreToolUse hook imports
it, so it stands on the standard library alone."""

from __future__ import annotations

import json
import re

BRIEF_TASK = re.compile(r"^\s*Task: ([A-Z][A-Z0-9]{1,7}-[0-9]{4})\b", re.MULTILINE)
BRIEF_VERDICT = re.compile(r"^\s*Verdict:", re.MULTILINE)
LIMIT = 1 << 20  # bytes of a transcript read for its first user message


def text_of(content: object) -> str:
    """The text of a message's content, its text blocks joined."""
    if isinstance(content, str):
        return content
    return "\n".join(str(block.get("text", "")) for block in content
                     if isinstance(block, dict) and block.get("type") == "text") if isinstance(content, list) else ""


def _first_message(path: str) -> str | None:
    """The text of the first user message within the transcript's first ``LIMIT`` bytes."""
    with open(path, "rb") as stream:
        head = stream.read(LIMIT + 1)
    if len(head) > LIMIT:
        head = head[:LIMIT].rpartition(b"\n")[0]
    for line in head.split(b"\n"):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "user" or entry.get("isMeta"):
            continue
        message = entry.get("message")
        text = text_of(message.get("content")) if isinstance(message, dict) else ""
        if text.strip():
            return text
    return None


def lead_session(payload: dict) -> bool:
    """Whether the Claude Code hook call ``payload`` comes from a session that is no subagent and that no task brief
    started; False whenever the transcript does not show it."""
    path = payload.get("transcript_path")
    if payload.get("agent_id") is not None or not isinstance(path, str) or not path:
        return False
    try:
        first = _first_message(path)
    except (OSError, ValueError):
        return False
    return first is not None and BRIEF_TASK.search(first) is None
