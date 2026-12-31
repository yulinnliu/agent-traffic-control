#!/usr/bin/env python3
"""`atc task close`: a task's worktree and branch, scratches and report files (docs/TASKS.md § Close-out).

Rules: governance `DELIVERY.md` § Close-out. Report files are also read here for `atc integrate`, which takes
the reviewed SHA from the newest PASS review.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys


from atc_testkit import locations, scratch
import cli_conventions
from cli_conventions import Refusal
import managed_worktree as hw
import task_costs
import task_records

INTEGRATIONS = ("atc", "integrations.jsonl")
ITEMS = ("worktree", "scratches", "reports")
REPORTS = "reports"
CONSENT = "CONSENT"
LOCKED_TASK = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]{1,7}-[0-9]{4}(?![0-9])")


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                          env=task_records._env(), stdin=subprocess.DEVNULL)


def integrated(repo: Path, task: str) -> dict:
    """The line of the task's latest integration whose candidate local ``main`` contains."""
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    try:
        lines = Path(common).joinpath(*INTEGRATIONS).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    candidates = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if (isinstance(entry, dict) and entry.get("task") == task and not entry.get("records_only")
                and isinstance(entry.get("candidate_sha"), str)):
            candidates.append(entry)
    for entry in reversed(candidates):
        if git(repo, "merge-base", "--is-ancestor", entry["candidate_sha"], "main").returncode == 0:
            return entry
    raise Refusal("NOT_INTEGRATED", f"no integration of {task} is on main",
                  f"integrate it first (atc integrate {task}), or close it with --abandon")


def _rev(repo: Path, spec: str) -> str | None:
    run = git(repo, "rev-parse", "--verify", "--quiet", spec)
    return run.stdout.strip() if run.returncode == 0 and run.stdout.strip() else None


def squash_integrated(repo: Path, entry: dict, branch: str | None) -> bool:
    """Whether ``entry`` records an Owner-authorized squash of the branch's tip (GIT_WORKFLOW.md § Explicitly
    authorized squash): its squash commit, on ``main``, has the recorded target tip as its only parent and the
    recorded source tip's tree, and the branch still ends at that source tip."""
    authority = entry.get("authority")
    source, target, squash = entry.get("reviewed"), entry.get("main_before"), entry["candidate_sha"]
    if (entry.get("kind") != "squash" or branch is None or not isinstance(authority, dict)
            or authority.get("kind") != "owner_words" or not isinstance(authority.get("quote"), str)
            or not authority["quote"].strip() or not isinstance(source, str) or not isinstance(target, str)):
        return False
    parents = git(repo, "rev-list", "--parents", "-n", "1", squash).stdout.split()[1:]
    tree = _rev(repo, f"{squash}^{{tree}}")
    return (parents == [_rev(repo, f"{target}^{{commit}}")] and tree is not None
            and tree == _rev(repo, f"{source}^{{tree}}")
            and _rev(repo, f"refs/heads/{branch}") == _rev(repo, f"{source}^{{commit}}"))


def keep_of(record: dict, task: str) -> set[str]:
    keep = record.get("keep", [])
    if not isinstance(keep, list) or not set(keep) <= set(ITEMS):
        raise Refusal("RECORD_INVALID", f"{task}: keep is a list of {', '.join(ITEMS)}",
                      task_records.record_hint(task), cli_conventions.ERROR)
    return set(keep)


def _real(path: str | Path) -> Path:
    return Path(os.path.normcase(os.path.realpath(path)))


def task_scratches(tmp: Path, task: str, worktree: Path | None) -> list[str]:
    """The scratches whose registry line names ``task`` or whose tree lies inside the task's worktree."""
    inside = _real(worktree) if worktree is not None else None
    return [row.scratch for row in scratch.registered(tmp)
            if row.task == task or (inside is not None and row.tree.strip() and _real(row.tree).is_relative_to(inside))]


def unregistered_entries(tmp: Path, task: str, taken: list[str]) -> list[Path]:
    """The entries under ``tmp``, files included, named for ``task`` (``_named_for``) that are not among ``taken``."""
    try:
        children = sorted(tmp.iterdir())
    except OSError:
        return []
    return [child for child in children
            if _named_for(child.name, task) and not any(locations.same_path(child, path) for path in taken)]


def other_reports(reports: Path, task: str) -> list[Path]:
    """The entries of ``~/.atc/reports`` named for ``task`` that the close does not delete: all but `<ID>-*.md`."""
    deleted = set(reports.glob(f"{task}-*.md"))
    return [entry for entry in unregistered_entries(reports, task, []) if entry not in deleted]


