"""What an integration runs on: the repository, the branch, the tasks and the verifier, resolved before
anything runs (GIT_WORKFLOW.md § Integrate)."""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil

import cli_conventions
import close_out
import git_preflight as gp
import managed_worktree as hw
import task_authority as ta
import task_records
import verification_section
from git_preflight import git, git_ok, is_ancestor, rev, same_path
from integration_stop import Refused, stop

# `--sha`: the full SHA or a unique prefix (governance `GIT_WORKFLOW.md` § Integrate).
MIN_PREFIX = 12
SHA_FORM = "the full SHA or a unique prefix of 12 or more hexadecimal characters"
OWNER_RUN_QUOTE = "Owner run: approve integration"  # the authority every run records (GIT_WORKFLOW.md § Owner-run commands)
CANDIDATE_REFS = "refs/atc/integration-candidates"
RECORD_CHECK = "record check"


def sha_form(value: str, flag: str) -> str:
    """``value`` lowered when it has the form of a full SHA or a prefix of at least `MIN_PREFIX`, else the stop."""
    value = value.strip().lower()
    if not (MIN_PREFIX <= len(value) <= 40 and all(ch in "0123456789abcdef" for ch in value)):
        raise stop("REVIEWED_SHA_INVALID", f"{flag} must be {SHA_FORM}: {value}")
    return value


def distinguishing(ids: list[str], floor: int) -> list[str]:
    """``ids`` cut to the shortest common length above ``floor`` that tells them apart, kept below 40."""
    for length in range(floor + 1, 40):
        if len({sha[:length] for sha in ids}) == len(ids):
            return [sha[:length] for sha in ids]
    return [sha[:39] for sha in ids]


def resolve_commit(repo: Path, value: str, flag: str) -> str:
    """The full SHA of the one commit ``value`` names, resolved once (governance `GIT_WORKFLOW.md` § Integrate); else the stop."""
    found = git(repo, "rev-parse", "--verify", "--quiet", f"{value}^{{commit}}", check=False).stdout.strip()
    # A ref whose name is hex wins over an abbreviated ID, and a tag's prefix
    # peels to its commit; the flag names a commit, so the ID must start with it.
    if found and found.startswith(value):
        return found
    listed = git(repo, "rev-parse", f"--disambiguate={value}", check=False).stdout.split()
    named = sorted(sha for sha in listed if git_ok(repo, "cat-file", "-t", sha) in ("commit", "tag"))
    if len(named) > 1:
        raise stop("AMBIGUOUS_SHA", f"{flag} {value} matches {len(named)} objects: "
                                    f"{', '.join(distinguishing(named, len(value)))}", evidence={"matches": named})
    if flag == "--sha":
        raise stop("REVIEWED_SHA_UNKNOWN", f"{gp.REASONS['REVIEWED_SHA_UNKNOWN']}: {value}")
    raise stop("REVIEWED_SHA_UNKNOWN", f"the branch tip names no commit in this repository: {value}")


def check_checkout(repo: Path) -> None:
    top = git(repo, "rev-parse", "--show-toplevel").stdout.strip()
    if not same_path(Path(top), repo):
        raise Refused("REPO_NOT_TOP", f"the registered repository {repo} is not the top of the checkout: {top}")
    git_dir, common_dir = git(
        repo, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"
    ).stdout.splitlines()
    if not same_path(Path(git_dir), Path(common_dir)):
        raise Refused("REPO_LINKED_WORKTREE", f"the registered repository {repo} is a linked worktree; register the main checkout")


NOT_CHECKED = {"kind": "not_checked"}


@dataclass
class Binding:
    """The tasks an integration names, its authority, and whether its range changes only task records."""

    tasks: list[str]
    authority: dict
    records_only: bool = False


def local_branches(repo: Path, main: str, *selector: str) -> list[str]:
    names = git(repo, "for-each-ref", "--format=%(refname:short)", *selector, "refs/heads/").stdout.split()
    return sorted(name for name in names if name != main)


