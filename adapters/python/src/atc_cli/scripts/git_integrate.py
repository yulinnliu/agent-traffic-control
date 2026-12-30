#!/usr/bin/env python3
"""Candidate-first integration of a reviewed topic into the local main checkout.

Rules: governance `GIT_WORKFLOW.md` § Integrate, § Integration verifier source
and § Command results; options: `--help`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from atc_testkit import host, locations
import git_preflight as gp
import cli_conventions
import managed_worktree as hw
import standing
import task_records
import verification_start
from git_preflight import GitError, git, git_ok, is_ancestor, merge_preflight, rev
from integration_candidate import Built, RECORDS_ONLY, VERIFIER_FAILURES, build_and_verify, record_candidate
from integration_evidence import (
    EVIDENCE_SCHEMA, FAIL, PASS, candidate_tree, host_platform, reuse_check, reuse_note, write_evidence,
)
from integration_slot import IntegrationSlot
from integration_stop import Refused, STOP_AFTER_CANDIDATE, STOP_BEFORE_CANDIDATE, stop
from integration_target import (
    Binding, SHA_FORM, Target, branch_tip, render_binding, resolve, resolve_repo, target_args,
)

INTEGRATIONS = ("atc", "integrations.jsonl")
CANDIDATE_REFS = "refs/atc/integration-candidates"
FULL_SHA_WORD = re.compile(r"\b([0-9a-f]{12})[0-9a-f]{28}\b")


def _common_dir(repo: Path) -> Path:
    return Path(git_ok(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def _record_integration(repo: Path, records: list[dict]) -> tuple[Path, dict | None]:
    """Append one integration, a line per task, to `<git common dir>/atc/integrations.jsonl`, after the
    supplement lines that record the commits of earlier lines written without them; a line the log already
    holds is not repeated, and the backfill count is `None` when no line was missing."""
    path = _common_dir(repo).joinpath(*INTEGRATIONS)
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger = gp._ledger(repo)
    held = {(line.get("candidate_sha"), line.get("task")) for line in ledger}
    missing = [record for record in records if (record["candidate_sha"], record["task"]) not in held]
    # An append that failed part way left no newline; nothing may follow on its line.
    text = "\n" if path.exists() and not path.read_bytes().endswith(b"\n") else ""
    backfill = None
    if missing:
        supplements, unresolvable = gp.ledger_backfill(repo, ledger, records[0]["integrated_at"])
        text += "".join(json.dumps(record, sort_keys=True) + "\n" for record in [*supplements, *missing])
        backfill = {"added": len(supplements), "unresolvable": unresolvable}
    if text:
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    return path, backfill


def _ledger_lines(t: Target, candidate_sha: str, main_before: str, reuse: dict | None) -> list[dict]:
    """The ledger lines of the integration, one per task, made before `main` moves; `commits` is every commit of
    `main_before..candidate` on each, and `verifier` the source the candidate was verified with (`None` for a
    range of task records only)."""
    commits = gp.recorded_range(t.repo, candidate_sha, main_before)
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return [{
        "candidate_sha": candidate_sha,
        "reviewed": t.reviewed,
        "main_before": main_before,
        "commits": commits,
        **({"carried_over_from": t.carried_from} if t.carried_from else {}),
        "task": task,
        "authority": t.binding.authority,
        "records_only": t.binding.records_only,
        "verifier": t.verifier,
        "verification_evidence": reuse_note(reuse),
        "integrated_at": at,
    } for task in t.binding.tasks]


def _write_lines(repo: Path, candidate_sha: str, lines: list[dict], result: dict) -> None:
    """Append ``lines`` to the ledger, or the stop that leaves them with the recovery ref."""
    try:
        path, backfill = _record_integration(repo, lines)
    except (OSError, GitError) as exc:
        raise stop(
            "LEDGER_WRITE_FAILED",
            f"main holds {candidate_sha}, but its line is not in {'/'.join(INTEGRATIONS)} of the Git common "
            f"directory: {exc}; retained {CANDIDATE_REFS}/{candidate_sha}",
            after_candidate=True,
        ) from None
    result["integration_record"] = str(path)
    if backfill is not None:
        result["ledger_backfill"] = backfill


def _lines_file(repo: Path, candidate_sha: str) -> Path:
    return _common_dir(repo) / "atc" / "integration-candidates" / f"{candidate_sha}.json"


def _retain(repo: Path, candidate_sha: str, main_before: str, lines: list[dict]) -> str:
    """The recovery ref of the candidate, made after the file that holds its ledger lines, so that whoever finds
    the ref on `main` can write them. A lines file whose candidate `main` does not hold is of a run that never
    moved it, and goes first: this run may bring that candidate onto `main` with its own."""
    failed = "could not retain candidate recovery ref"
    path = _lines_file(repo, candidate_sha)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        for other in path.parent.glob("*.json"):
            if not is_ancestor(repo, other.stem, main_before):
                other.unlink()
        path.write_text(json.dumps(lines), encoding="utf-8")
    except OSError as exc:
        raise Refused("CANDIDATE_REF_FAILED", f"{failed}: {exc}") from None
    ref = f"{CANDIDATE_REFS}/{candidate_sha}"
    created = git(repo, "update-ref", ref, candidate_sha, check=False)
    if created.returncode:
        raise Refused("CANDIDATE_REF_FAILED", f"{failed}: {(created.stderr or created.stdout).strip()}")
    return ref


def _release(repo: Path, candidate_sha: str) -> bool:
    """Delete the recovery ref, then its lines file; called only once the ledger holds the lines."""
    if git(repo, "update-ref", "-d", f"{CANDIDATE_REFS}/{candidate_sha}", candidate_sha, check=False).returncode:
        return False
    with suppress(OSError):
        _lines_file(repo, candidate_sha).unlink()
    return True


def _retained(repo: Path) -> list[tuple[str, str, list[dict] | None]]:
    """Each recovery ref: its name, its candidate and the candidate's ledger lines, `None` without a
    readable lines file."""
    found = []
    for line in git(repo, "for-each-ref", "--format=%(refname) %(objectname)", CANDIDATE_REFS).stdout.splitlines():
        ref, _, sha = line.partition(" ")
        try:
            lines = [line for line in json.loads(_lines_file(repo, sha).read_text(encoding="utf-8"))
                     if line["candidate_sha"] == sha]
        except (OSError, ValueError, TypeError, KeyError):
            lines = None
        found.append((ref, sha, lines))
    return found


@dataclass
class Settled:
    """What `settle` found: the request's own interrupted integration, if any, and the keys every result carries."""

    own: tuple[int, dict, Binding] | None = None
    notes: dict = field(default_factory=dict)