def _named_for(name: str, task: str) -> bool:
    """Whether ``name`` starts with ``task``, both compared without case and with ``-`` and ``_`` skipped, and the
    name's own character after that match is the end or not a digit."""
    wanted = [char for char in task.lower() if char not in "-_"]
    index = 0
    for char in wanted:
        while index < len(name) and name[index] in "-_":
            index += 1
        if index == len(name) or name[index].lower() != char:
            return False
        index += 1
    return not name[index:index + 1].isdigit()


REPORT_NAME = re.compile(r"(?P<task>.+?)-(?P<sha>[0-9a-f]{7,40})(?P<review>-review)?\.md")
NEGATIONS = frozenset({"NO", "NOT"})
FILLERS = frozenset({"A", "AN", "YET"})
JOINED_CONDITIONAL = frozenset({"CONDITIONAL-PASS", "CONDITIONAL_PASS"})


def _negated(words: list[str], index: int) -> bool:
    """Whether ``NO`` or ``NOT`` stands before ``words[index]``, across ``A``, ``AN`` and ``YET``."""
    index -= 1
    while index >= 0 and words[index] in FILLERS:
        index -= 1
    return index >= 0 and words[index] in NEGATIONS


def verdict_of(line: str) -> str | None:
    """The first whole-word ``CONDITIONAL PASS``, ``PASS`` or ``FAIL`` of a line in any case, a leading ``#``
    stripped and a negated word skipped; a ``PASS`` that a later, unnegated ``CONDITIONAL`` qualifies before any
    ``FAIL`` is ``CONDITIONAL PASS``."""
    words = [word.upper() for word in re.findall(r"[\w-]+", line.lstrip().lstrip("#"))]
    for index, word in enumerate(words):
        if _negated(words, index):
            continue
        if word in JOINED_CONDITIONAL or (word == "CONDITIONAL" and words[index + 1:index + 2] == ["PASS"]):
            return "CONDITIONAL PASS"
        if word == "FAIL":
            return word
        if word == "PASS" and (not index or words[index - 1] != "CONDITIONAL"):
            for later in range(index + 1, len(words)):
                if words[later] == "FAIL":
                    break
                if words[later] == "CONDITIONAL" and not _negated(words, later):
                    return "CONDITIONAL PASS"
            return word
    return None


def review_verdict(report: Path) -> str | None:
    first = next((line for line in report.read_text(encoding="utf-8").splitlines() if line.strip()), "")
    return verdict_of(first)


def _reviews(task: str, environ: dict[str, str]) -> list[tuple[float, str, Path, str | None]]:
    """The time, SHA, file and verdict of each `<ID>-<sha>-review.md`; the verdict of an unreadable file is None."""
    found = []
    for report in (locations.atc_home(environ) / REPORTS).glob(f"{task}-*-review.md"):
        match = REPORT_NAME.fullmatch(report.name)
        if match is None or match["task"] != task:
            continue
        try:
            written = report.stat().st_mtime
        except OSError:
            continue
        try:
            verdict = review_verdict(report)
        except (OSError, UnicodeError):
            verdict = None
        found.append((written, match["sha"], report, verdict))
    return found


def latest_pass_review(task: str, environ: dict[str, str]) -> tuple[str, Path] | None:
    """The SHA named by the newest `<ID>-<sha>-review.md` whose verdict is PASS, with its file."""
    passed = [review[:3] for review in _reviews(task, environ) if review[3] == "PASS"]
    if not passed:
        return None
    _, sha, report = max(passed)
    return sha, report


def latest_review(task: str, environ: dict[str, str]) -> tuple[str, str | None, Path] | None:
    """The SHA, verdict and file of the newest `<ID>-<sha>-review.md`, whatever its verdict."""
    reviews = _reviews(task, environ)
    if not reviews:
        return None
    _, sha, report, verdict = max(reviews, key=lambda review: review[:3])
    return sha, verdict, report