def _recovery_ref_at(repo: Path, sha: str) -> bool:
    return any(
        line.split(" ", 1)[-1] == sha
        for line in git(repo, "for-each-ref", "--format=%(refname) %(objectname)", CANDIDATE_REFS).stdout.splitlines()
    )


def render_binding(binding: Binding) -> str:
    """The tasks and the authority by kind; the quote stays in `--json` and the records."""
    tasks = ",".join(binding.tasks)
    records_only = " records-only" if binding.records_only else ""
    return f"task={json.dumps(tasks, ensure_ascii=False)} authority={binding.authority['kind']}{records_only}"


@dataclass
class Target:
    """Every value an integration runs with, resolved before anything runs.

    ``reviewed`` is the source integrated; with a rebased branch it is the rebased
    tip and ``carried_from`` the reviewed SHA whose approval carries over.
    """

    repo: Path
    main: str
    main_tip: str
    branch: str | None
    branch_source: str
    reviewed: str
    binding: Binding
    verify_argv: list[str]
    argv_source: str
    timeout: float
    timeout_source: str
    warnings: list[str] = field(default_factory=list)
    carried_from: str | None = None
    fetched: str = "none"
    project: str = ""
    verifier: dict | None = None

    def line(self) -> str:
        carried = f" carried_from={self.carried_from}" if self.carried_from else ""
        verifier = (
            RECORD_CHECK if self.binding.records_only
            else f"{json.dumps(self.verify_argv, ensure_ascii=False)} ({self.argv_source}) "
                 f"timeout={self.timeout:g}s ({self.timeout_source})"
        )
        return (
            f"resolved: {self.project} main={self.main}@{self.main_tip} fetched={self.fetched} "
            f"branch={self.branch or '-'} ({self.branch_source}) reviewed={self.reviewed}{carried} "
            f"{render_binding(self.binding)} verifier={verifier}"
        )


def resolve_repo(args: argparse.Namespace, root: Path, cwd: str) -> tuple[str, Path]:
    """The project name and main checkout: the project ``args.project`` names (`root` names the workspace
    root), the repository whose declared prefix the record ID carries, or the project holding ``cwd``."""
    try:
        ws = hw.load_workspace(root, dict(os.environ))
    except hw.Stop as exc:
        raise Refused(exc.result.code, f"{exc.result.target}: {exc.result.detail}") from exc
    registered = f"registered: {', '.join(sorted(ws.projects)) or 'none'}"
    root_project = hw.root_project(ws)
    if args.project is not None:
        project = root_project if args.project == root_project.name else ws.projects.get(args.project)
        if project is None:
            raise Refused("UNKNOWN_PROJECT", f"{args.project} is not in {root / 'workspace.yaml'}; {registered}")
        return project.name, Path(project.repo)
    declaring = task_records.declaring(ws, args.task)
    if len(declaring) == 1:
        return declaring[0].name, Path(declaring[0].repo)
    if args.task is not None:
        raise Refused(
            "USAGE",
            f"{args.task} names no record of a declared task prefix",
        )
    project = hw.infer_project(ws, cwd)
    if project is None:
        raise Refused(
            "UNKNOWN_PROJECT",
            f"no --project and the working directory {cwd} is in no registered project; "
            f"{registered}; the workspace root takes --project root",
        )
    return project.name, Path(project.repo)


def infer_branch(repo: Path, reviewed: str, main: str, main_tip: str) -> tuple[str | None, str]:
    """The branch to integrate from the reviewed SHA, or the stop of `GIT_WORKFLOW.md` § Command results."""
    if is_ancestor(repo, reviewed, main_tip):
        if _recovery_ref_at(repo, main_tip):
            # A crash after the update left the candidate on main; the slot's
            # recovery decides whether it is this request's.
            at = local_branches(repo, main, "--points-at", reviewed)
            return (at[0] if len(at) == 1 else None), "recovery"
        raise stop("ALREADY_MERGED", f"the reviewed SHA {reviewed} is already reachable from {main}; nothing to integrate")
    at = local_branches(repo, main, "--points-at", reviewed)
    if len(at) == 1:
        return at[0], "inferred"
    if at:
        raise stop("BRANCH_AMBIGUOUS", f"{gp.REASONS['BRANCH_AMBIGUOUS']} {reviewed}: {', '.join(at)}")
    containing = local_branches(repo, main, "--contains", reviewed)
    if containing:
        raise stop(
            "UNREVIEWED_COMMITS",
            f"no local branch is at the reviewed SHA {reviewed}; these have commits after it: {', '.join(containing)}",
        )
    raise stop("NO_BRANCH_AT_REVIEWED", f"{gp.REASONS['NO_BRANCH_AT_REVIEWED']}: {reviewed}")


