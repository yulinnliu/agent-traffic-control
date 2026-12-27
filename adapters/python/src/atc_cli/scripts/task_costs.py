"""What a task cost in tokens: read from Claude Code's transcripts when `atc task close` ends, stored as counts in
`~/.atc/run/costs.jsonl`, shown by `atc task cost` (docs/TASKS.md § Cost)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from statistics import median
import time

from atc_testkit import locations, stages
import cli_conventions
from cli_conventions import Refusal
import task_records

FILE = "costs.jsonl"
CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"
SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"
LEDGER = ("atc", "integrations.jsonl")
ROLES = ("coordinator", "writer", "reviewer")
PLURAL = {"coordinator": "coordinator", "writer": "writers", "reviewer": "reviewers"}
BRIEF_TASK = re.compile(r"^\s*Task: ([A-Z][A-Z0-9]{1,7}-[0-9]{4})\b", re.MULTILINE)
BRIEF_VERDICT = re.compile(r"^\s*Verdict:", re.MULTILINE)
READ_LIMIT = 20.0  # seconds
LARGE_RESULT = 14_400  # characters, about 4k tokens
LISTED = 20
CONTEXT_SIGNAL = 170_000
REWRITE_SIGNAL = 100_000
HIGH_TASKS = 20
HIGH_LEAST = 5
HIGH_FACTOR = 2
TOKENS = ("input", "cache_read", "cache_write", "cache_write_1h", "output")
COUNTS = ("sessions", "calls", *TOKENS, "max_context", "last_context", "rewritten", "large_results", "rounds", "unsure")
NAMES = ("until", "task", "project", "role", "atc_version")
FIELDS = (*NAMES, *COUNTS)
NULLABLE = ("rounds", "unsure")


class Unrecorded(Exception):
    """Why a close records no cost."""


@dataclass
class Call:
    """One assistant message with its usage; ``opening`` marks the first of its transcript."""
    time: float
    source: Path
    input: int
    cache_read: int
    cache_write: int
    cache_write_1h: int
    output: int
    opening: bool

    @property
    def context(self) -> int:
        return self.input + self.cache_read + self.cache_write


@dataclass(frozen=True)
class Brief:
    """What the first user message of a transcript says, and when the transcript's calls began."""
    path: Path
    task: str
    role: str
    first: float | None
    changed: float


@dataclass
class Reader:
    """Reads transcripts until ``deadline``; a message and a tool result count once over everything it reads."""
    deadline: float
    calls: dict[str, Call] = field(default_factory=dict)
    results: dict[str, tuple[float, Path, int]] = field(default_factory=dict)

    def lines(self, path: Path) -> Iterator[str]:
        try:
            with path.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if time.monotonic() > self.deadline:
                        raise Unrecorded(f"reading took more than {READ_LIMIT:.0f} s; run the same close again to "
                                         "record it")
                    yield line
        except FileNotFoundError:
            return

    def brief(self, path: Path, changed: float) -> Brief | None:
        """The transcript's task, role and first call, or None when its first message names no task."""
        task = role = None
        for line in self.lines(path):
            entry = _entry(line)
            if task is None:
                if entry.get("type") != "user" or entry.get("isMeta"):
                    continue
                text = _text(_message(entry).get("content"))
                named = BRIEF_TASK.search(text)
                if named is None:
                    return None
                task, role = named[1], "reviewer" if BRIEF_VERDICT.search(text) else "writer"
            elif _usage(entry) is not None:
                return Brief(path, task, role, _seconds(entry.get("timestamp")), changed)
        return Brief(path, task, role, None, changed) if task else None

    def read(self, path: Path) -> tuple[list[Call], dict[str, tuple[float, Path, int]]]:
        """The calls and large tool results of ``path`` no transcript read before holds."""
        calls: list[Call] = []
        results = {}
        opening = True
        for line in self.lines(path):
            if '"usage"' not in line and '"tool_result"' not in line:
                continue
            entry = _entry(line)
            at = _seconds(entry.get("timestamp"))
            if at is None:
                continue
            usage = _usage(entry)
            if usage is not None:
                identity = str(_message(entry)["id"])
                known = self.calls.get(identity)
                output = _count(usage.get("output_tokens"))
                if known is not None:
                    known.output = max(known.output, output)
                    opening = False
                    continue
                split = usage.get("cache_creation")
                call = Call(at, path, _count(usage.get("input_tokens")), _count(usage.get("cache_read_input_tokens")),
                            _count(usage.get("cache_creation_input_tokens")),
                            _count(split.get("ephemeral_1h_input_tokens")) if isinstance(split, dict) else 0,
                            output, opening)
                self.calls[identity] = call
                calls.append(call)
                opening = False
            elif entry.get("type") == "user":
                content = _message(entry).get("content")
                for block in content if isinstance(content, list) else []:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    size, identity = len(_text(block.get("content"))), str(block.get("tool_use_id"))
                    if size > LARGE_RESULT and identity not in self.results:
                        self.results[identity] = results[identity] = (at, path, size)
        return calls, results