def report_summary(task: str, report: Path) -> dict:
    """The ledger line of a report file: its role and SHA from the name, a reviewer's verdict from its first line."""
    match = REPORT_NAME.fullmatch(report.name)
    if match is None or match["task"] != task:
        role, sha = "unknown", None
    else:
        role, sha = ("reviewer" if match["review"] else "writer"), match["sha"]
    verdict = review_verdict(report) if role == "reviewer" else None
    return {"kind": "report", "task": task, "role": role, "sha": sha, "verdict": verdict, "file": report.name,
            "closed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def is_writer_report(task: str, report: Path) -> bool:
    """A writer report (`<ID>-<sha>.md`) is deleted with no ledger line."""
    match = REPORT_NAME.fullmatch(report.name)
    return match is not None and match["task"] == task and not match["review"]


def record_report(repo: Path, task: str, report: Path) -> None:
    """Append the report's summary line to the repository's ``integrations.jsonl``; a writer report has none."""
    if is_writer_report(task, report):
        return
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    if not common:
        raise OSError(f"no git common directory for {repo}")
    path = Path(common).joinpath(*INTEGRATIONS)
    line = json.dumps(report_summary(task, report), sort_keys=True) + "\n"
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line)


def rehearse_report(repo: Path, task: str, report: Path) -> str:
    if is_writer_report(task, report):
        return f"DELETE {report} (writer report, no ledger line)"
    try:
        summary = report_summary(task, report)
    except (OSError, UnicodeError) as error:
        return f"REFUSED {report} (ledger: {error})"
    return f"DELETE {report} (ledger line: role {summary['role']}, verdict {summary['verdict'] or 'null'})"


def refuse_a_moved_worktree(ctx: hw.Context, branch: str | None, task: str, again: str) -> None:
    """Refuse the close when no worktree has the record's ``branch`` but one is locked for ``task``, as after a branch
    renamed by hand: the close would pass that worktree by. A lock is for the first task ID in its reason. ``again``
    is the close to run after the fix."""
    if branch is None or hw.find(ctx, branch) is not None:
        return
    for entry in hw.list_worktrees(ctx.project.repo):
        named = LOCKED_TASK.search(entry.get("locked") or "")
        if named is None or named[0] != task:
            continue
        path, has = entry["worktree"], entry.get("branch")
        if hw.branch_present(ctx.project.repo, branch):
            step = f'git -C "{path}" switch {branch}'
        elif has:
            step = f'git -C "{ctx.project.repo}" branch -m {has} {branch}'
        else:
            step = f'git -C "{path}" switch -c {branch}'
        raise Refusal("IDENTITY_MISMATCH", f"{path} is locked for {task} but has {has or 'no branch'} checked out, not "
                      f"the record's branch {branch}", f"{step}, then run {again} again")


def leftover_item(ctx: hw.Context, branch: str, check: bool) -> list[str]:
    """The item lines for the empty directory Git left at the branch's managed path (`hw.remove_leftover`)."""
    try:
        result = hw.remove_leftover(ctx, branch, check)
    except hw.Stop as stop:
        result = stop.result
    if result is None:
        return []
    if result.code != "OK":
        return [f"REFUSED {result.target} ({result.code}: {result.detail})"]
    with_branch = f", branch {branch}" if result.evidence.get("branch_present") else ""
    if check:
        return [f"DELETE {result.target} (empty directory Git left{with_branch})"]
    if result.evidence.get("branch_kept"):
        return [f"DELETED {result.target}", f"REFUSED refs/heads/{branch} (branch kept: {result.evidence.get('git', '')})"]
    return [f"DELETED {result.target}"]


def refused_worktree(target: str, why: hw.Result) -> list[str]:
    """The item lines of a worktree that stays, the link that keeps it first."""
    link = why.evidence.get("reparse_point")
    return [*([f"ANOMALY {link}"] if link else []), f"REFUSED {target} ({why.code}: {why.detail})"]


def worktree_item(ctx: hw.Context, branch: str, task: str, cwd: str, check: bool, abandon: bool,
                  squash: str | None = None) -> list[str]:
    """The item lines for the task's worktree and branch; none when the task has no worktree. A topic
    ``squash`` integrated is removed as an abandoned one is, its tip kept as `archive/<ID>`. A branch that
    survives its worktree's removal, as when it or the archive tag moved meanwhile, is a REFUSED item."""
    archive = abandon or squash is not None
    kept_as = f", squash-integrated as {squash}" if squash else ""
    try:
        target, _ = hw.located(ctx, branch)
    except hw.Stop as stop:
        if stop.result.code == "NO_WORKTREE":
            return [] if archive else leftover_item(ctx, branch, check)
        return [f"REFUSED {stop.result.target} ({stop.result.code}: {stop.result.detail})"]
    if _real(cwd).is_relative_to(_real(target)):
        return [f"REFUSED {target} (the working directory is inside it; run it from elsewhere)"]
    if check:
        try:
            refusal, _, _ = hw.assess(ctx, branch, archive, task)
        except hw.Stop as stop:
            refusal = stop.result
        if refusal is not None:
            return refused_worktree(target, refusal)
        return [f"DELETE {target} (branch {branch}{kept_as}{', archived as archive/' + task if archive else ''})"]
    try:
        result = hw.remove(ctx, branch, archive, task)
    except hw.Stop as stop:
        result = stop.result
    if result.code != "OK":
        return refused_worktree(target, result)
    if result.evidence.get("branch_kept"):
        return [f"DELETED {target}", f"REFUSED refs/heads/{branch} (branch kept: {result.evidence.get('git', '')})"]
    return [f"DELETED {target}"]