def settle(repo: Path, main: str, task: str, reviewed: str, *, check: bool = False) -> Settled:
    """Finish the integrations an earlier run moved `main` to and did not finish, whoever asked for them: write
    the ledger lines that are missing, then drop the recovery ref unless the checkout needs manual reconciliation.
    The one ``task`` and ``reviewed`` name is the request's own and ends it as `RECOVERED`.

    With ``check`` it writes nothing and takes no slot.
    """
    settled = Settled()
    if not _retained(repo):
        return settled
    with nullcontext() if check else IntegrationSlot(repo):
        gp.memo_invalidate()  # the run reads the refs as of the slot
        main_tip, head = rev(repo, main), rev(repo, "HEAD")
        status = git(repo, "status", "--porcelain", "--untracked-files=no").stdout.strip()
        consistent = head == main_tip and not status
        for ref, sha, lines in _retained(repo):
            if not lines or main_tip is None or not is_ancestor(repo, sha, main_tip):
                settled.notes.setdefault("stale_candidate_refs", []).append({"candidate_ref": ref, "candidate_sha": sha})
                continue
            binding = Binding([line["task"] for line in lines], lines[0]["authority"], lines[0]["records_only"])
            written: dict = {}
            if not check:
                _write_lines(repo, sha, lines, written)
            released = consistent and not check and _release(repo, sha)
            if task in binding.tasks and reviewed in (lines[0]["reviewed"], lines[0].get("carried_over_from")):
                settled.own = _recovered(binding, main_tip, sha, None if released else ref, consistent,
                                         f"HEAD={head} and status={status!r}", written)
                continue
            settled.notes.setdefault("recovered_candidates", []).append({
                "candidate_sha": sha,
                "candidate_ref": ref,
                "task_ids": binding.tasks,
                "ledger_backfill": written.get("ledger_backfill"),
                "disposition": (
                    "main_retains_commit_ref_retained_checkout_inconsistent" if not consistent
                    else "main_retains_commit_ref_removed_request_not_matched" if released
                    else "main_retains_commit_ref_removal_failed_request_not_matched"
                ),
            })
    return settled


def _recovered(binding: Binding, main_tip: str, candidate_sha: str, ref: str | None, consistent: bool,
               checkout: str, written: dict) -> tuple[int, dict, Binding]:
    """The exit code, result and tasks of the request's own interrupted integration."""
    result = {
        "command": "integrate",
        **binding.keys(),
        "verdict": "RECOVERED",
        "reason": "CANDIDATE_ALREADY_ON_MAIN",
        "main_before": main_tip,
        "main_after": main_tip,
        "reviewed_sha": None,
        "topic_tip": None,
        "candidate_sha": candidate_sha,
        "first_parent": None,
        "second_parent": None,
        "message": None,
        "verification": "PASS",
        "verification_seconds": None,
        "evidence_record": None,
        "evidence_reason": "RECOVERED",
        "candidate_ref": ref,
        "recovery_status": "CONSISTENT",
        **written,
    }
    if consistent:
        return 0, result, binding
    result.update(
        recovery_status="REQUIRES_MANUAL_RECONCILIATION",
        recovery_required=True,
        refusal=stop(
            "RECOVERY_REQUIRED",
            f"candidate {candidate_sha} is on main={main_tip}, but {checkout}; retained {ref}",
            after_candidate=True,
        ),
    )
    return STOP_AFTER_CANDIDATE, result, binding


def _patch_ids(repo: Path, commits: list[str], without: tuple[str, ...] = ()) -> list[str]:
    """`git patch-id --stable` of each commit, in order, with the paths ``without`` left out; an empty change has
    the empty ID."""
    if not commits:
        return []
    patches = git(repo, "diff-tree", "--stdin", "-p", "--no-color", "--", *(f":(exclude){path}" for path in without),
                  input="\n".join(commits) + "\n").stdout
    ids = {}
    for line in git(repo, "patch-id", "--stable", input=patches).stdout.splitlines():
        patch_id, _, sha = line.partition(" ")
        ids[sha] = patch_id
    return [ids.get(sha, "") for sha in commits]


