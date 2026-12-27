#!/usr/bin/env python3
"""Read-only Git preflight for the lifecycle in shared/governance/GIT_WORKFLOW.md.

`push_state()` lists every commit a push of main would carry after `fetch_origin()`, grouped by the
integration that brought it in, for `atc push`. `merge_preflight()` evaluates that file's integration
table for `atc integrate`, and `cleanup_preflight()` judges a worktree's removal for `atc task close`. None
of them writes a branch, the index or the working tree: conflicts are detected with
`git merge-tree --write-tree`, which creates only unreferenced objects, and the fetch updates only
remote-tracking refs. A STOP carries the step that resolves it (governance `GIT_WORKFLOW.md` § Integrate).
"""

from __future__ import annotations

import codecs
import contextlib
import contextvars
import json
import os
import re
import subprocess

from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

import cli_conventions

# Hook-exported variables would redirect every `git -C <repo>` call to the
# hook's own repository.
SCRUBBED_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")
REMOTE = "origin"
INTEGRATIONS = ("atc", "integrations.jsonl")
# The `kind` of a line that records the commits of an earlier integration line written without them.
SUPPLEMENT = "commits"

# A review binds to an object ID, never to a ref or revision expression that
# can move after the review.
REVIEWED_SHA = re.compile(r"[0-9a-fA-F]{12,40}")
SHORT_SHA = 12
AUTHORITY_ENDING = re.compile(r"\s@\s+\S+$")
FULL_SHA_WORD = re.compile(r"\b([0-9a-f]{12})[0-9a-f]{28}\b")
FULL_SHA = re.compile(r"[0-9a-f]{40}")

REASONS = {
    "NO_REVIEWED_SHA": "no reviewed SHA given; integration requires a formal review bound to a commit",
    "SHA_INVALID": "the reviewed SHA is not a full SHA or a prefix of 12 or more hexadecimal characters",
    "SHA_NOT_FOUND": "the reviewed SHA does not resolve to a commit in this repository",
    "AMBIGUOUS_SHA": "the prefix matches several objects in this repository",
    "REVIEW_REWRITTEN": "the reviewed SHA is not an ancestor of the topic tip; reviewed history was rewritten",
    "UNREVIEWED_COMMITS": "the topic tip has commits after the reviewed SHA; review the delta first",
    "ALREADY_MERGED": "the topic tip is already reachable from main; nothing to integrate",
    "CHECKOUT_NOT_ON_MAIN": "the integration checkout is not on main",
    "CHECKOUT_DIRTY": "the integration checkout has uncommitted changes to tracked files",
    "FAST_FORWARD": "main is the merge-base; fast-forward to the reviewed tip",
    "CONFLICT": "main advanced and the merge conflicts; reconcile on the topic branch and re-review",
    "OVERLAP": "main advanced and some files changed on both sides; a reviewer judges semantic overlap",
    "COMPATIBLE": "main advanced with no conflict and no shared file; merge preserving the reviewed commits",
    "NOT_A_WORKTREE": "the path is not a linked worktree of this repository",
    "MAIN_CHECKOUT": "the path is the integration checkout itself, never removable",
    "NOT_MERGED": "the worktree's tip is not reachable from main",
    "WORKTREE_DIRTY": "the worktree has uncommitted or untracked changes",
    "SAFE_TO_REMOVE": "tip reachable from main and tree clean; remove through the repo's own tooling",
    "PUSH_LISTED": "every commit a push of main would carry is listed",
    "BRANCH_AMBIGUOUS": "several local branches point at the reviewed SHA",
    "NO_BRANCH_AT_REVIEWED": "no local branch points at or contains the reviewed SHA",
    "FETCH_FAILED": "git fetch origin failed; main cannot be compared with origin",
    "MAIN_BEHIND_ORIGIN": "local main is behind origin/main",
    "MAIN_DIVERGED_FROM_ORIGIN": "local main and origin/main have diverged",
    "REBASE_REQUIRED": (
        "main advanced and the topic is unpublished (no origin branch is at the reviewed SHA); "
        "rebase it onto main"
    ),
}

_RUN_WITH_REVIEWED = "run again with --sha and the full SHA the formal review named"
_REVIEW_DELTA = "review the delta, or re-review"
_REBASE = (
    "rebase the unpublished topic onto main, then run again; "
    "the approval carries over only when the rebase is clean and every patch-id matches, "
    "otherwise the rebased tip needs a fresh review"
)
_RECONCILE = (
    "reconcile on the topic branch with a new commit (merge main in, or fix forward), "
    "never by rewriting; re-review that commit"
)