def close(root: Path, environ: dict[str, str], cwd: str, task: str, *, check: bool = False, abandon: bool = False,
          verbose: bool = False, as_json: bool = False) -> int:
    ws = hw.workspace(root)
    project = task_records.project_of_task(ws, task)
    repo = Path(project.repo)
    branch, record = task_records.task_record(repo, task)
    squash = None
    if not abandon:
        entry = integrated(repo, task)
        squash = entry["candidate_sha"] if squash_integrated(repo, entry, branch) else None
    keep = keep_of(record, task)
    ctx = hw.context(root, environ, project.name)
    again = f"atc task close {task}{' --abandon' if abandon else ''}{' --check' if check else ''}"
    refuse_a_moved_worktree(ctx, branch, task, again)
    tmp = locations.locate(environ).tmp  # an unsuitable one refuses before anything is removed
    lines: list[str] = []
    worktree = None
    if branch is not None:
        found = hw.find(ctx, branch)
        worktree = Path(found["worktree"]) if found else None
        if "worktree" in keep:
            lines += [f"KEPT {worktree} (record keep)"] if worktree else []
        else:
            lines += worktree_item(ctx, branch, task, cwd, check, abandon, squash)
    scratches = task_scratches(tmp, task, worktree)
    if "scratches" in keep:
        lines += [f"KEPT {item} (record keep)" for item in scratches]
    elif scratches:
        said: list[str] = []
        scratch.clean(scratches, say=said.append, environ=environ, with_runs=True, check=check)
        lines += [line.replace("DELETED ", "DELETE ", 1) if check else line for line in said]
    named = [_parts(line)[1] for line in lines]
    lines += [f"{CONSENT} {directory} (named for the task, not registered to it; deleted only on the Owner's word)"
              for directory in unregistered_entries(tmp, task, scratches)
              if not any(locations.same_path(directory, path) for path in named)]
    reports = locations.atc_home(environ) / REPORTS
    lines += [f"KEPT {entry} (record keep)" if "reports" in keep else
              f"{CONSENT} {entry} (a report the close does not delete; deleted only on the Owner's word)"
              for entry in other_reports(reports, task)]
    for report in sorted(reports.glob(f"{task}-*.md")):
        if "reports" in keep:
            lines.append(f"KEPT {report} (record keep)")
        elif check:
            lines.append(rehearse_report(repo, task, report))
        else:
            try:
                record_report(repo, task, report)
                report.unlink()
                lines.append(f"DELETED {report}")
            except (OSError, UnicodeError) as error:
                lines.append(f"REFUSED {report} ({error})")
    left = None if check else left_of(ctx, repo, branch, task, tmp, locations.atc_home(environ), worktree)

    def cost() -> tuple[list[dict] | None, list[str]]:
        reviews = {report.name for report in reports.glob(f"{task}-*.md") if report.stem.endswith("-review")}
        return task_costs.record(root, repo, project.name, task, record, reviews, environ)

    return report_close(task, lines, check, verbose, as_json, root, again, left, None if check else cost)


def left_of(ctx: hw.Context, repo: Path, branch: str | None, task: str, tmp: Path, home: Path,
            worktree: Path | None) -> dict:
    """What of the task remains after the run: the worktree (registered, or the directory at its managed path),
    the branch, its registered scratches with their dependent runs, its report files, and the unregistered
    entries and other reports named for it."""
    found = hw.find(ctx, branch) if branch else None
    managed = os.path.join(ctx.project.worktrees, branch) if branch else None
    path = found["worktree"] if found else (managed if managed and os.path.lexists(managed) else None)
    scratches = task_scratches(tmp, task, worktree)
    return {"worktree": path,
            "branch": branch if branch and _rev(repo, f"refs/heads/{branch}") else None,
            "scratches": scratches,
            "runs": sorted({run for item in scratches for run in scratch.dependent_runs(tmp, item)
                            if not any(locations.same_path(run, other) for other in scratches)}),
            "reports": [str(report) for report in sorted((home / REPORTS).glob(f"{task}-*.md"))],
            "unregistered": [str(entry) for entry in (*unregistered_entries(tmp, task, scratches),
                                                      *other_reports(home / REPORTS, task))]}


