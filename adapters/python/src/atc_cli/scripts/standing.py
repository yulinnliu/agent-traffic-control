#!/usr/bin/env python3
"""The Owner's standing authorization: whether a coordinator may integrate a task by itself, and `atc standing`, which
shows, stops or resumes it (docs/WORKFLOW.md § 5, Pre-authorized work; governance `GIT_WORKFLOW.md` § Standing
authorization).

`git_integrate.py` asks here under `--standing`. Every condition is read from `main`, the reviewed range, the ledger and
the task's review file; none comes from the working tree.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import posixpath
import subprocess
import sys
from typing import TYPE_CHECKING

from atc_testkit import locations
import cli_conventions
import close_out
import git_preflight as gp
from git_preflight import git, rev
import globs
import hook_state
from integration_stop import Refused, stop
import managed_worktree as hw
import policies
import task_authority as ta
import task_records

if TYPE_CHECKING:
    from integration_target import Target

POLICY = f"policies/{policies.STANDING}.yaml"
# The Owner's in every repository, whatever its policy names; the verifier's argv file, which AGENTS.md on main names,
# is added to them.
OWNER_PATHS = (
    "policies/**", "generated/enforcement/**", "scripts/git-hooks/**",
    ".claude/settings*.json", ".claude/hooks/**", ".codex/**",
    "**/AGENTS.md", "**/CLAUDE.md",
    ".github/**", "atc-manifest.yaml",
    ".atc/**",
)
REUSED = "REUSED"
LISTED = 5
NO_REVIEW_YET = "NO_PASS_REVIEW"


def owner_command(task: str, sha: str | None) -> str:
    return f"atc integrate {task}" + (f" --sha {sha}" if sha else "")


def _owners_turn(task: str, sha: str | None) -> str:
    return f"the Owner integrates this one: {owner_command(task, sha)}"


# The stop


def _stop_file(root: Path, environ: dict[str, str]) -> Path:
    return hook_state.state_paths(locations.atc_home(environ), (root / "workspace.yaml").absolute())["standing_stop"]


def stopped_since(root: Path, environ: dict[str, str]) -> str | None:
    """When standing authorizations were stopped, or None while they are in force. The file's presence is the stop:
    one that cannot be read counts, with an unknown time."""
    try:
        since = hook_state.read_json(_stop_file(root, environ))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        since = None
    at = since.get("stopped_at") if isinstance(since, dict) else None
    return at if isinstance(at, str) and at else "an unknown time"


def check_stop(root: Path, environ: dict[str, str], task: str, sha: str | None, *, after_candidate: bool = False) -> None:
    """`STANDING_STOPPED` while standing authorizations are stopped; ``sha`` serves the hint only."""
    since = stopped_since(root, environ)
    if since is not None:
        raise stop("STANDING_STOPPED", f"standing authorizations are stopped since {since}",
                   after_candidate=after_candidate, hint=_owners_turn(task, sha))


# The authorization


def _output(repo: Path, *args: str) -> bytes | None:
    """What Git prints, undecoded, since a file or a path name may hold any bytes; None when it fails."""
    ran = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=gp.git_env(None))
    return ran.stdout if ran.returncode == 0 else None


def in_force(repo: Path, main_tip: str) -> tuple[dict, str]:
    """The policy ``main_tip`` holds and the commit that last changed it, or the stop that says why it grants nothing:
    only a change that came by an integration the Owner ran counts."""
    held = _output(repo, "show", f"{main_tip}:{POLICY}")
    if held is None:
        raise stop("NOT_PREAUTHORIZED", f"main holds no {POLICY}")
    try:
        policy = policies.load_texts({policies.STANDING: held.decode("utf-8")})[policies.STANDING]
    except UnicodeDecodeError:
        raise stop("POLICY_INVALID", f"{POLICY} is not UTF-8") from None
    except policies.PolicyError as exc:
        raise stop("POLICY_INVALID", exc.problems[0]) from None
    commit = git(repo, "log", "-1", "--format=%H", main_tip, "--", POLICY).stdout.strip()
    for line in gp.read_integrations(repo):
        granted = line.get("authority")
        commits = line.get("commits")
        if (isinstance(granted, dict) and granted.get("kind") == "owner_words" and isinstance(commits, list)
                and commit in commits):
            return policy, commit
    raise stop("NOT_PREAUTHORIZED", f"{commit}, the last change of {POLICY}, comes from no integration the Owner ran")


def _listed(paths: list[str]) -> str:
    more = f" and {len(paths) - LISTED} more" if len(paths) > LISTED else ""
    return ", ".join(paths[:LISTED]) + more


def _matches(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(globs.matches(path, pattern) for pattern in patterns)


def _is_owners(path: str, patterns: list[str]) -> bool:
    """Without case, since a host's file system may not tell cases apart; a line break in a name, which no `**`
    crosses, does not take the path out of a glob."""
    return _matches(path.casefold().replace("\n", " "), [pattern.casefold() for pattern in patterns])


def _changes(repo: Path, base: str, tip: str) -> tuple[list[str], list[str]]:
    """The paths the range changes and those among them it removes, a rename counted as a removal and an addition."""
    listed = _output(repo, "diff", "--name-status", "--no-renames", "--ignore-submodules=none", "-z", base, tip)
    if listed is None:
        raise gp.GitError(f"git diff {base} {tip} failed")
    fields = listed.decode("utf-8", "backslashreplace").split("\0")
    pairs = list(zip(fields[::2], fields[1::2]))
    return [path for _, path in pairs], [path for status, path in pairs if status == "D"]


def _finished_task(repo: Path, path: str) -> bool:
    """Whether ``path`` is the record or the design of a closed task, which `atc task create` removes (docs/TASKS.md
    § Closed records)."""
    directory, name = posixpath.split(path)
    task_id, suffix = posixpath.splitext(name)
    if (directory, suffix) not in ((task_records.TASKS_DIR, ".yaml"), (task_records.DESIGN_DIR, ".md")):
        return False
    return ta.RECORD_ID.fullmatch(task_id) is not None and task_records.is_finished(repo, task_id)


def _check_level(t: Target, task: str) -> None:
    record = ta.parse(ta.show(t.repo, t.reviewed, ta.record_path(task))) or {}
    level = record.get("tests")
    if level == "strict":
        raise stop("NOT_PREAUTHORIZED", "the task is strict")
    held = ta.parse(ta.show(t.repo, t.main_tip, ta.record_path(task))) or {}
    if held.get("tests") == "strict":
        raise stop("NOT_PREAUTHORIZED", "the task is strict in main's copy of its record")
    if level not in task_records.TESTS:
        raise stop("NOT_PREAUTHORIZED", f"the record of {task} names no test level")


def _kinds_of(t: Target, task: str, policy: dict) -> list[str]:
    """The kinds the range falls under, or the stop that names the paths which leave it to the Owner."""
    base = git(t.repo, "merge-base", t.main_tip, t.reviewed).stdout.strip()
    paths, removed = _changes(t.repo, base, t.reviewed)
    cleared = {path for path in removed if _finished_task(t.repo, path)}
    if lost := [path for path in removed if path not in cleared]:
        raise stop("NOT_PREAUTHORIZED", f"the range removes {_listed(lost)}")
    judged = [path for path in paths if path not in cleared and path != ta.record_path(task)]
    patterns = [*OWNER_PATHS, *(entry["path"] for entry in policy.get("owner", []))]
    if t.verifier is not None:
        patterns.append(posixpath.normpath(t.verifier["argv_file"].replace("\\", "/")))
    if owners := [path for path in judged if _is_owners(path, patterns)]:
        raise stop("NOT_PREAUTHORIZED", f"always the Owner's: {_listed(owners)}")
    if outside := [path for path in judged if not any(_matches(path, kind["paths"]) for kind in policy["kinds"])]:
        raise stop("NOT_PREAUTHORIZED", f"in no pre-authorized kind: {_listed(outside)}")
    return [kind["name"] for kind in policy["kinds"] if any(_matches(path, kind["paths"]) for path in judged)]


def _review_of(t: Target, task: str, sha: str, check: bool) -> str | None:
    """The name of the review file that carries the authorization; None under ``check`` while no review names
    ``sha``, with the warning that says so."""
    newest = close_out.latest_review(task, dict(os.environ))
    if check and (newest is None or not sha.startswith(newest[0])):
        if not any(warning.startswith(NO_REVIEW_YET) for warning in t.warnings):
            t.warnings.append(f"{NO_REVIEW_YET}: no review names {sha} yet; the other conditions were checked")
        return None
    if newest is None:
        raise stop("NO_PASS_REVIEW", f"{task} has no review")
    named, verdict, report = newest
    if verdict != "PASS" or not sha.startswith(named):
        raise stop("NO_PASS_REVIEW", f"the newest review of {task} is {report.name}, {verdict or 'no verdict'}")
    lines = [line.strip() for line in report.read_text(encoding="utf-8").splitlines() if line.strip()]
    if lines[-1] != f"{owner_command(task, sha)} --standing":
        raise stop("NOT_PREAUTHORIZED", f"the last line of {report.name} is not the --standing command")
    return report.name


def authority(t: Target, reuse_reason: str | None, *, check: bool = False) -> dict:
    """The `authority` a standing integration of ``t`` records, or the stop of the first condition that fails. Under
    ``check`` a review still to be written is a warning on ``t``, not a stop."""
    task, sha = t.binding.tasks[0], t.carried_from or t.reviewed
    try:
        if t.binding.records_only:
            raise stop("NOT_PREAUTHORIZED", "the range changes only task records")
        policy, commit = in_force(t.repo, t.main_tip)
        _check_level(t, task)
        kinds = _kinds_of(t, task, policy)
        review = _review_of(t, task, sha, check)
        if reuse_reason != REUSED:
            raise stop("NOT_VERIFIED", f"no reusable candidate run: {reuse_reason}")
    except Refused as refusal:
        refusal.hint = {
            "NOT_PREAUTHORIZED": _owners_turn(task, sha),
            "POLICY_INVALID": f"correct {POLICY} on main; until then the Owner integrates: {owner_command(task, sha)}",
            "NO_PASS_REVIEW": f"the reviewer's PASS on {sha} comes first",
            "NOT_VERIFIED": f"atc test {task} --candidate --sha {sha}",
        }.get(refusal.token, refusal.hint)
        raise
    return {"kind": "standing", "policy_commit": commit, "kinds": kinds, "review": review}


# atc standing


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atc standing", allow_abbrev=False, **cli_conventions.form(
        "Show, stop or resume the integrations a coordinator runs by itself.",
        "A repository's policies/standing-integration.yaml on main names the kinds of work its coordinator\n"
        "integrates with atc integrate --standing. --stop ends that in every repository of the workspace at once\n"
        "and any session may run it; --resume is the Owner's.",
        exit="0 shown, stopped or resumed; 2 ERROR", see="docs/WORKFLOW.md § 5"))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--stop", action="store_true", help="stop standing authorizations in the whole workspace")
    action.add_argument("--resume", action="store_true", help="lift the stop (the Owner's)")
    cli_conventions.add_json(parser)
    return parser


def _set_stop(path: Path, stopped: bool) -> None:
    """Write or remove the stop file; a stop already set keeps its time."""
    try:
        if not stopped:
            hook_state.remove(path)
        elif not os.path.lexists(path):
            hook_state.write_json(path, {"stopped_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    except OSError as error:
        raise cli_conventions.Refusal("WRITE_FAILED", f"{path}: {error.strerror or error}",
                                      "make the path the line names writable, then run it again",
                                      cli_conventions.ERROR) from None


def _project(project: hw.Project, problem: cli_conventions.Refusal | None) -> dict:
    """What ``project`` pre-authorizes: its kinds, or why its file grants none."""
    kinds, detail = [], None
    if problem is not None:
        detail = problem.detail.removeprefix(f"{project.name}: ")
    else:
        repo = Path(project.repo)
        tip = rev(repo, "main")
        try:
            if tip is not None and _output(repo, "cat-file", "-e", f"{tip}:{POLICY}") is not None:
                kinds = [kind["name"] for kind in in_force(repo, tip)[0]["kinds"]]
        except Refused as refusal:
            detail = refusal.detail
    return {"project": project.name, "kinds": kinds, "detail": detail}


def _projects(root: Path) -> list[dict]:
    try:
        with gp.memo():
            return [_project(project, problem) for project, problem in hw.repositories(hw.workspace(root))]
    except gp.GitError as error:
        raise Refused("GIT_FAILED", str(error)) from None


def _line(row: dict) -> str:
    said = f"not in force, {row['detail']}" if row["detail"] else ", ".join(row["kinds"]) or "none"
    return f"  {row['project']}: {said}"


def main(argv: list[str] | None = None, root: Path = hw.ROOT, environ: dict[str, str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    environ = dict(os.environ) if environ is None else environ
    verdict, said = (("UPDATED", "UPDATED standing: stopped") if args.stop
                     else ("RESET", "RESET standing: in force") if args.resume else ("OK", None))
    rows: list[dict] = []
    try:
        if said is not None:
            _set_stop(_stop_file(root, environ), args.stop)
            if not args.json:
                print(said)
                return cli_conventions.OK
        since = stopped_since(root, environ)
        rows = _projects(root)
    except cli_conventions.Refusal as refusal:
        if said is None or refusal.token == "WRITE_FAILED":
            return cli_conventions.refuse(refusal, args.json)
        # The stop is set or lifted whatever the map says.
        print(f"WARNING {refusal.token}: {refusal.detail}; the projects are not listed", file=sys.stderr)
    if args.json:
        print(json.dumps({"verdict": verdict, "stopped": since is not None, "projects": rows}, indent=2))
    else:
        print(f"OK standing: {'in force' if since is None else f'stopped since {since}'}")
        print("\n".join(_line(row) for row in rows))
    return cli_conventions.OK


if __name__ == "__main__":
    sys.exit(main())
