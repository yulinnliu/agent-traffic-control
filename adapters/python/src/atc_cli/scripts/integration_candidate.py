"""The candidate of an integration: built in its own worktree, verified, recorded and removed
(GIT_WORKFLOW.md § Integrate)."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import time

from atc_testkit import elapsed, locations, owner, scratch, stages, workers as host_workers
import cli_conventions
import git_preflight as gp
import task_records
import verifier_turn
from git_preflight import GitError, git, git_ok, rev
from integration_evidence import (
    EVIDENCE_SCHEMA, FAIL, PASS, REPORT_SCHEMA_UNSUPPORTED, REUSED, SCHEMA_WARNING, candidate_record_path, host_platform,
    read_report, store,
)
from integration_stop import Refused, stop
from integration_target import RECORD_CHECK, Target
from verifier_run import (
    failure_extra, failure_reason, run_verifier, start_verifier_log, verifier_log, write_verifier_log,
)

FULL_SHA = re.compile(r"[0-9a-f]{40}")
CANDIDATE_ID_BYTES = 6
BUDGET_EXCEEDED = "test budget exceeded: optimise the tests or ask the Owner; a retry does not help"
WORKTREE_BRANCH = re.compile(r"[^+/]+\+(?P<topic>.+)")
RECORDS_ONLY = "RECORDS_ONLY"
VERIFIER_FAILURES = ("VERIFICATION_FAILED", "VERIFICATION_TIMEOUT", "CANDIDATE_CHANGED")
ECHO_PREFIX = "  verify: "
CLOCK_COMMAND = "verify"  # the verifier's `command` in timings.jsonl (docs/TESTKIT.md § Stage times)


def topic_name(branch: str) -> str:
    match = WORKTREE_BRANCH.fullmatch(branch)
    if match:
        return match["topic"]
    for prefix in ("topic/", "task/"):
        if branch.startswith(prefix):
            return branch.removeprefix(prefix)
    return branch


def _remove_candidate(repo: Path, candidate_dir: Path) -> str | None:
    """Remove the candidate worktree, forced, locked or dirty, and its owner marker; the warning when it stays.

    A candidate whose directory is gone loses only its own record under ``<git common dir>/worktrees``."""
    if candidate_dir.exists():
        removed = git(repo, "worktree", "remove", "-f", "-f", str(candidate_dir), check=False)
        if removed.returncode:
            return f"candidate worktree retained at {candidate_dir}: {(removed.stderr or removed.stdout).strip()}"
    else:
        try:
            scratch.forget_worktree(Path(git_ok(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")),
                                    candidate_dir)
            gp.memo_invalidate()  # the worktree records changed outside git
        except (GitError, OSError) as error:
            return f"candidate worktree record retained for {candidate_dir}: {error}"
    owner.marker(candidate_dir).unlink(missing_ok=True)
    return None


def _candidate_record(t: Target, verdict: str, expected_main: str, built: Built, result: str) -> dict:
    """The record `atc test --candidate` writes for its candidate (shared/conformance/verification-evidence/README.md)."""
    return {
        "schema": EVIDENCE_SCHEMA,
        "kind": "verify",
        "result": result,
        "candidate_sha": built.candidate_sha,
        "tree": git_ok(t.repo, "rev-parse", f"{built.candidate_sha}^{{tree}}"),
        "clean": result == PASS,
        "expected_main": expected_main,
        "reviewed": t.reviewed,
        **({"carried_over_from": t.carried_from} if t.carried_from else {}),
        "verdict": verdict,
        "task": t.binding.tasks[0] if len(t.binding.tasks) == 1 else None,
        "tasks": t.binding.tasks,
        "verify_argv": t.verify_argv,
        "timeout": t.timeout,
        "platform": host_platform(),
        "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duration_seconds": built.seconds,
        "report": built.report if result == PASS else None,
    }


def record_candidate(t: Target, verdict: str, expected_main: str, built: Built, result: str) -> str | None:
    """Write the candidate record; its path, or ``None`` when it could not be written."""
    try:
        return str(store(candidate_record_path(t.repo, verdict, expected_main, t.reviewed),
                         _candidate_record(t, verdict, expected_main, built, result)))
    except (OSError, GitError):
        return None


def _verify_candidate(
    argv: list[str], candidate_dir: Path, candidate_sha: str, expected_main: str, reviewed: str,
    timeout: float, captures: Path, report_path: Path, built: Built, testkit_inputs: dict[str, str] | None = None,
    echo: Callable[[str], None] | None = None, program: str = "",
) -> str | None:
    """Run the verifier in the candidate; return the isolation warning, if any. ``built`` gets the log's path as soon
    as the log is whole, so that a refusal after it names the log. The verifier's stdout goes
    to the log as it runs, each line also to ``echo``. ``testkit_inputs`` are the only task, project and version
    the verifier's stage-time records name (docs/TESTKIT.md § Stage times)."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    for name in (elapsed.TASK_VARIABLE, elapsed.PROJECT_VARIABLE, elapsed.VERSION_VARIABLE):
        env.pop(name, None)
    env.update({name: value for name, value in (testkit_inputs or {}).items() if value})
    env.update({
        "ATC_INTEGRATION_SHA": candidate_sha,
        "ATC_CANDIDATE_DIR": str(candidate_dir),
        "ATC_EXPECTED_MAIN_SHA": expected_main,
        "ATC_REVIEWED_SOURCE_SHA": reviewed,
        "ATC_VERIFICATION_REPORT": str(report_path),
    })
    descriptor, name = tempfile.mkstemp(prefix="verify-wait-", suffix=".txt", dir=captures)
    os.close(descriptor)
    wait_file = Path(name)
    env[host_workers.WAIT_FILE] = str(wait_file)
    env[host_workers.MAX_WAIT] = f"{timeout:g}"
    inputs = testkit_inputs or {}
    try:
        # one verifier at a time on the host; the wait is outside the verifier's clock (docs/WORKFLOW.md § 5)
        with verifier_turn.turn(os.environ, project=inputs.get(elapsed.PROJECT_VARIABLE, ""),
                                task=inputs.get(elapsed.TASK_VARIABLE, ""), candidate=candidate_sha,
                                log=verifier_log(candidate_dir), timeout=timeout, say=echo or _say):
            live = start_verifier_log(verifier_log(candidate_dir), argv, candidate_dir)
            returncode, stdout, stderr, warning = run_verifier(argv, candidate_dir, env, timeout, captures, wait_file,
                                                               live, echo, program)
        gp.memo_invalidate()  # the verifier is another process and may change the candidate or its refs
        queued = host_workers.wait_total(wait_file)
    finally:
        wait_file.unlink(missing_ok=True)
    if queued:
        stdout += f"\nqueued for host test workers: {queued:.0f}s (not counted toward the {timeout:g}s budget)\n"
    log = write_verifier_log(verifier_log(candidate_dir), argv, candidate_dir, returncode, stdout, stderr)
    built.log = None if log is None else str(log)
    if returncode is None:
        raise stop(
            "VERIFICATION_TIMEOUT", f"candidate verification timed out after {timeout:g}s for {candidate_sha}; "
            f"{BUDGET_EXCEEDED}",
            after_candidate=True, extra=failure_extra(log, stdout, stderr),
        )
    if returncode and stderr.lstrip().startswith(host_workers.WAIT_TIMEOUT):
        lines = stderr.strip().splitlines()
        raise stop(
            host_workers.WAIT_TIMEOUT,
            f"candidate verification for {candidate_sha} waited past its limit for host test workers: "
            f"{' '.join(lines[1:3])}; the candidate was not judged, run it again when the host is free",
            after_candidate=True, extra=failure_extra(log, stdout, stderr),
        )
    if returncode:
        raise stop(
            "VERIFICATION_FAILED",
            f"candidate verification failed for {candidate_sha} (exit {returncode}): {failure_reason(stdout, stderr)}",
            after_candidate=True, extra=failure_extra(log, stdout, stderr),
        )
    if rev(candidate_dir, "HEAD") != candidate_sha:
        raise stop("CANDIDATE_CHANGED", "verification command changed candidate HEAD; candidate SHA is no longer bound", after_candidate=True)
    if git(candidate_dir, "status", "--porcelain").stdout.strip():
        raise stop("CANDIDATE_CHANGED", "verification command dirtied candidate checkout; refusing integration", after_candidate=True)
    return warning