# The step that resolves each stop: the `Integrate` table's step for a stop
# that is a row of it, otherwise the `Command results` table's step.
NEXT = {
    "NO_REVIEWED_SHA": _RUN_WITH_REVIEWED,
    "SHA_INVALID": _RUN_WITH_REVIEWED,
    "SHA_NOT_FOUND": _RUN_WITH_REVIEWED,
    "AMBIGUOUS_SHA": "give a longer prefix or the full SHA",
    "REVIEW_REWRITTEN": _REVIEW_DELTA,
    "UNREVIEWED_COMMITS": _REVIEW_DELTA,
    "ALREADY_MERGED": "to close the task: atc task close ID",
    "CHECKOUT_NOT_ON_MAIN": "check out main in the integration checkout, then run again",
    "CHECKOUT_DIRTY": "have the owner of the listed paths commit or remove them, then run again",
    "CONFLICT": _RECONCILE,
    "OVERLAP": "a reviewer judges semantic overlap, then prepare a merge candidate or " + _RECONCILE,
    "BRANCH_AMBIGUOUS": "delete or move the other local branches at the reviewed SHA, or integrate with the task's record ID",
    "NO_BRANCH_AT_REVIEWED": "restore the reviewed topic branch at the reviewed SHA, or " + _RUN_WITH_REVIEWED,
    "FETCH_FAILED": "restore access to origin (network, credentials), then run again",
    "MAIN_BEHIND_ORIGIN": (
        "fast-forward local main to origin/main in the integration checkout "
        "(git merge --ff-only origin/main), then run again; the topic is reassessed against the new main"
    ),
    "MAIN_DIVERGED_FROM_ORIGIN": (
        "the Owner decides how the local-only main commits reach origin "
        "(each is integrated again onto origin/main), then run again; "
        "both sides: git log --oneline --left-right main...origin/main"
    ),
    "REBASE_REQUIRED": _REBASE,
}

# An unpublished topic reaches the current main by a rebase, so these stops
# name that step instead of a reconciling commit.
NEXT_UNPUBLISHED = {
    "CONFLICT": (
        "rebase the unpublished topic onto main and resolve the conflicts; "
        "the rebased tip needs a fresh review"
    ),
    "OVERLAP": _REBASE,
}


class GitError(Exception):
    pass


@dataclass
class Report:
    command: str
    verdict: str
    reason: str
    detail: str = ""
    evidence: dict = field(default_factory=dict)
    next: str | None = None

    def __post_init__(self) -> None:
        self.detail = self.detail or REASONS[self.reason]
        if self.verdict == "STOP" and self.next is None:
            self.next = NEXT[self.reason]

    def as_dict(self) -> dict:
        """The report as the `preflight` field of `--json`."""
        return {"verdict": self.verdict, "reason": self.reason, "detail": self.detail, "hint": self.next,
                "evidence": self.evidence}


def git_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in SCRUBBED_ENV}
    # Stops `git status` from refreshing and rewriting the index of a checkout
    # another agent may be using.
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env.update(extra_env or {})
    return env


# The per-invocation memo of `atc integrate` and `atc test --candidate`: each
# read-only query runs once until something may have changed its answer.
OBJECT, REPOSITORY, REF, READ = "object", "repository", "ref", "read"
_REV_SUFFIX = re.compile(r"(\^\{(commit|tree)\}|\^[0-9]*|~[0-9]*)*")
_STDIN_READS = {("cat-file", "--batch"), ("rev-list", "--stdin"), ("diff-tree", "--stdin")}
_ALWAYS_READ = {"rev-parse", "show", "cat-file", "merge-base", "rev-list", "log", "diff", "ls-tree", "merge-tree",
                "for-each-ref", "status"}
# Flags whose answer depends on the refs, the reflog, the index or the working tree whatever the operands are.
_REF_FLAGS = {"--all", "--branches", "--tags", "--remotes", "--glob", "--exclude", "--reflog", "--walk-reflogs", "-g",
              "--bisect", "--fork-point", "--indexed-objects", "--cached", "--staged", "--no-index", "--check"}


def _object_name(value: str) -> bool:
    """``value`` names an object by its full ID: ``<sha>``, ``<sha>^{commit}``, ``<sha>^2``, ``<sha>:<path>``,
    ``<sha>..<sha>``."""
    if ".." in value:
        return all(_object_name(side) for side in value.split("..", 1))
    head = value.split(":", 1)[0]
    match = FULL_SHA.match(head)
    return bool(match) and _REV_SUFFIX.fullmatch(head[40:]) is not None


