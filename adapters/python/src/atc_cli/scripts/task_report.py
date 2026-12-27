"""`atc task report`: a writer's step report with the range, the recorded test runs and the integration check of the
branch's tip (docs/TASKS.md § Step report)."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
import io
import json
import os
from pathlib import Path

from atc_testkit import elapsed, locations, stages
import cli_conventions
from cli_conventions import Refusal
import git_integrate
import managed_worktree as hw
import task_records

REPORTS = "reports"
COMMANDS = ("test", "mutants")
NOT_STATED = "not stated"
NO_RUN = "Tests: MISSING"
MOST_LINES = 40  # governance DELIVERY.md § 8.1
MOST_CHARACTERS = 3000


@dataclass
class Stated:
    """What only the writer knows, from the options."""
    done: str | None = None
    deviations: list[str] = field(default_factory=list)
    open: list[str] = field(default_factory=list)
    guards: list[str] = field(default_factory=list)
    next: str | None = None

    def lines(self, addition: bool) -> list[str]:
        """The options' lines; an ``addition`` holds only those given."""
        found = []
        for label, value in (("Scope completed", self.done), ("Deviations", self.deviations),
                             ("Open items", self.open), ("Guards", self.guards), ("Next action", self.next)):
            if not value and (addition or label == "Guards"):
                continue
            if isinstance(value, list) and value:
                found += [f"{label}:", *(f"- {item}" for item in value)]
            else:
                found.append(f"{label}: {value or NOT_STATED}")
        return found


def test_lines(task: str, sha: str, records: list[dict]) -> list[str]:
    """One line per stage of the runs recorded at ``sha``: the latest of each, and how many before it failed."""
    latest = {}
    failed: dict[tuple, int] = {}
    for record in records:
        named = str(record.get("task") or "").split(elapsed.TASK_SEPARATOR)
        if task in named and record.get("sha") == sha and record.get("command") in COMMANDS:
            key = record["command"], record.get("stage")
            earlier = latest.pop(key, None)
            if earlier is not None and earlier.get("result") == "FAIL":
                failed[key] = failed.get(key, 0) + 1
            latest[key] = record
    lines = []
    for (command, stage), record in latest.items():
        counts = [f"{record[key]} {key}" for key in ("passed", "failed", "skipped") if isinstance(record.get(key), int)]
        before = [f"after {failed[command, stage]} failed run(s)"] if (command, stage) in failed else []
        lines.append("Tests: " + ", ".join([f"{record.get('result')} {command} {stage}", *counts, *before]))
    return lines or [f"{NO_RUN}, no run recorded at {sha}"]


@dataclass(frozen=True)
class Checked:
    """How `atc integrate ID --sha SHA --check` ended: its exit's word (`CHECK`, `STOP` or `ERROR`), its token (`None`
    for `CHECK`), the line the report shows, its hint and its warnings. An addition runs none."""

    verdict: str | None
    reason: str | None
    line: str | None
    hint: str | None
    warnings: list[str]


def run_check(task: str, sha: str, root: Path) -> Checked:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = git_integrate.main([task, "--sha", sha, "--check"], root=root)
    said = err.getvalue().splitlines()
    warnings = [line for line in said if line.startswith("WARNING ")]
    if code == cli_conventions.OK:
        return Checked("CHECK", None, (out.getvalue().strip().splitlines() or ["MISSING, no verdict"])[-1], None, warnings)
    hint = next((line.removeprefix("hint: ") for line in said if line.startswith("hint: ")), None)
    line = next((line for line in said if line.startswith(("STOP ", "ERROR "))), None)
    if line is None:
        return Checked("ERROR", None, f"MISSING, exit {code}", hint, warnings)
    verdict, reason = line.split()[:2]
    return Checked(verdict, reason.rstrip(":"), f"MISSING, {line.removeprefix('ERROR ')}" if verdict == "ERROR" else line,
                   hint, warnings)


