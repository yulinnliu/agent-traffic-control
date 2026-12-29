"""The pre-push gate skeleton (docs/TESTKIT.md § Pre-push gate); a project's gate script calls ``main``."""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Sequence
import os
from pathlib import Path
import subprocess
import sys
import time

from . import elapsed, evidence, isolation, lint, locations, pace, scratch, selection, stages, stall, timing, \
    workers as workers_module
from .evidence import Decision
from .git import (SelectionError, baseline_deltas, changed_paths, git_env, published_tag_lines, push_ranges,
                  verify_push_checkout)
from .project import Project, StaticCheck

LOG_PATTERN = "prepush-*.log"
CLOCK_COMMAND = "prepush"
CHECKS_STAGE = "checks"
SELECTION_FAILED_EXIT = 2


def _count(value: str) -> int:
    count = stages.flag_count(value)
    if count is None:
        raise argparse.ArgumentTypeError(f"takes {stages.flag_rule()}")
    return count


def _git(root: Path):
    def run(*args: str) -> str:
        result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, env=git_env(),
                                stdin=subprocess.DEVNULL, creationflags=scratch.WINDOW_HIDDEN)
        if result.returncode != 0:
            raise SelectionError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
        return result.stdout
    return run


def pushed_commits(push_lines: Iterable[str]) -> list[str]:
    """The commit each pushed ref ends at, once each, without ref deletions."""
    commits: list[str] = []
    for line in push_lines:
        fields = line.split()
        if len(fields) == 4 and set(fields[1]) != {"0"} and fields[1] not in commits:
            commits.append(fields[1])
    return commits


def _clear_logs(logs: Path) -> None:
    """The directory holds the latest run's logs only; a log that cannot go is named."""
    for log in logs.glob(LOG_PATTERN):
        try:
            log.unlink()
        except OSError as error:
            print(f"pre-push: log of an earlier run left: {log} ({error})", file=sys.stderr)


def _selection(project: Project, push_lines: list[str], explicit: Sequence[str] | None, run_mode: bool, git):
    """The selection for the pushed refs or for explicit paths, and the changed paths."""
    if explicit:
        return project.select(explicit, None), list(explicit)
    if run_mode:
        verify_push_checkout(push_lines, git)
    paths = changed_paths(push_lines, git, missing_remote=project.missing_remote)
    if paths is None:
        chosen = project.select((), None)
        chosen.widen("<push range>", "no merge-base with origin/main")
        return chosen, None
    touched = project.baseline_files.intersection(path.replace("\\", "/") for path in paths)
    deltas = baseline_deltas(push_lines, git, touched, missing_remote=project.missing_remote) if touched else None
    return project.select(paths, deltas), paths


def _bases(project: Project, push_lines: list[str], git) -> dict[str, set[str]]:
    """The commits each pushed commit's ranges start from; none when the ranges cannot be read."""
    try:
        ranges = push_ranges(push_lines, git, missing_remote=project.missing_remote) or []
    except Exception:  # noqa: BLE001 - without a base no chain of integrations covers the push
        ranges = []
    bases: dict[str, set[str]] = {}
    for base, local in ranges:
        bases.setdefault(local, set()).add(base)
    return bases


def _decisions(project: Project, push_lines: list[str], pytest_paths: list[str], git) -> list[Decision]:
    decisions = []
    bases = _bases(project, push_lines, git)
    for pushed in pushed_commits(push_lines):
        try:
            commit = git("rev-parse", pushed + "^{commit}").strip()
        except SelectionError:
            commit = pushed  # an object Git cannot peel to a commit has no record
        decisions.append(evidence.check(git, project.root, commit, pytest_paths, project.stage_list(),
                                        project.argv_file,
                                        dependency_files=project.tests_dependency_files(),
                                        bases=bases.get(pushed, ())))
    return decisions


def _run_checks(project: Project, checks: Iterable[StaticCheck], isolated: isolation.IsolatedRun, logs: Path,
                run: stages.Run, clock: elapsed.Clock | None = None) -> int:
    """Run the static checks up to the first that fails; ``clock`` times them as one ``checks`` stage."""
    started, slowed, ran, code = time.monotonic(), pace.slowed(), 0, 0
    for check in checks:
        log = logs / f"prepush-{check.name}.log"
        code = run(list(check.argv), cwd=project.root / check.cwd, env=isolated.environment("static"), log=log)
        ran += 1
        if code:
            break
    if clock is not None and ran:
        clock.stage(CHECKS_STAGE, time.monotonic() - started, 1, "FAIL" if code else "PASS", summary="",
                    slowed=pace.slowed() - slowed)
    if code:
        print(f"pre-push: {check.token}; push aborted (full output: {log})", file=sys.stderr)
        for line in (lint.failures if check.token == lint.TOKEN else stages.failure_lines)(log):
            print(line, file=sys.stderr)
    return code