def tier(args: tuple[str, ...] | list[str]) -> str | None:
    """The memo tier of the read-only query ``args``: `OBJECT` when every revision is a full object ID,
    `REPOSITORY` for the checkout's own paths and remotes, `REF` for what refs and the working tree decide,
    `READ` for a stdin-fed read the memo neither keeps nor counts as a write; ``None`` for every other
    command, which the memo treats as a write."""
    command, rest = (args[0], list(args[1:])) if args else ("", [])
    if command == "patch-id" or any((command, flag) in _STDIN_READS for flag in rest):
        return READ
    if command == "rev-parse" and ("--show-toplevel" in rest or "--git-common-dir" in rest):
        return REPOSITORY
    if command == "remote" and not rest:
        return REPOSITORY
    if (command, *rest) in (("branch", "--show-current"), ("worktree", "list", "--porcelain")):
        return REF
    if command not in _ALWAYS_READ:
        return None
    if command in ("for-each-ref", "status") or any(arg.split("=", 1)[0] in _REF_FLAGS for arg in rest):
        return REF
    paths = rest.index("--") if "--" in rest else len(rest)
    revisions = [arg.split("=", 1)[1] if arg.startswith("--merge-base=") else arg
                 for arg in rest[:paths] if not arg.startswith("-") or arg.startswith("--merge-base=")]
    revisions = [arg for arg in revisions if not arg.isdigit()]
    if command == "diff" and len(revisions) < 2 and not any(".." in arg for arg in revisions):
        return REF  # one side is the index or the working tree
    return OBJECT if revisions and all(_object_name(arg) for arg in revisions) else REF


@dataclass
class _Memo:
    entries: dict = field(default_factory=dict)
    generation: int = 0

    def invalidate(self) -> None:
        """Drop the `REF` answers: refs, `HEAD`, the index or a worktree may have changed."""
        self.entries = {key: value for key, value in self.entries.items() if value[0] != REF}
        self.generation += 1


_MEMO: contextvars.ContextVar[_Memo | None] = contextvars.ContextVar("atc_git_memo", default=None)


@contextlib.contextmanager
def memo():
    """Keep the answers of read-only git queries for the block: one invocation of `atc integrate` or
    `atc test --candidate`."""
    token = _MEMO.set(_Memo())
    try:
        yield
    finally:
        _MEMO.reset(token)


def memo_invalidate() -> None:
    """Forget the `REF` answers; a change made outside `run_git` calls this."""
    current = _MEMO.get()
    if current is not None:
        current.invalidate()


def _definite(args: tuple[str, ...], returncode: int) -> bool:
    """Whether an `OBJECT` answer is fixed for good: success, or `--is-ancestor`'s "no" between two objects."""
    return returncode == 0 or (args[:2] == ("merge-base", "--is-ancestor") and returncode == 1)


def run_git(repo: Path, args: tuple[str, ...], env: dict[str, str], execute, *, flavor: str,
            input: str | None = None, fresh: bool = False) -> subprocess.CompletedProcess:
    """``execute()``, the git run of a wrapper, through the memo when one is active. ``fresh`` asks git even when
    the memo holds the answer; ``flavor`` names the wrapper, whose decoding is part of the answer."""
    current = _MEMO.get()
    if current is None:
        return execute()
    kind = tier(args)
    if kind in (None, READ):
        result = execute()
        if kind is None:
            current.invalidate()
        return result
    key = (flavor, str(repo), args, input, tuple(sorted((k, v) for k, v in env.items() if k.startswith("GIT_"))))
    if not fresh and key in current.entries:
        return current.entries[key][1]
    result = execute()
    if kind == REPOSITORY and result.returncode != 0:
        return result
    if kind == OBJECT and not _definite(args, result.returncode):
        kind = REF
    current.entries[key] = (kind, result)
    return result


def git(
    repo: Path, *args: str, check: bool = True, extra_env: dict[str, str] | None = None, input: str | None = None,
    fresh: bool = False,
) -> subprocess.CompletedProcess:
    env = git_env(extra_env)
    result = run_git(repo, args, env, lambda: subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        input=input,
    ), flavor="git_preflight", input=input, fresh=fresh)
    if check and result.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {result.stderr.strip() or result.returncode}")
    return result