def _removals_main_made(repo: Path, sha: str, main_tip: str) -> tuple[str, ...]:
    """The task records and designs that commit ``sha`` removes and ``main_tip`` does not hold."""
    removed = git(repo, "diff", "--name-only", "--diff-filter=D", "--no-renames", f"{sha}^", sha).stdout
    paths = [path for path in removed.splitlines() if task_records.task_of_file(path)]
    held = git(repo, "ls-tree", "--name-only", main_tip, "--", *paths).stdout.splitlines()
    return tuple(path for path in paths if path not in held)


def _same_change(repo: Path, old: str, new: str, id_old: str, id_new: str, main_tip: str) -> bool:
    """Whether the rebased commit ``new`` makes the change of ``old``: their patch-ids are equal, or are once the
    removals of task records and designs that ``main_tip`` already made are left out of ``old``. A ``new`` that
    changes nothing never does."""
    if not id_new:
        return False
    return id_old == id_new or _patch_ids(repo, [old], _removals_main_made(repo, old, main_tip)) == [id_new]


def _commits(repo: Path, range_spec: str) -> tuple[list[str], int]:
    """The commits of the range oldest first, and how many of them are merges."""
    listed = git(repo, "rev-list", "--reverse", range_spec).stdout.split()
    merges = len(git(repo, "rev-list", "--merges", range_spec).stdout.split())
    return listed, merges


def carry_over(repo: Path, main: str, approved: str, rebased: str, main_tip: str) -> dict:
    """Prove ``rebased`` is a clean rebase of the unpublished ``approved`` onto ``main_tip``.

    Same commit count and order, every commit the same change (`_same_change`),
    and a conflict-free replay of the approved commits onto ``main_tip`` that
    yields the rebased tree. Writes only unreferenced objects; any failure is
    `CARRY_OVER_REFUSED`.
    """
    def refuse(detail: str) -> Refused:
        return stop("CARRY_OVER_REFUSED", f"{detail}; the approval for {approved} does not carry over to {rebased}")

    published = gp.published_refs(repo, approved)
    if published:
        raise refuse(f"the reviewed SHA is published at {', '.join(published)}; a published topic integrates as NO_FF")
    if not is_ancestor(repo, main_tip, rebased):
        raise refuse(f"the rebased tip is not based on {main} {main_tip}; rebase onto the current {main}")
    old_base = git_ok(repo, "merge-base", approved, main_tip)
    old, old_merges = _commits(repo, f"{old_base}..{approved}")
    new, new_merges = _commits(repo, f"{main_tip}..{rebased}")
    if old_merges or new_merges:
        raise refuse(f"the reviewed range holds {old_merges} and the rebased range {new_merges} merge commits")
    if len(old) != len(new):
        raise refuse(f"the reviewed range {old_base}..{approved} has {len(old)} commits, the rebased range {main_tip}..{rebased} {len(new)}")
    for index, (a, b, id_a, id_b) in enumerate(zip(old, new, _patch_ids(repo, old), _patch_ids(repo, new)), 1):
        if not _same_change(repo, a, b, id_a, id_b, main_tip):
            raise refuse(f"commit {index}: patch-id of {b} ({id_b or 'empty'}) differs from {a} ({id_a or 'empty'})")
    replay = main_tip
    for sha in old:
        merged = git(
            repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", f"--merge-base={sha}^", replay, sha,
            check=False,
        )
        if merged.returncode == 1:
            files = ", ".join(line for line in merged.stdout.splitlines()[1:] if line) or "-"
            raise refuse(f"replaying {sha} onto {main} conflicts in {files}")
        if merged.returncode:
            raise GitError(f"git merge-tree: {merged.stderr.strip() or merged.returncode}")
        replay = git_ok(repo, "commit-tree", merged.stdout.splitlines()[0], "-p", replay, "-m", f"replay {sha}")
    if git_ok(repo, "rev-parse", f"{replay}^{{tree}}") != git_ok(repo, "rev-parse", f"{rebased}^{{tree}}"):
        raise refuse(f"the clean replay of {old_base}..{approved} onto {main_tip} differs from the rebased tree")
    between = git(repo, "log", "--reverse", "--format=%H %s", f"{old_base}..{main_tip}").stdout.splitlines()
    return {"carried_over_from": approved, "commit_count": len(old), "main_between": between}


@dataclass
class Moved:
    """How far the update of `main` went; filled as it goes, so a stop still reports it."""

    updated: bool = False


def _new_result(t: Target, report: gp.Report) -> dict:
    """The result of a run whose preflight gave ``report``, before anything is built."""
    return {
        "command": "integrate",
        **t.binding.keys(),
        "verdict": report.verdict,
        "reason": report.reason,
        "main_before": report.evidence["main_tip"],
        "main_after": report.evidence["main_tip"],
        "reviewed_sha": t.reviewed,
        "topic_tip": report.evidence["topic_tip"],
        "candidate_sha": None,
        "first_parent": None,
        "second_parent": None,
        "message": None,
        "verification": "NOT_RUN",
        "verification_seconds": None,
        "evidence_record": None,
        "evidence_reason": None,
        "candidate_ref": None,
    }