def _run_tests(project: Project, push_lines: list[str], pytest_paths: list[str], isolated: isolation.IsolatedRun,
               logs: Path, git, run: stages.Run, workers: stages.Workers | None = None,
               budget: workers_module.Budget | None = None, clock: elapsed.Clock | None = None) -> int:
    decisions = _decisions(project, push_lines, pytest_paths, git)
    for decision in decisions:
        print(evidence.describe(decision), flush=True)
    if decisions and all(decision.reuse for decision in decisions):
        if clock is not None:
            clock.reused()
        return 0
    if not decisions:
        print("pre-push: tests RUN (evidence: NO_PUSHED_COMMIT)", flush=True)
    try:
        outcome = stages.run_stages(
            project.stage_entry(), pytest_paths, cwd=project.root, stage_list=project.stage_list(),
            env_for=lambda stage: isolated.environment(stage.name),
            options_for=lambda stage: isolated.run_options(stage.name),
            log_for=lambda stage: logs / f"prepush-{stage.name}.log", workers=workers, run=run,
            toolchain=isolated.toolchain, budget=budget,
            count=stages.collected_items if run is stages.run_logged else None, clock=clock)
    except workers_module.WaitTimeout as refusal:
        print(f"{refusal.token} {refusal.detail}", file=sys.stderr)
        return refusal.code
    if outcome.token == stages.NO_TESTS_COLLECTED:
        print(f"pre-push: {outcome.token}; push aborted (logs: {logs})", file=sys.stderr)
    elif outcome.token:
        print(f"pre-push: {outcome.token} in the {outcome.stage.name} stage; push aborted "
              f"(full output: {outcome.log})", file=sys.stderr)
        for line in stages.failure_lines(outcome.log):
            print(line, file=sys.stderr)
    return outcome.code


def _clock(project: Project, push_lines: list[str], chosen: selection.Selection,
           paths: Sequence[str] | None) -> elapsed.Clock:
    """The gate's stage times (docs/TESTKIT.md § Stage times): the last pushed commit, the task ``atc push`` names."""
    pushed = pushed_commits(push_lines)
    clock = elapsed.Clock.create(elapsed.task_of(os.environ), pushed[-1] if pushed else "", CLOCK_COMMAND,
                                 stages.pool_directory(os.environ), os.environ, project.root)
    kind = elapsed.kind_of(chosen.pytest_paths())
    clock.select(kind, elapsed.selection_reason(kind, chosen.reasons, None if paths is None else len(paths)))
    return clock


def main(project: Project, argv: Sequence[str] | None = None, stdin: Iterable[str] | None = None,
         run: stages.Run = stages.run_logged) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description="Pre-push gate")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", action="store_true", help="read the pushed refs from stdin and run the gate")
    mode.add_argument("--paths", nargs="+", help="print the selection for these paths and run nothing")
    parser.add_argument("--workers", type=_count, help="the parallel stage's worker count for this run; overrides "
                                                       "test_workers in ~/.atc/config.toml")
    args = parser.parse_args(argv)
    if not args.run:
        return _gate(project, args, stdin, run)
    with pace.following(os.environ, stall.say_error):
        return _gate(project, args, stdin, run)


def _gate(project: Project, args: argparse.Namespace, stdin: Iterable[str] | None, run: stages.Run) -> int:
    workers = budget = None
    if args.run:
        try:
            workers = stages.resolve_workers(args.workers, root=project.root)
            timing.resolve()
            stages.export_stall()
            budget = stages.open_budget(f"pre-push gate {project.root.name}", root=project.root)
        except locations.Refusal as refusal:
            print(f"{refusal.token} {refusal.detail}", file=sys.stderr)
            return refusal.code
    git = _git(project.root)
    push_lines = [] if args.paths else list(sys.stdin if stdin is None else stdin)
    try:
        push_lines, published = published_tag_lines(push_lines, git)
    except Exception as error:  # noqa: BLE001 - any selection failure stops the push
        print(f"pre-push: test selection failed, push aborted: {error}", file=sys.stderr)
        return SELECTION_FAILED_EXIT
    for line in published:
        print(f"pre-push: {line.split()[2]} skipped: its commit is already on a remote-tracking ref", flush=True)
    if published and not any(line.split() for line in push_lines):
        return 0
    try:
        chosen, paths = _selection(project, push_lines, args.paths, args.run, git)
        pytest_paths = chosen.pytest_paths()
    except Exception as error:  # noqa: BLE001 - any selection failure stops the push
        print(f"pre-push: test selection failed, push aborted: {error}", file=sys.stderr)
        return SELECTION_FAILED_EXIT
    print(selection.describe(chosen), flush=True)
    if not args.run:
        return 0
    logs = project.root / stages.LOG_DIRECTORY
    refused = stages.refuse_log_directory(logs)
    if refused:
        return refused
    _clear_logs(logs)
    checks = [check for check in project.checks if check.applies(paths)]
    if not checks and pytest_paths is None:
        return 0
    isolation.drop_hami_variables(os.environ)
    try:
        toolchain = project.tests_toolchain()
        locations.enter()
        work = isolation.create_working_directory()
        locations.enter(work)
    except locations.Refusal as refusal:
        print(f"{refusal.token} {refusal.detail}", file=sys.stderr)
        return refusal.code
    isolated = isolation.IsolatedRun(work, credentials=project.credential_variables,
                                     data_roots=project.data_root_variables, toolchain=toolchain)
    clock = _clock(project, push_lines, chosen, paths)
    code = _run_checks(project, checks, isolated, logs, run, clock)
    if not code and pytest_paths is not None:
        code = _run_tests(project, push_lines, pytest_paths, isolated, logs, git, run, workers, budget, clock)
    if code:
        print(f"pre-push: working directory kept: {work}", file=sys.stderr)
        return code
    why = scratch.remove_tree(work, scratch.working_directory_links(work))
    if why:
        print(f"pre-push: working directory left: {work} ({why})", flush=True)
    return 0