def target_path(directory: Path, task: str, sha: str, stated: Stated, tests: list[str]) -> tuple[Path, list[str]]:
    """The first free name, and the test lines its report takes: ``tests``, the lines of the runs recorded now, for the
    first report. A report that adds to one already there takes them when none before it names a run; without them
    and without an option there is nothing to add."""
    first = path = directory / f"{task}-{sha}.md"
    number = 2
    told = False
    while os.path.lexists(path):
        told = told or any(line.startswith("Tests: ") and not line.startswith(NO_RUN) for line in
                           path.read_text(encoding="utf-8", errors="replace").splitlines())
        path = directory / f"{task}-{sha}-{number}.md"
        number += 1
    if path == first:
        return path, tests
    new = [] if told or tests[0].startswith(NO_RUN) else tests
    if not new and not stated.lines(addition=True):
        raise Refusal("REPORT_EXISTS", str(first), f"{first} is final; give what you add as an option")
    return path, new


def report(root: Path, environ: dict[str, str], task: str, stated: Stated, *, as_json: bool = False) -> int:
    ws = hw.workspace(root)
    project = task_records.project_of_task(ws, task)
    repo = Path(project.repo)
    branch, record = task_records.task_record(repo, task)
    tip = task_records.git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}", check=False)
    sha = tip.stdout.strip()
    if branch is None or tip.returncode or not sha:
        raise Refusal("NO_BRANCH", f"{task} has no local branch {branch}", f"atc task list {task} shows its status")
    held = hw.find(hw.context(root, environ, project.name), branch)
    if held and task_records.git(Path(held["worktree"]), "status", "--porcelain").stdout.strip():
        raise Refusal("WORKTREE_DIRTY", held["worktree"],
                      f"commit or remove the changes in {held['worktree']}, then run it again")
    path, tests = target_path(locations.atc_home(environ) / REPORTS, task, sha, stated,
                              test_lines(task, sha, elapsed.records(stages.pool_directory(environ))))
    lines = [f"Revision Delivery: {task}, {record.get('title') or branch}"]
    checked = Checked(None, None, None, None, [])
    if path.name != f"{task}-{sha}.md":
        lines += tests + stated.lines(addition=True)
    else:
        base = task_records.git(repo, "merge-base", task_records.MAIN, sha).stdout.strip()
        commits = task_records.git(repo, "rev-list", "--count", f"{base}..{sha}").stdout.strip()
        files = len(task_records.git(repo, "diff", "--name-only", "-z", base, sha).stdout.split("\0")) - 1
        checked = run_check(task, sha, root)
        options = stated.lines(addition=False)
        authority = [name for name, given in (record.get("authority") or {}).items() if given is True]
        lines += [f"Branch: {branch}", f"Range: {base}..{sha}, {commits} commits, {files} files", options[0],
                  *tests, f"Check: {checked.line}",
                  *checked.warnings,
                  f"Rulings: {len(record.get('decisions') or [])} decisions in the record", *options[1:-1],
                  f"Authority used: {', '.join(authority) or 'none'}", options[-1]]
    text = "\n".join(lines) + "\n"
    size = len(text.splitlines())
    if size > MOST_LINES or len(text) > MOST_CHARACTERS:
        raise Refusal("REPORT_TOO_LONG", f"at most {MOST_LINES} lines and {MOST_CHARACTERS} characters",
                      f"shorten the options: {size} lines, {len(text)} characters")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    if as_json:
        print(json.dumps({"verdict": "WROTE", "path": str(path), "test_lines": tests, "check_verdict": checked.verdict,
                          "check_reason": checked.reason, "check_line": checked.line, "hint": checked.hint,
                          "warnings": [line.removeprefix("WARNING ") for line in checked.warnings]}, indent=2))
    else:
        print("\n".join(line for line in (f"WROTE {path}", *tests, checked.line, f"hint: {checked.hint}" if checked.hint else None,
                                          *checked.warnings) if line))
    return cli_conventions.OK