def _fast_forward(t: Target, candidate_sha: str, source_before: str, main_before: str, reuse: dict | None,
                  result: dict, moved: Moved) -> str:
    """The last drift checks, the recovery ref with the ledger lines, the update of `main` and the append of those
    lines, in this order; the step's result."""
    repo, main, branch, reviewed = t.repo, t.main, t.branch, t.reviewed
    # Final source and target checks are inside the cooperative slot.
    if rev(repo, branch, fresh=True) != source_before or source_before != reviewed:
        raise stop("REF_DRIFT", "source tip changed after candidate verification; main unchanged", after_candidate=True)
    if rev(repo, main, fresh=True) != main_before or rev(repo, "HEAD", fresh=True) != main_before:
        raise stop("REF_DRIFT", f"{main} drifted after candidate verification; main unchanged", after_candidate=True)
    if git(repo, "status", "--porcelain", "--untracked-files=no", fresh=True).stdout.strip():
        raise stop("REF_DRIFT", "integration checkout became dirty; main unchanged", after_candidate=True)

    if t.standing:
        standing.check_stop(t.root, dict(os.environ), t.binding.tasks[0], t.carried_from or reviewed,
                            after_candidate=True)
    lines = _ledger_lines(t, candidate_sha, main_before, reuse)
    candidate_ref = result["candidate_ref"] = _retain(repo, candidate_sha, main_before, lines)

    update = git(repo, "merge", "--ff-only", candidate_sha, check=False)
    if update.returncode:
        raise stop(
            "REF_DRIFT",
            f"checkout-aware fast-forward rejected candidate; main was not reset: {(update.stderr or update.stdout).strip()}",
            after_candidate=True,
        )
    moved.updated = True
    main_after = rev(repo, main)
    result["main_after"] = main_after
    if main_after == candidate_sha:
        # main holds the candidate, so the integration happened even
        # when its checkout needs recovery below.
        _write_lines(repo, candidate_sha, lines, result)
    if main_after != candidate_sha or rev(repo, "HEAD") != candidate_sha:
        raise stop(
            "RECOVERY_REQUIRED",
            f"main={main_after}, HEAD={rev(repo, 'HEAD')}, candidate={candidate_sha}; retained {candidate_ref}",
            after_candidate=True,
        )
    status = git(repo, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    if status:
        raise stop(
            "RECOVERY_REQUIRED",
            f"main advanced to {candidate_sha} but checkout is dirty ({status}); retained {candidate_ref}",
            after_candidate=True,
        )
    return f"OK {main_before}..{main_after}"


def _record_run(t: Target, built: Built, main_before: str, reuse: dict | None, result: dict) -> str:
    """The evidence record and the push listing of an integration already on `main`; the step's result."""
    repo, main, reviewed = t.repo, t.main, t.reviewed
    if built.report is not None:
        try:
            result["evidence_record"] = str(write_evidence(repo, {
                "schema": EVIDENCE_SCHEMA,
                "candidate_sha": built.candidate_sha,
                "tree": git_ok(repo, "rev-parse", f"{built.candidate_sha}^{{tree}}"),
                "clean": True,
                "expected_main": main_before,
                "reviewed": reviewed,
                "verdict": result["verdict"],
                **({"carried_over_from": t.carried_from} if t.carried_from else {}),
                "task": t.binding.tasks[0] if len(t.binding.tasks) == 1 else None,
                "tasks": t.binding.tasks,
                "authority": t.binding.authority,
                "verify_argv": t.verify_argv,
                "platform": host_platform(),
                "verified_at": reuse["verified_at"] if reuse else
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "duration_seconds": reuse["duration_seconds"] if reuse else
                result["verification_seconds"],
                "report": built.report,
                **({"reused": reuse_note(reuse)} if reuse else {}),
            }))
        except (OSError, GitError):
            result["evidence_reason"] = "WRITE_FAILED"
    try:
        own = set(git(repo, "rev-list", f"{main_before}..{built.candidate_sha}").stdout.split())
        result["push"] = gp.push_listing(repo, main, own)
    except GitError as exc:
        result["push_warning"] = f"could not list origin/{main}..{main}: {exc}"
    return "WRITE_FAILED evidence" if result.get("evidence_reason") == "WRITE_FAILED" else "OK"


class ClaimNeeded(Exception):
    """The run needs the verifier and holds no room of the host for it: a record it counted on is gone."""


def needs_verifier(t: Target, *, reuse: bool = True) -> bool:
    """Whether this run will start the verifier, from what `--check` reads and with no lock: not when it stops before
    a candidate, checks records only or, with ``reuse``, finds a record it reuses."""
    if t.binding.records_only:
        return False
    report = merge_preflight(t.repo, t.branch, t.reviewed, t.main)
    if report.verdict == "STOP":
        return False
    main_tip = report.evidence["main_tip"]
    if t.carried_from:
        try:
            carry_over(t.repo, t.main, t.carried_from, t.reviewed, main_tip)
        except Refused:
            return False
    return not reuse or reuse_check(t, report.verdict, main_tip)[0] is None


def _claim(held: ExitStack, t: Target, label: str, request: argparse.Namespace, root: Path,
           steps: cli_conventions.Steps | None, payload: dict, *, anew: bool = False) -> tuple[host.Claim, Target]:
    """The host's room for the verification of ``t``, held until ``held`` ends, and the target to go on with: after a
    wait, or with ``anew``, the one ``request`` resolves to now, since `main` may have moved. The caller holds no
    slot, so `atc sync` works during the wait. A refusal's result says in ``payload`` that nothing was verified."""
    try:
        claim = held.enter_context(verification_start.claimed(t, request.task, label, os.environ))
    except (locations.Refusal, Refused):
        payload.update(t.request(), verification="NOT_RUN")
        raise
    if not (claim.queued or anew):
        return claim, t
    gp.memo_invalidate()
    return claim, resolve(request, root, steps)


def integrate(t: Target, steps: cli_conventions.Steps | None = None,
              claim: host.Claim | None = None) -> tuple[int, dict]:
    """Integrate ``t``; ``steps`` prints a line as each step ends, on stderr (docs/WORKFLOW.md § 5. The Owner
    integrates). ``claim`` is the host's room held for the verifier; when it turns out to be needed without one, the
    run leaves the slot, with nothing changed, by ``ClaimNeeded``."""
    repo, main, branch, reviewed = t.repo, t.main, t.branch, t.reviewed
    with IntegrationSlot(repo):
        gp.memo_invalidate()  # the run reads the refs as of the slot, not as `resolve` read them
        if steps is not None:
            steps.begin()
        report = merge_preflight(repo, branch, reviewed, main)
        main_before = report.evidence["main_tip"]
        source_before = report.evidence["topic_tip"]
        result = _new_result(t, report)
        if report.verdict == "STOP":
            cli_conventions.step_done(steps, "preflight", f"STOP {report.reason}")
            return STOP_BEFORE_CANDIDATE, {**result, "report": report}
        if t.carried_from:
            try:
                result["carried_over"] = carry_over(repo, main, t.carried_from, reviewed, main_before)
            except Refused as exc:
                cli_conventions.step_done(steps, "preflight", exc.token)
                return exc.code, {**result, "refusal": exc}

        if main_before != t.main_tip:
            cli_conventions.step_done(steps, "preflight", "REF_DRIFT")
            return STOP_BEFORE_CANDIDATE, {**result, "refusal": stop(
                "REF_DRIFT", f"{main} moved from {t.main_tip}, whose verification section was read, to {main_before}; main unchanged",
            )}
        if rev(repo, main, fresh=True) != main_before or rev(repo, "HEAD", fresh=True) != main_before:
            cli_conventions.step_done(steps, "preflight", "REF_DRIFT")
            return STOP_BEFORE_CANDIDATE, {**result, "refusal": stop("REF_DRIFT", f"{main} moved after preflight; main unchanged")}

        reuse, reuse_reason = None, None
        if not t.binding.records_only:
            reuse, reuse_reason, _path = reuse_check(t, report.verdict, main_before)
            result["verification_reuse"] = reuse_reason
        if t.standing:
            try:
                t.binding.authority = result["authority"] = standing.authority(t, reuse_reason)
            except Refused as exc:
                cli_conventions.step_done(steps, "preflight", exc.token)
                return exc.code, {**result, "refusal": exc}
        cli_conventions.step_done(steps, "preflight", report.verdict + (f" reuse {reuse_reason}" if reuse_reason else ""))
        if claim is None and reuse is None and not t.binding.records_only:
            raise ClaimNeeded
        built = Built()
        moved = Moved()
        try:
            with build_and_verify(
                repo, main_before, reviewed, report.verdict, t.verify_argv, t.timeout, built,
                branch=branch, records_only=t.binding.records_only, timeout_source=t.timeout_source,
                steps=steps, reuse=reuse, reuse_reason=None if reuse else reuse_reason,
                tasks=t.binding.tasks, project=t.project, program=t.program, claim=claim,
            ):
                built.fill(result)
                with cli_conventions.timed_step(steps, "fast-forward") as outcome:
                    outcome.value = _fast_forward(t, built.candidate_sha, source_before, main_before, reuse, result,
                                                  moved)
                with cli_conventions.timed_step(steps, "ledger") as outcome:
                    outcome.value = _record_run(t, built, main_before, reuse, result)
            code = 0
            # `main` retains the candidate and the ledger holds its lines.
            _release(repo, built.candidate_sha)
            result["candidate_ref"] = None
        except Refused as exc:
            built.fill(result)
            result["refusal"] = exc
            if moved.updated:
                result["recovery_required"] = True
            elif built.candidate_sha and reuse is None and exc.token in VERIFIER_FAILURES \
                    and not t.binding.records_only:
                record_candidate(t, report.verdict, main_before, built, FAIL)
            if t.standing and not moved.updated:
                result["authority"] = None  # nothing was integrated on it
            code = exc.code
        finally:
            if built.cleanup_warning:
                result["candidate_cleanup_warning"] = built.cleanup_warning
        return code, result


def render_result(result: dict, binding: Binding, project: str, log: str | None = None) -> str:
    """The success line: decision, project, `main` old -> new, task, and the verifier log; the rest is `--json`."""
    line = (
        f"{result['verdict']} {project} main {gp.short(result['main_before'])} -> {gp.short(result['main_after'])} "
        f"{render_binding(binding)}"
    )
    if result.get("carried_over"):
        line += f" carried_from={gp.short(result['carried_over']['carried_over_from'])}"
    return f"{line} log {log}" if log else line


def render_check(verdict: str, reason: str, t: Target, tip: str | None, carried: dict | None = None,
                 reuse: str | None = None) -> str:
    """The `--check` line: `CHECK <verdict> <reason>:` then project, branch, tip, binding and the verifier reuse;
    evidence is `--json`."""
    line = (
        f"CHECK {verdict} {reason}: {t.project} branch={t.branch} tip={gp.short(tip)} "
        f"{render_binding(t.binding)}"
    )
    if carried:
        line += f" carried_from={gp.short(carried['carried_over_from'])}"
    return f"{line} reuse={reuse}" if reuse else line


class _Human:
    """A text stream for human output: 12-character SHAs and project names in place of checkout paths."""

    def __init__(self, stream) -> None:
        self.stream = stream
        self.paths: dict[str, str] = {}

    def write(self, text: str) -> int:
        for path, name in sorted(self.paths.items(), key=lambda item: -len(item[0])):
            text = text.replace(path, name)
        self.stream.write(FULL_SHA_WORD.sub(r"\1", text))
        return len(text)

    def flush(self) -> None:
        self.stream.flush()

    def __getattr__(self, name: str):
        return getattr(self.stream, name)


def build_parser() -> argparse.ArgumentParser:
    parser = cli_conventions.Parser(prog="atc integrate", allow_abbrev=False, **cli_conventions.form(
        "Fast-forward main to a task's reviewed branch through a verified candidate. The Owner runs it,\n"
        "or a coordinator with --standing.",
        "The reviewed SHA is the one the newest PASS review report of the task names\n"
        "(~/.atc/reports/ID-SHA-review.md), or --sha. The branch is the one the task record names; commits after\n"
        "the reviewed SHA stop it, and a branch rebased onto main carries the approval over when every patch-id\n"
        "matches. The verifier and its timeout are the ones AGENTS.md on main declares. It starts when the host\n"
        "has room for it; WAIT, START and END lines on stderr say what it waits for and what it used.\n\n"
        "Progress goes to stderr, also under --json: 'STEP <step> <name> <seconds>s <result>' as each of fetch,\n"
        "preflight, candidate, verify, fast-forward and ledger ends, a refusal's token as the result where a step\n"
        "stops. verify also has a line as it starts naming the verifier's log, and the verifier's lines follow\n"
        "as '  verify: ' lines while it runs. --check prints no step line.",
        exit="0 integrated, or CHECK FF / CHECK NO_FF; 1 STOP before a candidate exists; 2 ERROR; 3 a wait for the "
             "verification's start past its limit, or STOP after the candidate exists, main unchanged, a required "
             "recovery, or main moved and the ledger not written",
        see="GIT_WORKFLOW.md § Integrate, § Command results"))
    parser.add_argument("task", metavar="ID", help="the task record ID; its prefix names the repository")
    parser.add_argument("--sha", metavar="SHA", help="the reviewed SHA: " + SHA_FORM + " (default: the newest PASS "
                                                     "review report's; with --check and no such report, the "
                                                     "branch's tip)")
    parser.add_argument("--check", action="store_true",
                        help="write nothing: resolve, preflight and warn without a slot or candidate; exit 0 when "
                             "the integration would proceed")
    parser.add_argument("--standing", action="store_true",
                        help="integrate on the project's standing authorization, for a coordinator (GIT_WORKFLOW.md "
                             "§ Standing authorization)")
    cli_conventions.add_json(parser)
    return parser


def _refuse_report(report: gp.Report, payload: dict, as_json: bool) -> int:
    """Refuse with the stop ``report`` of a preflight, which `--json` also gives whole under `preflight`."""
    return cli_conventions.refuse(stop(report.reason, report.detail, hint=report.next), as_json,
                                  **{**payload, "preflight": report.as_dict()})


DIFF_PROBLEM = re.compile(r"[^+\s].*:\d+: ")


def diff_check_warning(repo: Path, main: str, reviewed: str) -> str | None:
    """`git diff --check` from the merge base of ``main`` and ``reviewed`` to ``reviewed``, the range the
    verifier checks for an `FF` candidate, as one warning line; ``None`` when it finds nothing."""
    base = git(repo, "merge-base", main, reviewed, check=False).stdout.strip()
    if not base:
        return None
    run = git(repo, "diff", "--check", base, reviewed, check=False)
    problems = [line for line in run.stdout.splitlines() if DIFF_PROBLEM.match(line)]
    if not problems:
        return None
    return (f"DIFF_CHECK: {len(problems)} whitespace problems in {base[:12]}..{reviewed[:12]}; "
            f"first: {problems[0]}; a verifier that checks whitespace refuses them: LINT_FAILED where the "
            f"repository's .pre-commit-config.yaml holds a whitespace hook, else the token of the project's own "
            f"verifier")


def check(t: Target, as_json: bool) -> int:
    gp.memo_invalidate()  # the run reads the refs anew, not as `resolve` read them
    if warning := diff_check_warning(t.repo, t.main, t.reviewed):
        t.warnings.append(warning)
        print(f"WARNING {warning}", file=sys.stderr)
    payload = {"command": "integrate", "check": True, **t.request(), "resolved": t.resolved()}
    report = merge_preflight(t.repo, t.branch, t.reviewed, t.main)
    if report.verdict == "STOP":
        return _refuse_report(report, payload, as_json)
    carried = None
    if t.carried_from:
        try:
            carried = carry_over(t.repo, t.main, t.carried_from, t.reviewed, report.evidence["main_tip"])
        except Refused as refusal:
            return cli_conventions.refuse(refusal, as_json, **payload, preflight=report.as_dict())
    if t.binding.records_only and (refusal := check_records_tree(t, report.verdict, report.evidence["main_tip"])):
        return cli_conventions.refuse(refusal, as_json, **payload, preflight=report.as_dict())
    reuse = check_reuse(t, report.verdict, report.evidence["main_tip"])
    if t.standing:
        known, refused = len(t.warnings), None
        try:
            t.binding.authority = payload["authority"] = standing.authority(t, reuse, check=True)
        except Refused as refusal:
            refused = refusal
        for warning in t.warnings[known:]:
            print(f"WARNING {warning}", file=sys.stderr)
        payload["warnings"] = list(t.warnings)
        if refused is not None:
            return cli_conventions.refuse(refused, as_json, **payload, preflight=report.as_dict())
    if as_json:
        print(json.dumps({**payload, "verdict": "CHECK", "preflight": report.as_dict(), **({"carried_over": carried} if carried else {}),
                          "verification_reuse": reuse, "hint": None}, indent=2))
    else:
        print(render_check(report.verdict, report.reason, t, report.evidence["topic_tip"], carried, reuse))
    return 0


def check_records_tree(t: Target, verdict: str, main_tip: str) -> Refused | None:
    """The stop `_check_records` would raise, made on the tree the candidate will hold, which `--check` reads
    without building it."""
    tree = candidate_tree(t.repo, verdict, main_tip, t.reviewed)
    if tree is None:
        return stop("VERIFICATION_FAILED", f"the record check cannot read the candidate tree of {t.reviewed}")
    problems = task_records.tree_problems(t.repo, tree)
    if not problems:
        return None
    return stop("VERIFICATION_FAILED", f"the record check fails for the candidate of {t.reviewed}: {problems[0]}",
                extra=[f"  {problem}" for problem in problems])


def check_reuse(t: Target, verdict: str, main_tip: str) -> str:
    """What the integration would do in place of the verifier: `REUSED`, the reason it would run, or
    `RECORDS_ONLY`; read-only, and computed in this process's environment (its time slack)."""
    return RECORDS_ONLY if t.binding.records_only else reuse_check(t, verdict, main_tip)[1]


@contextmanager
def _human_streams(as_json: bool):
    """Human output: 12-character SHAs and project names in place of checkout paths."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    streams = sys.stdout, sys.stderr
    if not as_json:
        sys.stdout, sys.stderr = _Human(streams[0]), _Human(streams[1])
    try:
        yield
    finally:
        sys.stdout, sys.stderr = streams


def _name_paths(target: Target) -> None:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, _Human):
            stream.paths.update({str(path): target.project for path in (target.repo, target.repo.resolve())
                                 if path.is_absolute()})


def main(argv: list[str] | None = None, root: Path = hw.ROOT) -> int:
    args = build_parser().parse_args(argv)
    with _human_streams(args.json), gp.memo():
        return _main(args, root)


def _print_backfill(result: dict) -> None:
    if (result.get("ledger_backfill") or {}).get("added"):
        print(f"ledger: backfilled {result['ledger_backfill']['added']} lines", file=sys.stderr)


def _print_settled(notes: dict, as_json: bool) -> None:
    for entry in [] if as_json else notes.get("recovered_candidates", []):
        ledger = "PRESENT" if entry["ledger_backfill"] is None else "WRITTEN"
        print(f"NOTE recovery ref for candidate {entry['candidate_sha']}: {entry['disposition']}"
              f" ({entry['candidate_ref']}); ledger line {ledger} for {', '.join(entry['task_ids'])}",
              file=sys.stderr)
        _print_backfill(entry)


def _print_recovered(code: int, result: dict, binding: Binding, payload: dict, project: str,
                     args: argparse.Namespace) -> int:
    """The output of a request whose own interrupted integration `settle` found."""
    refusal = result.pop("refusal", None)
    result = {**payload, **result, "project": project, "warnings": []}
    if not args.json:
        _print_backfill(result)
    if refusal is not None:
        cli_conventions.refuse(refusal, args.json, **result)
    elif args.json:
        print(json.dumps({**result, **({"verdict": "CHECK", "hint": None} if args.check else
                                       {"hint": f"atc task close {args.task}"})}, indent=2))
    elif args.check:
        print(f"CHECK {result['verdict']} {result['reason']}: {project} tip={gp.short(result['candidate_sha'])} "
              f"{render_binding(binding)}")
    else:
        print(render_result(result, binding, project))
    return code


def _main(args: argparse.Namespace, root: Path) -> int:
    payload = {"command": "integrate", "check": args.check}
    try:
        locations.enter()
        steps = None if args.check else cli_conventions.Steps("")
        if args.standing:  # before `settle`, so that a stopped run writes nothing
            standing.check_stop(root, dict(os.environ), args.task, args.sha)
        request = target_args(args.task, args.sha, root, check=args.check, standing=args.standing)
        project, repo = resolve_repo(request, root)
        settled = settle(repo, "main", request.task, request.reviewed, check=args.check)
        if not args.check:
            payload.update(settled.notes)
            _print_settled(settled.notes, args.json)
        if settled.own is not None:
            return _print_recovered(*settled.own, payload, project, args)
        target = resolve(request, root, steps)
        _name_paths(target)
        for warning in target.warnings:
            print(f"WARNING {warning}", file=sys.stderr)
        if args.check:
            return check(target, args.json)
        with ExitStack() as held:
            start = partial(_claim, held, target, f"atc integrate {request.task}", request, root, steps, payload)
            claim = None
            if not args.standing and needs_verifier(target):  # a standing run starts no verifier
                claim, target = start()
            try:
                code, result = integrate(target, steps, claim)
            except ClaimNeeded:
                claim, target = start(anew=True)
                code, result = integrate(target, steps, claim)
        result = {**payload, **result}
    except locations.Refusal as refusal:
        return cli_conventions.refuse(cli_conventions.from_testkit(refusal), args.json, **payload)
    except cli_conventions.Refusal as refusal:
        return cli_conventions.refuse(refusal, args.json, **payload)
    except (GitError, RuntimeError) as exc:
        return cli_conventions.refuse(Refused("GIT_FAILED" if isinstance(exc, GitError) else "RUNTIME", str(exc)),
                                      args.json, **payload)
    result["project"] = target.project
    result["warnings"] = target.warnings
    report = result.pop("report", None)
    refusal = result.pop("refusal", None)
    if not args.json:
        for key in ("verification_warning", "candidate_cleanup_warning", "push_warning"):
            if result.get(key):
                print(f"WARNING {result[key]}", file=sys.stderr)
        _print_backfill(result)
    if report is not None:
        _refuse_report(report, result, args.json)
    elif refusal is not None:
        cli_conventions.refuse(refusal, args.json, **result)
    elif args.json:
        print(json.dumps({**result, "hint": f"atc task close {args.task}"}, indent=2))
    else:
        print(render_result(result, target.binding, target.project, result.get("log")))
    return code


def verify(t: Target, as_json: bool, steps: cli_conventions.Steps | None = None,
           claim: host.Claim | None = None) -> int:
    """`atc test ID --candidate`: preflight as `--check` does, then `build_and_verify` with no slot; ``steps`` reports
    each step on stderr. ``claim`` is the host's room held for the verifier."""
    payload = {"command": "test", **t.request(), "resolved": t.resolved()}
    gp.memo_invalidate()  # the run reads the refs anew, not as `resolve` read them
    if steps is not None:
        steps.begin()
    report = merge_preflight(t.repo, t.branch, t.reviewed, t.main)
    cli_conventions.step_done(steps, "preflight", f"STOP {report.reason}" if report.verdict == "STOP" else report.verdict)
    if report.verdict == "STOP":
        return _refuse_report(report, payload, as_json)
    payload["preflight"] = report.as_dict()
    main_before = report.evidence["main_tip"]
    if main_before != t.main_tip:
        return cli_conventions.refuse(stop(
            "REF_DRIFT", f"{t.main} moved from {t.main_tip}, whose verification section was read, to {main_before}",
        ), as_json, **payload)
    if t.carried_from:
        try:
            payload["carried_over"] = carry_over(t.repo, t.main, t.carried_from, t.reviewed, main_before)
        except Refused as refusal:
            return cli_conventions.refuse(refusal, as_json, **payload)
    result: dict = {}
    built = Built()
    try:
        with build_and_verify(
            t.repo, main_before, t.reviewed, report.verdict, t.verify_argv, t.timeout, built,
            branch=t.branch, records_only=t.binding.records_only, timeout_source=t.timeout_source, steps=steps,
            command="verify", tasks=t.binding.tasks, project=t.project, program=t.program, claim=claim,
        ):
            pass
    except Refused as refusal:
        built.fill(result)
        if built.candidate_sha and refusal.token in VERIFIER_FAILURES and not t.binding.records_only:
            result["candidate_record"] = record_candidate(t, report.verdict, main_before, built, FAIL)
        return cli_conventions.refuse(refusal, as_json, **{**payload, "log": None, **result})
    built.fill(result)
    if built.report is not None and not t.binding.records_only:
        result["candidate_record"] = record_candidate(t, report.verdict, main_before, built, PASS)
    log = result.pop("log", None)
    if built.cleanup_warning:
        print(f"WARNING {built.cleanup_warning}", file=sys.stderr)
    if as_json:
        print(json.dumps({**payload, **result, "verdict": "PASS", "exit_code": 0, "hint": None, "log": log,
                          "candidate_cleanup_warning": built.cleanup_warning}, indent=2))
        return 0
    if built.warning:
        print(f"WARNING {built.warning}", file=sys.stderr)
    print(f"PASS candidate {built.candidate_sha} {report.verdict}" + (f" log {log}" if log else ""))
    return 0


def run_candidate(task: str, sha: str | None, root: Path = hw.ROOT,
                  as_json: bool = False) -> int:
    """`atc test ID --candidate [--sha SHA]`: the candidate `atc integrate ID` would build, verified without the
    Integration Slot, a ref update or authority; the SHA defaults to the branch tip the record names."""
    payload = {"command": "test"}
    with _human_streams(as_json), gp.memo():
        try:
            locations.enter()
            steps = cli_conventions.Steps("")
            request = target_args(task, sha or branch_tip(task, root), root, check=True, verify_only=True)
            target = resolve(request, root, steps)
            _name_paths(target)
            for warning in target.warnings:
                print(f"WARNING {warning}", file=sys.stderr)
            with ExitStack() as held:
                claim = None
                if needs_verifier(target, reuse=False):
                    claim, target = _claim(held, target, f"atc test {task} --candidate", request, root, steps, payload)
                return verify(target, as_json, steps, claim)
        except locations.Refusal as refusal:
            return cli_conventions.refuse(cli_conventions.from_testkit(refusal), as_json, **payload)
        except cli_conventions.Refusal as refusal:
            return cli_conventions.refuse(refusal, as_json, **payload)
        except (GitError, RuntimeError) as exc:
            return cli_conventions.refuse(
                Refused("GIT_FAILED" if isinstance(exc, GitError) else "RUNTIME", str(exc)), as_json, **payload)


if __name__ == "__main__":
    sys.exit(main())