def git_streamed(repo: Path, *args: str, out: TextIO, extra_env: dict[str, str] | None = None) -> tuple[int, str]:
    """Run git with its stdout and stderr, which carries a hook's output, copied to ``out`` as they arrive;
    its exit code and everything it wrote."""
    process = subprocess.Popen(["git", "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               env=git_env(extra_env))
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    written = []
    with process.stdout:
        while chunk := process.stdout.read1(65536):
            text = decoder.decode(chunk)
            out.write(text)
            out.flush()
            written.append(text)
    written.append(decoder.decode(b"", final=True))
    code = process.wait()
    memo_invalidate()  # a streamed command writes (a push, a hook)
    return code, "".join(written)


def git_ok(repo: Path, *args: str) -> str:
    return git(repo, *args).stdout.strip()


def rev(repo: Path, ref: str, fresh: bool = False) -> str | None:
    result = git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False, fresh=fresh)
    return result.stdout.strip() if result.returncode == 0 else None


def top_and_main(repo: Path) -> tuple[str, str, str]:
    """The top of the checkout holding ``repo`` and the commit of its `main`, each empty when there is none, and
    Git's message on one line, in English."""
    found = git(repo, "rev-parse", "--show-toplevel", "--verify", "--quiet", "refs/heads/main", check=False,
                extra_env={"LC_ALL": "C"})
    top, sha = [*found.stdout.splitlines(), "", ""][:2]
    return top, sha, " ".join(found.stderr.split())


class AmbiguousCommit(cli_conventions.Refusal):
    """A prefix that several commits share; ``matches`` are their full IDs."""

    def __init__(self, detail: str, matches: list[str]) -> None:
        super().__init__("AMBIGUOUS_SHA", detail, NEXT["AMBIGUOUS_SHA"])
        self.matches = matches


def distinguishing(ids: list[str], floor: int) -> list[str]:
    """``ids`` cut to the shortest common length above ``floor`` that tells them apart, kept below 40."""
    for length in range(floor + 1, 40):
        if len({sha[:length] for sha in ids}) == len(ids):
            return [sha[:length] for sha in ids]
    return [sha[:39] for sha in ids]


def commit_named(repo: Path, value: str, where: str, hint: str) -> str:
    """The full SHA of the one commit whose ID starts with ``value``; AMBIGUOUS_SHA with the matches when several do,
    else SHA_NOT_FOUND with ``hint``. ``where`` names the argument in the detail."""
    found = git(repo, "rev-parse", "--verify", "--quiet", f"{value}^{{commit}}", check=False).stdout.strip()
    # A ref whose name is hex wins over an abbreviated ID, and a tag's prefix peels to its commit; ``value`` names a
    # commit, so the ID must start with it.
    if found and found.startswith(value):
        return found
    listed = git(repo, "rev-parse", f"--disambiguate={value}", check=False).stdout.split()
    named = sorted(sha for sha in listed if git_ok(repo, "cat-file", "-t", sha) in ("commit", "tag"))
    if len(named) > 1:
        raise AmbiguousCommit(f"{where} {value} matches {len(named)} objects: "
                              f"{', '.join(distinguishing(named, len(value)))}", named)
    raise cli_conventions.Refusal("SHA_NOT_FOUND", f"{where} {value} names no commit of {repo}", hint)


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", ancestor, descendant, check=False).returncode == 0


def count(repo: Path, range_spec: str) -> int:
    return int(git(repo, "rev-list", "--count", range_spec).stdout.strip())


def has_remote(repo: Path) -> bool:
    return REMOTE in git(repo, "remote").stdout.split()


def fetch_origin(repo: Path) -> str | None:
    """`git fetch origin`; the error text when it fails. A repository without `origin` fetches nothing."""
    if not has_remote(repo):
        return None
    fetched = git(repo, "fetch", "--quiet", REMOTE, check=False, extra_env={"GIT_TERMINAL_PROMPT": "0"})
    if fetched.returncode:
        text = (fetched.stderr or fetched.stdout).splitlines()
        return "; ".join(line.strip() for line in text if line.strip()) or f"exit {fetched.returncode}"
    return None


def origin_tip(repo: Path, main: str) -> str | None:
    return rev(repo, f"refs/remotes/{REMOTE}/{main}")


def published_refs(repo: Path, sha: str) -> list[str]:
    """The origin branches whose tip is ``sha``, as last fetched."""
    names = git(repo, "for-each-ref", "--format=%(refname)", "--points-at", sha, f"refs/remotes/{REMOTE}/").stdout.split()
    return sorted(name.removeprefix("refs/remotes/") for name in names if name != f"refs/remotes/{REMOTE}/HEAD")


def origin_state(repo: Path, main: str, main_tip: str) -> dict:
    """Local main against origin/main as last fetched: both tips and the commits each side lacks."""
    remote = origin_tip(repo, main)
    ahead = count(repo, f"{remote}..{main_tip}") if remote else None
    behind = count(repo, f"{main_tip}..{remote}") if remote else None
    return {"origin_main_tip": remote, "main_ahead_of_origin": ahead, "main_behind_origin": behind}


def origin_stop(state: dict, main: str, main_tip: str) -> tuple[str, str] | None:
    """The stop for a local main that lacks origin/main commits: its reason and detail."""
    ahead, behind, remote = state["main_ahead_of_origin"], state["main_behind_origin"], state["origin_main_tip"]
    if not behind:
        return None
    if ahead:
        return "MAIN_DIVERGED_FROM_ORIGIN", (
            f"local {main} {main_tip} has {ahead} commits origin/{main} lacks, "
            f"and origin/{main} {remote} has {behind} commits local {main} lacks"
        )
    return "MAIN_BEHIND_ORIGIN", f"local {main} {main_tip} is {behind} commits behind origin/{main} {remote}"


def changed_files(repo: Path, base: str, tip: str) -> set[str]:
    out = git(repo, "diff", "--name-only", "--no-renames", base, tip).stdout
    return {line for line in out.splitlines() if line}


def merge_preflight(repo: Path, branch: str, reviewed: str | None, main: str = "main") -> Report:
    topic_tip = rev(repo, branch)
    main_tip = rev(repo, main)
    if topic_tip is None or main_tip is None:
        raise GitError(f"cannot resolve {branch if topic_tip is None else main}")
    merge_base = git(repo, "merge-base", main_tip, topic_tip).stdout.strip()
    ev: dict = {
        "repo": str(repo),
        "branch": branch,
        "topic_tip": topic_tip,
        "main": main,
        "main_tip": main_tip,
        "merge_base": merge_base,
        "topic_commits": count(repo, f"{main_tip}..{topic_tip}"),
        "behind_main": count(repo, f"{topic_tip}..{main_tip}"),
        "reviewed_sha": reviewed,
        "reviewed_state": None,
        "unreviewed_commits": None,
        "checkout_branch": git(repo, "branch", "--show-current").stdout.strip() or None,
        "checkout_dirty_paths": [
            line[3:] for line in git(repo, "status", "--porcelain", "--untracked-files=no").stdout.splitlines()
        ],
        "conflict": None,
        "conflict_files": [],
        "overlap_files": [],
        **origin_state(repo, main, main_tip),
        "published_refs": [],
    }

    ev["checkout_clean"] = not ev["checkout_dirty_paths"]

    def report(verdict: str, reason: str, detail: str = "") -> Report:
        return Report("merge", verdict, reason, detail, evidence=ev)

    def unpublished_stop(reason: str) -> Report:
        stopped = report("STOP", reason)
        if not ev["published_refs"]:
            stopped.next = NEXT_UNPUBLISHED[reason]
        return stopped

    if reviewed is None:
        ev["reviewed_state"] = "missing"
        return report("STOP", "NO_REVIEWED_SHA")
    if not REVIEWED_SHA.fullmatch(reviewed):
        ev["reviewed_state"] = "invalid"
        return report("STOP", "SHA_INVALID")
    reviewed_full = rev(repo, reviewed)
    # A ref whose name looks like hex takes precedence over an abbreviated
    # object ID; only a commit whose ID starts with the input counts.
    if reviewed_full is None or not reviewed_full.startswith(reviewed.lower()):
        ev["reviewed_state"] = "unknown"
        return report("STOP", "SHA_NOT_FOUND")
    ev["reviewed_sha"] = reviewed_full
    if not is_ancestor(repo, reviewed_full, topic_tip):
        ev["reviewed_state"] = "rewritten"
        return report("STOP", "REVIEW_REWRITTEN")
    ev["unreviewed_commits"] = count(repo, f"{reviewed_full}..{topic_tip}")
    if reviewed_full != topic_tip:
        ev["reviewed_state"] = "ancestor"
        return report("STOP", "UNREVIEWED_COMMITS")
    ev["reviewed_state"] = "tip"
    ev["published_refs"] = published_refs(repo, topic_tip)

    if is_ancestor(repo, topic_tip, main_tip):
        return report("STOP", "ALREADY_MERGED")
    if ev["checkout_branch"] != main:
        on = ev["checkout_branch"] or "a detached HEAD"
        return report("STOP", "CHECKOUT_NOT_ON_MAIN", f"the integration checkout is on {on}, not {main}")
    if not ev["checkout_clean"]:
        return report(
            "STOP", "CHECKOUT_DIRTY",
            f"{REASONS['CHECKOUT_DIRTY']}: {', '.join(ev['checkout_dirty_paths'])}",
        )
    if behind := origin_stop(ev, main, main_tip):
        return report("STOP", *behind)
    if merge_base == main_tip:
        return report("FF", "FAST_FORWARD")

    trial = git(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", main_tip, topic_tip, check=False)
    if trial.returncode not in (0, 1):
        raise GitError(f"git merge-tree: {trial.stderr.strip() or trial.returncode}")
    ev["conflict"] = trial.returncode == 1
    if ev["conflict"]:
        ev["conflict_files"] = sorted({line for line in trial.stdout.splitlines()[1:] if line})
        return unpublished_stop("CONFLICT")
    overlap = changed_files(repo, merge_base, topic_tip) & changed_files(repo, merge_base, main_tip)
    ev["overlap_files"] = sorted(overlap)
    if overlap:
        return unpublished_stop("OVERLAP")
    if not ev["published_refs"]:
        return report(
            "STOP", "REBASE_REQUIRED",
            f"main advanced by {ev['behind_main']} commits since the topic's base {merge_base} "
            f"and no origin branch is at the reviewed SHA {topic_tip}; rebase the topic onto main {main_tip}",
        )
    return report("NO_FF", "COMPATIBLE")


def same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def list_worktrees(repo: Path) -> list[dict]:
    entries: list[dict] = []
    for block in git(repo, "worktree", "list", "--porcelain").stdout.strip().split("\n\n"):
        entry: dict = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            entry[key] = value
        if entry:
            entries.append(entry)
    return entries


def cleanup_preflight(repo: Path, worktree: Path, main: str = "main") -> Report:
    entries = list_worktrees(repo)
    ev: dict = {"repo": str(repo), "worktree": str(worktree), "main": main}

    def report(verdict: str, reason: str) -> Report:
        return Report("cleanup", verdict, reason, evidence=ev)

    match = next((e for e in entries if same_path(Path(e["worktree"]), worktree)), None)
    if match is None:
        return report("KEEP", "NOT_A_WORKTREE")
    if match is entries[0]:
        return report("KEEP", "MAIN_CHECKOUT")
    main_tip = rev(repo, main)
    if main_tip is None:
        raise GitError(f"cannot resolve {main}")
    tip = match.get("HEAD")
    ev.update(
        branch=match.get("branch", "").removeprefix("refs/heads/") or None,
        tip=tip,
        main_tip=main_tip,
        locked="locked" in match,
        lock_reason=match.get("locked") or None,
        reachable_from_main=is_ancestor(repo, tip, main_tip),
    )
    status = git(worktree, "status", "--porcelain").stdout.splitlines()
    ev["dirty_paths"] = [line[3:] for line in status]
    if not ev["reachable_from_main"]:
        return report("KEEP", "NOT_MERGED")
    if ev["dirty_paths"]:
        return report("KEEP", "WORKTREE_DIRTY")
    return report("REMOVABLE", "SAFE_TO_REMOVE")


def _ledger(repo: Path) -> list[dict]:
    """Every JSON object line of `<git common dir>/atc/integrations.jsonl`, in order."""
    common = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
    try:
        lines = common.joinpath(*INTEGRATIONS).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def read_integrations(repo: Path) -> list[dict]:
    """The integration lines of `<git common dir>/atc/integrations.jsonl`; supplement lines carry no
    `candidate_sha` and are left out."""
    return [record for record in _ledger(repo) if isinstance(record.get("candidate_sha"), str)]


def _sha_list(value: object) -> list[str] | None:
    if isinstance(value, list) and all(isinstance(sha, str) and FULL_SHA.fullmatch(sha) for sha in value):
        return value
    return None


def recorded_range(repo: Path, candidate: str, base: object) -> list[str] | None:
    """Every commit of ``base..candidate``, oldest first; ``None`` when ``base`` is not a commit ID or either
    commit is missing, since a range without its lower bound would be the candidate's whole history."""
    if not isinstance(base, str) or rev(repo, base) != base or rev(repo, candidate) != candidate:
        return None
    return git(repo, "rev-list", "--reverse", f"{base}..{candidate}").stdout.split()


def _supplements(ledger: list[dict]) -> dict[tuple[str, str], list[str]]:
    """The commits of each supplement line, by the (candidate, main_before) of the line it completes."""
    found: dict[tuple[str, str], list[str]] = {}
    for record in ledger:
        commits = _sha_list(record.get("commits"))
        if (record.get("kind") == SUPPLEMENT and "candidate_sha" not in record and commits is not None
                and isinstance(record.get("of"), str) and isinstance(record.get("main_before"), str)):
            found.setdefault((record["of"], record["main_before"]), commits)
    return found


def ledger_backfill(repo: Path, ledger: list[dict], at: str) -> tuple[list[dict], int]:
    """Supplement lines for the integration lines that record no `commits`, one per (candidate, main_before)
    not yet supplemented, and how many of those lines no longer have both commits."""
    done = set(_supplements(ledger))
    lines, unresolvable = [], 0
    for record in ledger:
        candidate, base = record.get("candidate_sha"), record.get("main_before")
        if not isinstance(candidate, str) or not isinstance(base, str) or "commits" in record:
            continue
        if (candidate, base) in done:
            continue
        done.add((candidate, base))
        try:
            commits = recorded_range(repo, candidate, base)
        except GitError:
            commits = None  # an older line's broken range never blocks the run's own line
        if commits is None:
            unresolvable += 1
            continue
        lines.append({"kind": SUPPLEMENT, "of": candidate, "main_before": base, "commits": commits,
                      "recorded_at": at})
    return lines, unresolvable


def integration_view(record: dict) -> tuple[str | None, dict]:
    """The task and authority of an integration line; a line written before both existed is read as
    its authority reference without the ` @ <sha>` ending, authority unclassified, or a sync."""
    if isinstance(record.get("authority"), dict):
        return record.get("task"), record["authority"]
    if record.get("kind") == "sync":
        return record.get("source_revision"), {"kind": "sync"}
    reference = record.get("authority_reference")
    task = AUTHORITY_ENDING.sub("", reference).strip() if isinstance(reference, str) else None
    return task, {"kind": "unclassified"}


def short(sha: str | None) -> str:
    return sha[:SHORT_SHA] if sha else "-"


def push_listing(repo: Path, main: str = "main", own: set[str] | str | None = None) -> dict:
    """Every commit in origin/main..main, oldest first, with the integration that brought it in.

    A line owns the commits it records, whether or not its candidate is still on main: its ``commits``,
    else its supplement line's, else ``main_before..candidate`` while both commits exist. A line without
    ``main_before`` owns, only while its candidate is in the range, those its candidate reaches that
    origin/main and every earlier such candidate do not. Lines whose candidate is in the range go first, in
    main's order, then the rest in ledger order; a commit stays with the first. ``own`` is the commits that
    carry this run's push approval, or the candidate SHA of the integration that owns them; every other
    commit is flagged.
    """
    main_tip = rev(repo, main)
    if main_tip is None:
        raise GitError(f"cannot resolve {main}")
    remote = origin_tip(repo, main)
    commits = []
    if remote:
        out = git(repo, "log", "--reverse", "--format=%H %s", f"{remote}..{main_tip}").stdout
        commits = [tuple(line.split(" ", 1)) if " " in line else (line, "") for line in out.splitlines() if line]
    position = {sha: index for index, (sha, _) in enumerate(commits)}
    ledger = _ledger(repo)
    supplements = _supplements(ledger)
    records: dict[str, dict] = {}
    tasks: dict[str, list[str | None]] = {}
    for record in ledger:
        if not isinstance(record.get("candidate_sha"), str):
            continue
        records.setdefault(record["candidate_sha"], record)
        # A records-only binding of several tasks writes one line per task with one candidate.
        task = integration_view(record)[0]
        named = tasks.setdefault(record["candidate_sha"], [])
        if task is not None and task not in named:
            named.append(task)
    owner: dict[str, dict] = {}
    source: dict[str, str] = {}

    def claim(record: dict, shas: list[str], how: str) -> None:
        for sha in shas:
            if sha in position and sha not in owner:
                owner[sha], source[sha] = record, how

    def recorded(record: dict) -> tuple[list[str] | None, str]:
        listed = _sha_list(record.get("commits"))
        if listed is not None:
            return listed, "line"
        key = (record["candidate_sha"], record.get("main_before"))
        if key in supplements:
            return supplements[key], "backfill"
        return None, "graph"

    excluded = [remote] if remote else []
    for candidate in sorted((c for c in records if c in position), key=position.__getitem__):
        listed, how = recorded(records[candidate])
        if listed is None:
            base = records[candidate].get("main_before")
            bounds = [base] if isinstance(base, str) and rev(repo, base) == base else []
            listed = git(repo, "rev-list", candidate, "--not", *excluded, *bounds).stdout.split()
        claim(records[candidate], listed, how)
        excluded.append(candidate)
    rest = [c for c in records if c not in position]
    reachable: set[str] | None = None
    for candidate in rest:
        if len(owner) == len(position):
            break
        record = records[candidate]
        listed, how = recorded(record)
        if listed is not None:
            claim(record, listed, how)
            continue
        if not isinstance(record.get("main_before"), str):
            continue
        if reachable is None:
            # One walk from every candidate left to compute; one outside it reaches no listed commit.
            pending = [c for c in rest if FULL_SHA.fullmatch(c) and recorded(records[c])[0] is None
                       and isinstance(records[c].get("main_before"), str)]
            stdin = "".join(f"{c}\n" for c in pending) + (f"^{remote}\n" if remote else "")
            reachable = set(git(repo, "rev-list", "--ignore-missing", "--stdin", input=stdin).stdout.split())
        if candidate in reachable:
            claim(record, recorded_range(repo, candidate, record["main_before"]) or [], "graph")
    if isinstance(own, str):
        own = {sha for sha, record in owner.items() if record["candidate_sha"] == own}
    entries = []
    for sha, subject in commits:
        record = owner.get(sha, {})
        authority = integration_view(record)[1] if record else None
        named = tasks.get(record.get("candidate_sha"), [])
        entries.append({
            "commit": sha,
            "subject": subject,
            "candidate_sha": record.get("candidate_sha"),
            "reviewed_sha": record.get("reviewed"),
            "kind": record.get("kind"),
            "source_revision": record.get("source_revision"),
            "authority_reference": record.get("authority_reference"),
            "task_id": named[0] if len(named) == 1 else None,
            "task_ids": named,
            "authority": authority,
            "candidate_on_main": record["candidate_sha"] in position if record else None,
            "recorded_by": source.get(sha),
            "push_approval": None if own is None else sha in own,
        })
    return {"main": main, "main_tip": main_tip, "origin_main_tip": remote, "commits": entries}


def render_push(listing: dict) -> list[str]:
    """The listing as text: each integration's task and authority once, then one line per commit it brought in,
    flagged when it lacks this run's push approval. Full values stay in `--json`.

    A repository without origin/main has nothing to push to and lists nothing.
    """
    entries = listing["commits"]
    remote = listing["origin_main_tip"]
    if remote is None:
        return []
    lines = [f"push: {len(entries)} commits origin/{listing['main']} {short(remote)} -> {listing['main']} "
             f"{short(listing['main_tip'])}"]
    group = object()
    for entry in entries:
        key = (entry["candidate_sha"], entry["push_approval"])
        if key != group:
            group = key
            if entry["candidate_sha"]:
                authority = entry.get("authority") or {}
                named = ",".join(entry.get("task_ids") or [])
                task = json.dumps(named, ensure_ascii=False) if named else "-"
                source = (f"integration {short(entry['candidate_sha'])} task={task} "
                          f"authority={authority.get('kind', '-')}")
                if entry.get("candidate_on_main") is False:
                    source += " candidate off main"
            else:
                source = "no integration record"
            if entry["push_approval"] is True:
                source += " [this integration]"
            elif entry["push_approval"] is False:
                source += " [NO PUSH APPROVAL]"
            lines.append(f"  {source}")
        lines.append(f"    {short(entry['commit'])} {entry['subject']}")
    return [FULL_SHA_WORD.sub(r"\1", line) for line in lines]


def fetch_report(error: str) -> Report:
    """The stop for a failed `git fetch origin`, with git's message."""
    return Report("push", "STOP", "FETCH_FAILED", f"{REASONS['FETCH_FAILED']}: {error}")


def push_state(repo: Path, main: str = "main", own: set[str] | str | None = None) -> tuple[Report, dict | None]:
    """List what a push of main would carry, against origin/main as last fetched; stop when main lacks origin
    commits. The caller fetches first (`fetch_origin`)."""
    main_tip = rev(repo, main)
    if main_tip is None:
        raise GitError(f"cannot resolve {main}")
    state = origin_state(repo, main, main_tip)
    if behind := origin_stop(state, main, main_tip):
        return Report("push", "STOP", *behind, evidence={"main_tip": main_tip, **state}), None
    listing = push_listing(repo, main, own)
    count_ = len(listing["commits"])
    unapproved = sum(entry["push_approval"] is False for entry in listing["commits"])
    detail = f"{count_} commits in origin/{main}..{main}"
    if unapproved:
        detail += f"; {unapproved} lack this integration's push approval"
    return Report("push", "PUSH", "PUSH_LISTED", detail, evidence={"main_tip": main_tip, **state}), listing


def render(report: Report) -> str:
    lines = [f"{report.verdict} {report.reason}: {report.detail}"]
    if report.next:
        lines.append(f"hint: {report.next}")
    for key, value in report.evidence.items():
        if isinstance(value, list):
            value = ", ".join(value) if value else "-"
        lines.append(f"  {key}: {value}")
    return "\n".join(lines)