def _check_records(candidate_dir: Path, candidate_sha: str) -> None:
    """The record check in place of the verifier, for a range that changes only `.atc/tasks/`."""
    problems = task_records.problems(candidate_dir)
    if problems:
        raise stop(
            "VERIFICATION_FAILED", f"the record check failed for {candidate_sha}: {problems[0]}",
            after_candidate=True, extra=[f"  {problem}" for problem in problems],
        )
    if git(candidate_dir, "status", "--porcelain").stdout.strip():
        raise stop("CANDIDATE_CHANGED", "the record check dirtied the candidate checkout; refusing integration", after_candidate=True)


@dataclass
class Built:
    """What `build_and_verify` built and found; filled as it goes, so a stop still reports it."""

    candidate_sha: str | None = None
    first_parent: str | None = None
    second_parent: str | None = None
    message: str | None = None
    verification: str = "NOT_RUN"
    seconds: float | None = None
    evidence_reason: str | None = None
    warning: str | None = None
    log: str | None = None
    report: dict | None = None
    cleanup_warning: str | None = None
    reused: dict | None = None

    def fill(self, result: dict) -> None:
        result.update(
            candidate_sha=self.candidate_sha, first_parent=self.first_parent, second_parent=self.second_parent,
            message=self.message, verification=self.verification, verification_seconds=self.seconds,
            evidence_reason=self.evidence_reason,
        )
        if self.reused is not None:
            result["candidate_record"] = self.reused["path"]
        if self.warning:
            result["verification_warning"] = self.warning
        if self.log:
            result["log"] = self.log