def record_branch(repo: Path, reviewed: str, main_tip: str, record_task: str | None) -> tuple[str | None, str]:
    """The integrated branch: the `branch` of the record ``record_task`` in the reviewed tree, which the
    preflight then checks against the reviewed SHA; for a records-only range it must already be at the reviewed
    SHA. ``(None, "")`` sends the caller to `infer_branch`: no record, or a reviewed SHA already on main (a
    recovery or `ALREADY_MERGED`)."""
    record = ta.parse(ta.show(repo, reviewed, ta.record_path(record_task))) if record_task is not None else None
    if record is None or is_ancestor(repo, reviewed, main_tip):
        return None, ""
    branch = record.get("branch")
    tip = rev(repo, f"refs/heads/{branch}") if isinstance(branch, str) and branch else None
    where = f"{gp.REASONS['NO_BRANCH_AT_REVIEWED']}: {reviewed}; {ta.record_path(record_task)} names branch {branch}"
    fix = (f"; the record's branch is the branch integrated, so point {branch} at {reviewed} "
           "or correct the record's branch and re-review")
    if tip is None:
        raise stop("NO_BRANCH_AT_REVIEWED", f"{where}, which is no local branch{fix}")
    if tip != reviewed and ta.scan(repo, git(repo, "merge-base", main_tip, reviewed).stdout.strip(), reviewed).records_only:
        raise stop("NO_BRANCH_AT_REVIEWED", f"{where}, which is not at the reviewed SHA of this records-only range{fix}")
    return branch, "record"


def declared_verifier(repo: Path, main: str, main_tip: str) -> tuple[verification_section.Declaration, list[str] | None, str | None]:
    """The main revision's declaration, its argv, and why that argv is unusable, if it is."""
    shown = git(repo, "show", f"{main_tip}:AGENTS.md", check=False)
    declared = verification_section.declaration(shown.stdout) if shown.returncode == 0 else None
    where = f"AGENTS.md at {main} {main_tip}"
    if declared is None:
        raise stop("VERIFICATION_SECTION_MISSING", f"{where} has no '{verification_section.HEADING}' section")
    if declared.argv_file is None:
        raise stop("VERIFICATION_SECTION_MISSING", f"{where}: '{verification_section.HEADING}' has no 'Verifier argv file:' line")
    argv_text = git(repo, "show", f"{main_tip}:{declared.argv_file}", check=False)
    if argv_text.returncode:
        return declared, None, f"{main} {main_tip} holds no {declared.argv_file}"
    try:
        return declared, verification_section.parse_argv(argv_text.stdout.lstrip("﻿")), None
    except ValueError as exc:
        return declared, None, f"{declared.argv_file} at {main}: {exc}"


def check_executable(argv0: str) -> None:
    """The verifier's executable is on PATH; a path names a file of the candidate."""
    if any(sep and sep in argv0 for sep in (os.sep, os.altsep, "/")):
        return
    if shutil.which(argv0) is None:
        raise Refused("VERIFIER_NOT_FOUND", f"the verifier executable {argv0} is not on PATH")