def left_text(left: dict, root: Path) -> str:
    parts = ([f"worktree {cli_conventions.relative(left['worktree'], root)}"] if left["worktree"] else []) + \
            ([f"branch {left['branch']}"] if left["branch"] else []) + \
            [f"{key} {len(left[key])}" for key in ("scratches", "runs", "reports", "unregistered") if left[key]]
    return "left: " + (", ".join(parts) or "none")


def report_close(task: str, lines: list[str], check: bool, verbose: bool, as_json: bool, root: Path, again: str,
                 left: dict | None = None,
                 cost: Callable[[], tuple[list[dict] | None, list[str]]] | None = None) -> int:
    """Print the run and return its exit code; ``cost`` records the task's cost once the run has ended with exit 0,
    and changes neither. ``again`` is the call to repeat once a refused item is fixed."""
    counts = {word: sum(line.startswith(f"{word} ") for line in lines)
              for word in ("DELETED", "DELETE", "KEPT", "REFUSED", CONSENT)}
    deleted = counts["DELETE" if check else "DELETED"]
    refused = counts["REFUSED"]
    if not refused:
        code = cli_conventions.OK
    elif check or not counts["DELETED"]:
        code = cli_conventions.STOP
    else:
        code = cli_conventions.PARTIAL
    items = []
    for line in lines:
        outcome, target, why = _parts(line)
        items.append({"verdict": outcome, "path": target, "detail": why[:-1] if why.endswith(")") else why or None})
    verdict = "REFUSED" if refused else ("CHECK" if check else "CLOSED")
    held = any(line.startswith("REFUSED ") and "PERMISSION_DENIED: held open: " in line for line in lines)
    others = ", and fix each other REFUSED item" if held and refused > 1 else ""
    hint = (None if not refused else
            f"end or archive the session or process that holds the worktree open{others}, then run {again} again" if held
            else f"each REFUSED item names why; fix it and run {again} again")
    word = "to delete" if check else "deleted"
    refusal = cli_conventions.Refusal("ITEM_REFUSED", f"{refused} refused, {deleted} {word}", hint, code) if refused else None
    if as_json:
        stored, cost_lines = cost() if cost is not None and code == cli_conventions.OK else (None, [])
        result = {"task_id": task, "check": check, "items": items, "counts": {k.lower(): v for k, v in counts.items()},
                  "left": left, "cost": stored, "cost_lines": cost_lines}
        if refusal is not None:
            return cli_conventions.refuse(refusal, True, **result)
        print(json.dumps({"verdict": verdict, "hint": None, **result}, indent=2))
        return code
    shown = [line for line in lines if verbose or line.startswith(("REFUSED ", f"{CONSENT} "))]
    summary = f"{verdict} {task}: {deleted} {word}"
    if counts[CONSENT]:
        summary += f", {counts[CONSENT]} need the Owner's consent"
    if left is not None:
        summary += "; " + left_text(left, root)
    if refusal is not None:
        cli_conventions.refuse(refusal)
    print(summary)
    for line in shown:
        print("  " + _relative_line(line, root))
    if cost is not None and code == cli_conventions.OK:
        sys.stdout.flush()  # the verdict stands before the transcripts are read
        for line in cost()[1]:
            print(line)
    return code


def _parts(line: str) -> tuple[str, str, str]:
    """An item line's outcome, its path, and its reason after the opening parenthesis: the parenthesis that the
    line's last character closes, since a path may hold `` (`` itself; without one the first `` (``."""
    outcome, _, rest = line.partition(" ")
    depth = 0
    for at in range(len(rest) - 1, -1, -1):
        depth += (rest[at] == ")") - (rest[at] == "(")
        if depth <= 0:
            if rest[at] == "(" and rest[at - 1:at] == " ":
                return outcome, rest[:at - 1], rest[at + 1:]
            break
    target, _, why = rest.partition(" (")
    return outcome, target, why


def _relative_line(line: str, root: Path) -> str:
    outcome, target, why = _parts(line)
    return f"{outcome} {cli_conventions.relative(target, root)}" + (f" ({why}" if why else "")