@contextmanager
def _verdict_of(built: Built):
    """A verifier or record check that fails, times out or changes the candidate is a `FAIL`; a wait that ends or a
    verifier that never started judged nothing and stays `NOT_RUN` (shared/conformance/CLI.md § JSON fields)."""
    try:
        yield
    except Refused as refusal:
        if refusal.token in VERIFIER_FAILURES:
            built.verification = FAIL
        raise


@contextmanager
def build_and_verify(
    repo: Path, main_before: str, reviewed: str, verdict: str, argv: list[str], timeout: float, built: Built, *,
    branch: str, records_only: bool, timeout_source: str = "", steps: cli_conventions.Steps | None = None,
    reuse: dict | None = None, reuse_reason: str | None = None, command: str = "integrate",
    tasks: list[str] | None = None, project: str = "", program: str = "",
):
    """Build the candidate `atc integrate` would build in a detached worktree under `<tmp>/candidates` (the
    reviewed commit on `FF`, the merge on `NO_FF`), verify it with the verifier, or the record check for a
    records-only range, and remove it when the block ends. It takes no slot and creates no ref (`atc test --candidate`,
    governance `VERIFICATION.md` § Independent review). ``steps`` reports the `candidate` and `verify` steps and the
    verifier's lines as it prints them; ``tasks`` and ``project`` name its stage-time records. ``program`` is the file
    started for ``argv[0]`` (`integration_target.check_executable`).

    With ``reuse``, a passing `atc test --candidate` record of the same candidate stands in for the verifier: an `FF`
    candidate is the reviewed commit and needs no worktree, a `NO_FF` one is built and must hold its tree."""
    tasks = tasks or []
    task = tasks[0] if len(tasks) == 1 else None
    testkit_inputs = cli_conventions.testkit_inputs(project, tasks)
    if reuse is not None and verdict != "NO_FF":
        built.candidate_sha = reviewed
        with cli_conventions.timed_step(steps, "candidate") as outcome:
            outcome.value = REUSED
        _reused(built, reuse, steps, testkit_inputs)
        yield built
        return
    places = locations.locate()
    candidate_root = places.tmp / locations.CANDIDATES
    try:
        candidate_root.mkdir(exist_ok=True)
    except OSError as exc:
        raise locations.Refusal(locations.UNSUITABLE, f"cannot be created: {candidate_root}: {exc}"
                                + locations.UNSUITABLE_FIX) from exc
    candidate_dir = candidate_root / secrets.token_hex(CANDIDATE_ID_BYTES)
    report_path = candidate_dir.with_name(candidate_dir.name + ".report.json")
    created = False
    try:
        with cli_conventions.timed_step(steps, "candidate") as outcome:
            owner.write_marker(candidate_dir, command, repo, task)
            base = main_before if verdict == "NO_FF" else reviewed
            add = git(repo, "worktree", "add", "--detach", str(candidate_dir), base, check=False)
            if add.returncode:
                raise Refused("CANDIDATE_NOT_CREATED", f"could not create isolated candidate worktree: {(add.stderr or add.stdout).strip()}")
            created = True

            if verdict == "NO_FF":
                built.message = f"merge({topic_name(branch)}): integrate reviewed changes"
                merged = git(candidate_dir, "merge", "--no-ff", "--no-edit", "-m", built.message, reviewed, check=False)
                if merged.returncode:
                    git(candidate_dir, "merge", "--abort", check=False)
                    raise Refused("CANDIDATE_MERGE_FAILED", f"candidate merge failed: {(merged.stderr or merged.stdout).strip()}")
            candidate_sha = rev(candidate_dir, "HEAD")
            if candidate_sha is None or not FULL_SHA.fullmatch(candidate_sha):
                raise Refused("CANDIDATE_NOT_CREATED", "candidate did not resolve to a full commit SHA")
            built.candidate_sha = candidate_sha
            if verdict == "NO_FF":
                first, second = git_ok(candidate_dir, "rev-parse", f"{candidate_sha}^1", f"{candidate_sha}^2").split()
                built.first_parent, built.second_parent = first, second
                if (first, second) != (main_before, reviewed):
                    raise stop(
                        "CANDIDATE_CHANGED", f"candidate parent mismatch: {first} {second}; expected {main_before} {reviewed}",
                        after_candidate=True,
                    )
            elif candidate_sha != reviewed:
                raise stop("CANDIDATE_CHANGED", f"FF candidate is {candidate_sha}, expected reviewed SHA {reviewed}", after_candidate=True)
            outcome.value = f"OK {candidate_sha}"

        started = time.monotonic()
        if reuse is not None:
            tree = git_ok(candidate_dir, "rev-parse", f"{candidate_sha}^{{tree}}")
            if tree != reuse["candidate_tree"]:
                raise stop("CANDIDATE_CHANGED",
                           f"candidate tree {tree} differs from the tree the reuse check read, {reuse['candidate_tree']}",
                           after_candidate=True)
            _reused(built, reuse, steps, testkit_inputs)
            yield built
            return
        if records_only:
            with _verdict_of(built), \
                    cli_conventions.timed_step(steps, "verify", f"{candidate_sha} {RECORD_CHECK}") as outcome:
                _check_records(candidate_dir, candidate_sha)
                outcome.value = f"{RECORDS_ONLY} PASS"
            built.evidence_reason = RECORDS_ONLY
        else:
            evidence = f" RUN (evidence: {reuse_reason})" if reuse_reason else ""
            start = (f"{candidate_sha}{evidence} timeout {timeout:g}s ({timeout_source}) "
                     f"log {verifier_log(candidate_dir)}")
            with _verdict_of(built), cli_conventions.timed_step(steps, "verify", start) as outcome:
                built.warning = _verify_candidate(
                    argv, candidate_dir, candidate_sha, main_before, reviewed, timeout, places.systmp, report_path,
                    built, testkit_inputs, None if steps is None else _echo, program,
                )
                outcome.value = PASS
            built.report, built.evidence_reason = read_report(report_path)
            if built.evidence_reason == REPORT_SCHEMA_UNSUPPORTED:
                built.warning = "; ".join(filter(None, (built.warning, SCHEMA_WARNING)))
        built.verification = "PASS"
        built.seconds = round(time.monotonic() - started, 1)
        yield built
    finally:
        report_path.unlink(missing_ok=True)
        if created:
            built.cleanup_warning = _remove_candidate(repo, candidate_dir)
        else:
            owner.marker(candidate_dir).unlink(missing_ok=True)


def _say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _echo(line: str) -> None:
    """One line the verifier printed, on stderr as it lands (docs/WORKFLOW.md § 5. The Owner integrates)."""
    print(f"{ECHO_PREFIX}{line}", file=sys.stderr, flush=True)


def _reused(built: Built, reuse: dict, steps: cli_conventions.Steps | None, testkit_inputs: dict[str, str]) -> None:
    """A passing `atc test --candidate` record stands in for the verifier; its stage-time record says so."""
    built.reused = reuse
    built.report = reuse["report"]
    built.verification = "PASS"
    built.seconds = 0.0
    with cli_conventions.timed_step(steps, "verify") as outcome:
        outcome.value = f"{REUSED} {reuse['path']} (verified {reuse['verified_at']})"
    environ = {**os.environ, **testkit_inputs}
    elapsed.Clock.create(elapsed.task_of(environ), built.candidate_sha or "", CLOCK_COMMAND,
                         stages.pool_directory(environ), environ).reused(show=False)