def resolve_binding(
    args: argparse.Namespace, repo: Path, main: str, main_tip: str, branch: str | None, branch_source: str,
    reviewed: str,
) -> Binding:
    """The tasks of the run and its authority, the Owner's run (governance `GIT_WORKFLOW.md` § Task and authority),
    or the stop that refuses them."""
    words = {"kind": "owner_words", "quote": args.owner_words}
    match = ta.RECORD_ID.fullmatch(args.task or "")
    record_task = args.task if match and task_records.main_prefix(repo, main) == match["prefix"] else None
    if branch is None or branch_source == "recovery":
        # A recovered candidate is already on main; its range was checked by the run that made it,
        # and its authority is resolved here as for any other run.
        if args.task is None:
            raise Refused("USAGE", "the reviewed SHA is already on main; name the integration's task")
        if getattr(args, "verify_only", False):
            return Binding([args.task], dict(NOT_CHECKED))
        if record_task is not None and branch is not None:
            ta.check_record(repo, record_task, reviewed, branch)
        return Binding([args.task], words)
    rng = ta.scan(repo, git(repo, "merge-base", main_tip, reviewed).stdout.strip(), reviewed)
    if record_task is not None and not rng.records_only:
        ta.check_record(repo, record_task, reviewed, branch)
    if rng.records_only:
        tasks = rng.task_ids
        if args.task is not None and args.task not in tasks:
            raise Refused("USAGE", f"{args.task} names no record this records-only range changes: "
                                   f"{', '.join(tasks)}; a records-only range integrates under one of the records "
                                   f"it changes, so name one of them, or add the record of "
                                   f"{args.task} to the range")
    else:
        tasks = [] if args.task is None else [args.task]
    ta.check_range(repo, rng, main_tip, reviewed, may_change=rng.records_only)
    if args.task is None or getattr(args, "verify_only", False):  # `atc test --candidate` checks no authority
        return Binding(tasks, dict(NOT_CHECKED), rng.records_only)
    return Binding(tasks, words, rng.records_only)


def resolve(args: argparse.Namespace, root: Path, cwd: str, steps: cli_conventions.Steps | None = None) -> Target:
    """The target of ``args``; ``steps`` reports the `fetch` step and takes the project's name."""
    reviewed = sha_form(args.reviewed, "--sha")
    rebased = sha_form(args.rebased, "--rebased") if args.rebased is not None else None
    project, repo = resolve_repo(args, root, cwd)
    if steps is not None:
        steps.name = project
    check_checkout(repo)
    with cli_conventions.timed_step(steps, "fetch") as fetching:
        fetched = fetching.value = "none"
        if gp.has_remote(repo):
            if error := gp.fetch_origin(repo):
                raise stop("FETCH_FAILED", f"{gp.REASONS['FETCH_FAILED']}: {error}")
            fetched, fetching.value = gp.REMOTE, "OK"
    main = "main"
    main_tip = rev(repo, main)
    if main_tip is None:
        raise Refused("GIT", f"cannot resolve {main} in {repo}")
    reviewed = resolve_commit(repo, reviewed, "--sha")
    warnings: list[str] = []
    carried_from = None
    if rebased is not None:
        rebased = resolve_commit(repo, rebased, "--rebased")
        if rebased == reviewed:
            raise Refused("USAGE", "the rebased tip equals the reviewed SHA")
        carried_from, reviewed = reviewed, rebased
    match = ta.RECORD_ID.fullmatch(args.task or "")
    record_task = args.task if match and task_records.main_prefix(repo, main) == match["prefix"] else None
    branch, branch_source = record_branch(repo, reviewed, main_tip, record_task)
    if branch is None:
        branch, branch_source = infer_branch(repo, reviewed, main, main_tip)
    try:
        binding = resolve_binding(args, repo, main, main_tip, branch, branch_source, reviewed)
    except ta.Stop as exc:
        raise stop(exc.token, exc.detail) from None
    if binding.records_only:
        return Target(
            repo, main, main_tip, branch, branch_source, reviewed, binding, [], RECORD_CHECK, 0, RECORD_CHECK,
            warnings, carried_from, fetched, project,
        )

    declared, declared_argv, problem = declared_verifier(repo, main, main_tip)
    if declared_argv is None:
        raise Refused("VERIFIER_ARGV_INVALID", f"AGENTS.md declares the verifier argv file {declared.argv_file}, but {problem}")
    argv, argv_source = declared_argv, f"AGENTS.md {declared.argv_file}"

    timeout = verification_section.DEFAULT_TIMEOUT if declared.timeout is None else declared.timeout
    timeout_source = "default" if declared.timeout is None else "AGENTS.md"
    if timeout <= 0:
        raise Refused("VERIFY_TIMEOUT_INVALID", f"AGENTS.md at {main} declares a verifier timeout that is not greater than zero")

    check_executable(argv[0])
    verifier = {
        "argv_file": declared.argv_file, "timeout": timeout,
    }
    return Target(
        repo, main, main_tip, branch, branch_source, reviewed, binding,
        argv, argv_source, timeout, timeout_source, warnings, carried_from, fetched, project, verifier,
    )