def _entry(line: str) -> dict:
    try:
        value = json.loads(line)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _message(entry: dict) -> dict:
    message = entry.get("message")
    return message if isinstance(message, dict) else {}


def _usage(entry: dict) -> dict | None:
    """The usage of an assistant message; None for any other line and for a message the harness made itself, whose
    counts are all 0."""
    message = _message(entry)
    usage = message.get("usage")
    if entry.get("type") != "assistant" or not isinstance(usage, dict) or not message.get("id"):
        return None
    return usage if any(_count(usage.get(key)) for key in (
        "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")) else None


def _count(value: object) -> int:
    return value if isinstance(value, int) else 0


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(block.get("text", "")) for block in content
                     if isinstance(block, dict) and block.get("type") == "text") if isinstance(content, list) else ""


def _seconds(stamp: object) -> float | None:
    try:
        value = datetime.fromisoformat(stamp) if isinstance(stamp, str) else None
    except ValueError:
        return None
    return None if value is None else (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()


# the interval

def _ledger(repo: Path) -> list[dict]:
    """The `kind: report` lines of the repository's integration ledger."""
    common = task_records.git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    path = Path(common).joinpath(*LEDGER)
    if not path.is_file():
        return []
    entries = map(_entry, path.read_text(encoding="utf-8", errors="replace").splitlines())
    return [entry for entry in entries if entry.get("kind") == "report" and isinstance(entry.get("task"), str)]


def interval(reports: list[dict], task: str, now: float) -> tuple[float | None, float]:
    """The latest close of another task before this one's, None without one, and this task's close: the first
    `closed_at` of its lines, else ``now``."""
    closes: dict[str, float] = {}
    for entry in reports:
        at = _seconds(entry.get("closed_at"))
        if at is not None:
            closes[entry["task"]] = min(at, closes.get(entry["task"], at))
    end = closes.pop(task, now)
    return max((at for at in closes.values() if at < end), default=None), end


# reading

def _transcripts(projects: Path, since: float) -> Iterator[tuple[Path, float]]:
    """The session and subagent transcripts changed at or after ``since``, each with the time of its last change."""
    for pattern in ("*/*.jsonl", "*/*/subagents/*.jsonl"):
        for path in projects.glob(pattern):
            try:
                changed = path.stat().st_mtime
            except FileNotFoundError:
                continue
            if changed >= since:
                yield path, changed


def _row(role: str, calls: list[Call], large: Iterable[int]) -> dict:
    calls = sorted(calls, key=lambda call: call.time)
    return {
        "role": role, "sessions": len({call.source for call in calls}), "calls": len(calls),
        **{name: sum(getattr(call, name) for call in calls) for name in TOKENS},
        "max_context": max(call.context for call in calls), "last_context": calls[-1].context,
        "rewritten": sum(call.cache_write for call in calls
                         if not call.opening and call.cache_write * 2 > call.context),
        "large_results": sum(large), "rounds": None, "unsure": None,
    }


def weighted(row: dict | Call) -> float:
    """The cost in input tokens: cache read 0.1, a 5-minute cache write 1.25, a 1-hour one 2, output 5."""
    one = row if isinstance(row, dict) else vars(row)
    return (one["input"] + 0.1 * one["cache_read"] + 1.25 * (one["cache_write"] - one["cache_write_1h"])
            + 2 * one["cache_write_1h"] + 5 * one["output"])


def measure(projects: Path, task: str, opened: float, reports: list[dict], session: str | None, now: float,
            deadline: float) -> tuple[list[dict], float]:
    """One row of counts per role that has calls, and the task's close time."""
    reader = Reader(deadline)
    start, end = interval(reports, task, now)
    since = opened if start is None else min(opened, start)
    briefs = [brief for path, changed in _transcripts(projects, since)
              if (brief := reader.brief(path, changed)) is not None]
    rows = []
    began = None
    coordinators = set(projects.glob(f"*/{session}.jsonl")) if session else set()
    for role in ("writer", "reviewer"):
        calls, large = [], []
        for brief in briefs:
            if (brief.task, brief.role) != (task, role):
                continue
            if role == "reviewer" and brief.path.parent.name == "subagents":
                folder = brief.path.parent.parent
                coordinators.add(folder.with_name(f"{folder.name}.jsonl"))
            found, results = reader.read(brief.path)
            calls += found
            large += [size for _, _, size in results.values()]
        if calls:
            rows.append(_row(role, calls, large))
            if role == "writer":
                began = min(call.time for call in calls)
    start = began if start is None else start
    if start is not None:
        calls, large = [], []
        for path in sorted(coordinators):
            found, results = reader.read(path)
            calls += [call for call in found if start < call.time <= end]
            large += [size for at, _, size in results.values() if start < at <= end]
        if calls:
            row = _row("coordinator", calls, large)
            others = [(brief.first, brief.changed) for brief in briefs if brief.first is not None
                      and brief.task != task and brief.task.split("-")[0] == task.split("-")[0]]
            shared = sum(weighted(call) for call in calls if (began is not None and call.time < began)
                         or any(first <= call.time <= last for first, last in others))
            row["unsure"] = round(shared / weighted(row), 3)
            rows.insert(0, row)
    return rows, end


# the store

def store(environ: dict[str, str]) -> Path:
    return stages.pool_directory(environ) / FILE


def records(path: Path) -> list[dict]:
    """The records of the store in order; a line that is not one is skipped."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    return [entry for entry in map(_entry, text.splitlines()) if _is_record(entry)]


def _is_record(entry: dict) -> bool:
    """Whether a line has every field with a value of its kind: text for a name, a number for a count."""
    return (all(isinstance(entry.get(name), str) for name in NAMES) and entry["role"] in ROLES
            and all((entry[name] is None and name in NULLABLE)
                    or (isinstance(entry[name], (int, float)) and not isinstance(entry[name], bool))
                    for name in COUNTS if name in entry) and set(COUNTS) <= set(entry))


def _torn(path: Path) -> bool:
    """Whether the file ends inside a line, as a write that was cut off leaves it."""
    try:
        with path.open("rb") as handle:
            if handle.seek(0, os.SEEK_END) == 0:
                return False
            handle.seek(-1, os.SEEK_END)
            return handle.read(1) != b"\n"
    except FileNotFoundError:
        return False


def _append(path: Path, rows: list[dict]) -> None:
    """The task's lines, written in a single call and never onto a torn last line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows).encode("utf-8")
    if _torn(path):
        data = b"\n" + data
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    try:
        os.write(descriptor, data)
    finally:
        os.close(descriptor)


def record(root: Path, repo: Path, project: str, task: str, task_record: dict, reviews: set[str],
           environ: dict[str, str]) -> tuple[list[dict] | None, list[str]]:
    """Append what the closed ``task`` cost: its stored lines, None when nothing was stored, and the lines the close
    prints. It raises nothing: a close never fails for its cost record. ``reviews`` names the review files still there."""
    try:
        return _record(root, repo, project, task, task_record, reviews, environ)
    except Unrecorded as reason:
        return None, [f"cost not recorded ({reason})"]
    except Exception as error:  # noqa: BLE001 - any failure here is a line, never the close's failure
        detail = (str(error).splitlines() or [""])[0]
        return None, [f"cost not recorded ({type(error).__name__}: {detail})"]


def _opened_after(root: Path, task_record: dict) -> float:
    """A time the task was opened after: the commit time of the governance revision its record binds. No rebase or
    regrouping of the topic moves it. 0, which skips no transcript, when the workspace root lacks the commit."""
    shown = task_records.git(root, "show", "-s", "--format=%ct", f"{task_record.get('governance_revision')}^{{commit}}",
                             check=False).stdout.strip()
    return float(shown) if shown.isdigit() else 0.0


def _record(root: Path, repo: Path, project: str, task: str, task_record: dict, reviews: set[str],
            environ: dict[str, str]) -> tuple[list[dict] | None, list[str]]:
    deadline = time.monotonic() + READ_LIMIT
    config = environ.get(CONFIG_VARIABLE)
    projects = (Path(config) if config else locations.atc_home(environ).parent / ".claude") / "projects"
    if not projects.is_dir():
        return None, []
    path = store(environ)
    held = records(path)
    if any(entry["task"] == task for entry in held):
        return None, []
    reports = _ledger(repo)
    rows, end = measure(projects, task, _opened_after(root, task_record), reports,
                        environ.get(SESSION_VARIABLE), time.time(), deadline)
    if not rows:
        raise Unrecorded(f"no transcript names {task}")
    rounds = reviews | {str(entry.get("file")) for entry in reports
                        if entry["task"] == task and entry.get("role") == "reviewer"}
    until = datetime.fromtimestamp(end, timezone.utc).isoformat(timespec="seconds")
    version = cli_conventions.package_version()
    rows = [{**row, "until": until, "task": task, "project": project, "atc_version": version} for row in rows]
    for row in rows:
        if row["role"] == "reviewer":
            row["rounds"] = len(rounds)
    _append(path, rows)
    one = next(entry for entry in tasks([*held, *rows], project) if entry["task"] == task)
    return rows, [cost_line(one), *(f"SIGNAL {text}" for text in one["signal_lines"])]


# the command

def tasks(entries: Iterable[dict], project: str) -> list[dict]:
    """The project's recorded tasks by close time: weighted costs, the stored rows and the signals of each."""
    grouped: dict[str, dict[str, dict]] = {}
    for entry in entries:
        if entry["project"] == project:
            grouped.setdefault(entry["task"], {})[entry["role"]] = entry
    found = []
    for task, roles in sorted(grouped.items(), key=lambda item: max(row["until"] for row in item[1].values())):
        costs = {role: weighted(row) for role, row in roles.items()}
        one = {"task": task, "until": max(row["until"] for row in roles.values()), "total": sum(costs.values()),
               "costs": costs, "roles": {role: roles[role] for role in ROLES if role in roles}}
        one["signals"], one["signal_lines"] = signals(one, [earlier["total"] for earlier in found[-HIGH_TASKS:]])
        found.append(one)
    return found


def signals(one: dict, earlier: list[float]) -> tuple[list[str], list[str]]:
    """The signals of a task, as names and as the lines a close prints, against the totals of the tasks before it."""
    names, lines = [], []
    coordinator = one["roles"].get("coordinator")
    if coordinator and coordinator["last_context"] >= CONTEXT_SIGNAL:
        names.append("CONTEXT")
        lines.append(f"CONTEXT {thousands(coordinator['last_context'])}: compact this session after the report")
    for role in ("writer", "reviewer"):
        row = one["roles"].get(role)
        if row and row["rewritten"] >= REWRITE_SIGNAL:
            names.append("REWRITE")
            lines.append(f"REWRITE {PLURAL[role]} {thousands(row['rewritten'])}: context written again, after a wait or a compaction")
    if len(earlier) >= HIGH_LEAST and one["total"] >= HIGH_FACTOR * median(earlier):
        names.append("HIGH")
        lines.append(f"HIGH {thousands(one['total'])}, median {thousands(median(earlier))}")
    return list(dict.fromkeys(names)), lines


def thousands(value: float) -> str:
    return f"{value / 1000:.0f}k"


def cost_line(one: dict) -> str:
    parts = []
    for role, row in one["roles"].items():
        unsure = f" ({row['unsure']:.0%} may belong to other tasks)" if role == "coordinator" else ""
        parts.append(f"{PLURAL[role]} {thousands(one['costs'][role])}{unsure}")
    return f"cost {thousands(one['total'])}: {', '.join(parts)}"


def table(lines: list[list[str]]) -> list[str]:
    widths = [max(len(line[index]) for line in lines) for index in range(len(lines[0]))]
    return ["  ".join(cell.rjust(width) if index else cell.ljust(width)
                      for index, (cell, width) in enumerate(zip(line, widths))).rstrip() for line in lines]


def listing(found: list[dict], mean: dict) -> list[str]:
    lines = [["task", "total", "coordinator", "unsure", "writers", "reviewers", "calls", "signals"]]
    for one in found:
        unsure = one["roles"].get("coordinator", {}).get("unsure")
        lines.append([one["task"], thousands(one["total"]),
                      thousands(one["costs"].get("coordinator", 0)), "-" if unsure is None else f"{unsure:.0%}",
                      thousands(one["costs"].get("writer", 0)), thousands(one["costs"].get("reviewer", 0)),
                      str(sum(row["calls"] for row in one["roles"].values())), ",".join(one["signals"]) or "-"])
    lines.append(["mean", thousands(mean["total"]), thousands(mean["coordinator"]), "", thousands(mean["writer"]),
                  thousands(mean["reviewer"]), f"{mean['calls']:.0f}", ""])
    return table(lines)


def detail(one: dict) -> list[str]:
    """One column per role, one line per count."""
    lines = [[one["task"], *(PLURAL[role] for role in one["roles"])],
             ["cost", *(thousands(one["costs"][role]) for role in one["roles"])]]
    for name in COUNTS:
        values = [row[name] for row in one["roles"].values()]
        lines.append([name, *("-" if value is None else f"{value:.0%}" if name == "unsure" else str(value)
                              for value in values)])
    return table(lines)


def mean_of(found: list[dict]) -> dict:
    size = len(found) or 1
    return {"total": round(sum(one["total"] for one in found) / size),
            **{role: round(sum(one["costs"].get(role, 0) for one in found) / size) for role in ROLES},
            "calls": round(sum(row["calls"] for one in found for row in one["roles"].values()) / size, 1)}


def show(project: str, task: str | None, since: str | None, as_json: bool, environ: dict[str, str],
         repo: Path) -> int:
    """`atc task cost`; ``repo``, the project's repository, says whether a ``task`` without a cost exists."""
    path = store(environ)
    try:
        found = tasks(records(path), project)
    except OSError as error:
        raise Refusal("COST_STORE", f"{path}: {error.strerror or error}", f"check that {path} can be read",
                      cli_conventions.ERROR) from None
    if task is not None:
        found = [one for one in found if one["task"] == task]
        if not found:
            task_records.task_record(repo, task)
            raise Refusal("NO_COST_RECORD", f"{task} has no cost record",
                          f"to record a closed task's cost while its record exists: atc task close {task}")
    elif since:
        found = [one for one in found if one["until"] >= since]
    else:
        found = found[-LISTED:]
    if as_json:
        print(json.dumps({"tasks": [{"task_id": one["task"], "total": round(one["total"]), "roles": one["roles"],
                                     "signals": one["signals"]} for one in found], "mean": mean_of(found)}, indent=2))
    elif not found:
        print("no cost records")
    else:
        print("\n".join(detail(found[0]) + [f"SIGNAL {text}" for text in found[0]["signal_lines"]]
                        if task is not None else listing(found, mean_of(found))))
    return cli_conventions.OK