def target_args(task: str, sha: str | None, root: Path, *, check: bool, verify_only: bool = False,
                environ: dict[str, str] | None = None) -> argparse.Namespace:
    """The resolved request for ``task``: the reviewed SHA from ``sha`` or the newest PASS review, and the
    record's branch tip as the rebased SHA when the tip no longer descends from it."""
    environ = dict(os.environ) if environ is None else environ
    try:
        ws = hw.load_workspace(root, environ)
    except hw.Stop as exc:
        raise Refused(exc.result.code, f"{exc.result.target}: {exc.result.detail}") from exc
    declaring = task_records.declaring(ws, task)
    if len(declaring) != 1:
        raise Refused("UNKNOWN_TASK", f"{task} is no record ID whose prefix one registered repository declares")
    repo = Path(declaring[0].repo)
    if sha is None:
        found = close_out.latest_pass_review(task, environ)
        if found is None:
            raise stop("NO_PASS_REVIEW", f"no PASS review report for {task} under ~/.atc/reports")
        sha = found[0]
        if len(sha) < MIN_PREFIX:
            raise stop("REVIEWED_SHA_INVALID", f"the review report {found[1].name} names {sha}, shorter than "
                                               f"{MIN_PREFIX} characters")
    reviewed = resolve_commit(repo, sha_form(sha, "--sha"), "--sha")
    args = argparse.Namespace(project=declaring[0].name, task=task, reviewed=reviewed, rebased=None,
                              owner_words=OWNER_RUN_QUOTE, check=check, verify_only=verify_only)
    # The branch is the one the record in the reviewed tree names, as `resolve` takes it; another copy of the
    # record on some other branch must not decide the rebase.
    in_reviewed = ta.parse(ta.show(repo, reviewed, ta.record_path(task)))
    if in_reviewed is None:
        # The reviewed commit holds no record of the task: nothing to rebase, and `resolve` judges the range.
        try:
            task_records.task_record(repo, task)
        except cli_conventions.Refusal as refusal:
            raise Refused("TASK_NOT_FOUND", refusal.detail) from None
        return args
    named = in_reviewed.get("branch")
    branch = named if isinstance(named, str) and named else None
    tip = rev(repo, f"refs/heads/{branch}") if branch else None
    main_tip = rev(repo, "main")
    if tip is None or tip == reviewed or (main_tip and is_ancestor(repo, reviewed, main_tip)) or (
            main_tip and is_ancestor(repo, tip, main_tip)):
        return args
    if is_ancestor(repo, reviewed, tip):
        raise stop("UNREVIEWED_COMMITS", f"{branch} at {tip} has commits after the reviewed SHA {reviewed}")
    args.rebased = tip
    return args


def branch_tip(task: str, root: Path) -> str:
    """The tip of the branch the record of ``task`` names."""
    try:
        ws = hw.load_workspace(root, dict(os.environ))
    except hw.Stop as exc:
        raise Refused(exc.result.code, f"{exc.result.target}: {exc.result.detail}") from exc
    declaring = task_records.declaring(ws, task)
    if len(declaring) != 1:
        raise Refused("UNKNOWN_TASK", f"{task} is no record ID whose prefix one registered repository declares")
    repo = Path(declaring[0].repo)
    try:
        branch, _ = task_records.task_record(repo, task)
    except cli_conventions.Refusal as refusal:
        raise Refused("TASK_NOT_FOUND", refusal.detail) from None
    tip = rev(repo, f"refs/heads/{branch}") if branch else None
    if tip is None:
        raise stop("NO_BRANCH_AT_REVIEWED", f"the branch {branch} the record of {task} names is no local branch")
    return tip
