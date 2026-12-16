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
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from atc_testkit import locations
import git_preflight as gp
import cli_conventions
import managed_worktree as hw
import task_records
from git_preflight import GitError, git, git_ok, is_ancestor, merge_preflight, rev
from integration_candidate import Built, LOG_KEY, RECORDS_ONLY, VERIFIER_FAILURES, build_and_verify, record_candidate
from integration_evidence import (
    FAIL, PASS, candidate_tree, evidence_schema, host_platform, reuse_check, reuse_note, write_evidence,
)
from integration_slot import IntegrationSlot
from integration_stop import ERROR, Refused, STOP_AFTER_CANDIDATE, STOP_BEFORE_CANDIDATE, stop
from integration_target import (
    Binding, CANDIDATE_REFS, SHA_FORM, Target, branch_tip, local_branches, render_binding, resolve, target_args,
)

INTEGRATIONS = ("atc", "integrations.jsonl")
FULL_SHA_WORD = re.compile(r"\b([0-9a-f]{12})[0-9a-f]{28}\b")


def _record_integration(repo: Path, records: list[dict]) -> tuple[Path, dict | None]:
    """Append one integration, a line per task, to `<git common dir>/atc/integrations.jsonl`, after the
    supplement lines that record the commits of earlier lines written without them; the backfill count is
    `None` when the integration was already recorded and nothing was appended."""
    common = Path(git_ok(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    path = common.joinpath(*INTEGRATIONS)
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger = gp._ledger(repo)
    if any(line.get("candidate_sha") == records[0]["candidate_sha"] for line in ledger):
        return path, None  # a run that stopped for recovery already recorded it
    supplements, unresolvable = gp.ledger_backfill(repo, ledger, records[0]["integrated_at"])
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("".join(json.dumps(record, sort_keys=True) + "\n" for record in [*supplements, *records]))
    return path, {"added": len(supplements), "unresolvable": unresolvable}


def _binding_keys(binding: Binding) -> dict:
    return {
        "task": binding.tasks[0] if len(binding.tasks) == 1 else None,
        "tasks": binding.tasks,
        "authority": binding.authority,
        "records_only": binding.records_only,
    }


def _note_integration(
    repo: Path, result: dict, candidate_sha: str, reviewed: str, binding: Binding,
    carried_from: str | None = None, main_before: str | None = None, verifier: dict | None = None,
    verification_evidence: dict | None = None,
) -> None:
    """One line per task; `main_before` is present on every line, `None` only after a recovery, and
    `commits` is every commit of `main_before..candidate` on every line that has a `main_before`.

    `verifier` names the source the candidate was verified with (`None` for a range of task records only).
    """
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    commits = None
    if main_before is not None:
        try:
            commits = gp.recorded_range(repo, candidate_sha, main_before)
        except GitError as exc:
            result["integration_record_warning"] = f"could not list the integration's commits: {exc}"
        else:
            if commits is None:
                result["integration_record_warning"] = (
                    f"could not list the integration's commits: {main_before}..{candidate_sha} does not resolve")
    try:
        path, backfill = _record_integration(repo, [{
            "candidate_sha": candidate_sha,
            "reviewed": reviewed,
            "main_before": main_before,
            **({"commits": commits} if commits is not None else {}),
            **({"carried_over_from": carried_from} if carried_from else {}),
            "task": task,
            "authority": binding.authority,
            "records_only": binding.records_only,
            "verifier": verifier,
            "verification_evidence": verification_evidence,
            "integrated_at": at,
        } for task in binding.tasks])
        result["integration_record"] = str(path)
        if backfill is not None:
            result["ledger_backfill"] = backfill
    except (OSError, GitError) as exc:
        result["integration_record"] = None
        result["integration_record_warning"] = f"could not append the integration record: {exc}"


def _recover_interrupted_update(
    repo: Path, main: str, branch: str | None, reviewed: str, binding: Binding,
    recovered_candidates: list[dict], *, check: bool = False,
) -> tuple[int, dict] | None:
    """Reconcile a verified candidate already installed on main after a crash.

    With ``check`` it only reports what the run would do and changes nothing.
    """
    main_tip = rev(repo, main)
    if main_tip is None:
        return None
    refs = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", CANDIDATE_REFS).stdout.splitlines()
    matching = []
    for line in refs:
        ref_name, _, sha = line.partition(" ")
        if sha == main_tip:
            matching.append(ref_name)
    if not matching:
        return None

    # A recovery ref is evidence of a retained candidate, not proof that this
    # invocation requested that candidate. Never report another request as ours.
    reviewed_tip = rev(repo, reviewed)
    branch_at_reviewed = rev(repo, branch) == reviewed if branch else bool(local_branches(repo, main, "--points-at", reviewed))
    parents = git(repo, "rev-list", "--parents", "-n", "1", main_tip).stdout.split()
    candidate_matches_request = (
        reviewed_tip == reviewed
        and branch_at_reviewed
        and (main_tip == reviewed or (len(parents) == 3 and parents[2] == reviewed))
    )
    head = rev(repo, "HEAD")
    status = git(repo, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    if not candidate_matches_request:
        # A ref retained because the checkout needs manual reconciliation is
        # evidence for that reconciliation; only a consistent checkout lets
        # another request release it.
        if head != main_tip or status:
            disposition = "main_retains_commit_ref_retained_checkout_inconsistent"
        elif check:
            disposition = "main_retains_commit_ref_would_be_removed_request_not_matched"
        else:
            removed = [
                git(repo, "update-ref", "-d", ref_name, main_tip, check=False).returncode == 0
                for ref_name in matching
            ]
            disposition = (
                "main_retains_commit_ref_removed_request_not_matched" if all(removed)
                else "main_retains_commit_ref_removal_failed_request_not_matched"
            )
        recovered_candidates.append({
            "candidate_sha": main_tip,
            "candidate_refs": matching,
            "disposition": disposition,
        })
        return None

    result = {
        "command": "integrate",
        **_binding_keys(binding),
        "verdict": "RECOVERED",
        "reason": "CANDIDATE_ALREADY_ON_MAIN",
        "main_before": main_tip,
        "main_after": main_tip,
        "reviewed": None,
        "source_before": None,
        "candidate_sha": main_tip,
        "first_parent": None,
        "second_parent": None,
        "message": None,
        "verification": "PASS",
        "verification_seconds": None,
        "evidence": None,
        "evidence_reason": "RECOVERED",
        "candidate_ref": matching[0],
        "recovery_status": "CONSISTENT",
    }
    if head != main_tip or status:
        result.update(
            recovery_status="REQUIRES_MANUAL_RECONCILIATION",
            recovery_required=True,
            refusal=stop(
                "RECOVERY_REQUIRED",
                f"candidate is main={main_tip}, but HEAD={head} and status={status!r}; retained {matching[0]}",
                after_candidate=True,
            ),
        )
        return STOP_AFTER_CANDIDATE, result
    if check:
        return 0, result
    for ref_name in matching:
        git(repo, "update-ref", "-d", ref_name, main_tip)
    result["candidate_ref"] = None
    _note_integration(repo, result, main_tip, reviewed, binding)
    return 0, result


def _patch_ids(repo: Path, commits: list[str]) -> list[str]:
    """`git patch-id --stable` of each commit, in order; an empty change has the empty ID."""
    if not commits:
        return []
    patches = git(repo, "diff-tree", "--stdin", "-p", "--no-color", input="\n".join(commits) + "\n").stdout
    ids = {}
    for line in git(repo, "patch-id", "--stable", input=patches).stdout.splitlines():
        patch_id, _, sha = line.partition(" ")
        ids[sha] = patch_id
    return [ids.get(sha, "") for sha in commits]


def _commits(repo: Path, range_spec: str) -> tuple[list[str], int]:
    """The commits of the range oldest first, and how many of them are merges."""
    listed = git(repo, "rev-list", "--reverse", range_spec).stdout.split()
    merges = len(git(repo, "rev-list", "--merges", range_spec).stdout.split())
    return listed, merges


def carry_over(repo: Path, main: str, approved: str, rebased: str, main_tip: str) -> dict:
    """Prove ``rebased`` is a clean rebase of the unpublished ``approved`` onto ``main_tip``.

    Same commit count and order, every `git patch-id --stable` equal, and a
    conflict-free replay of the approved commits onto ``main_tip`` that yields
    the rebased tree. Writes only unreferenced objects; any failure is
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
        if not id_a or id_a != id_b:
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
    return {"carried_over_from": approved, "rebased": rebased, "commits": len(old), "main_between": between}


@dataclass
class Moved:
    """How far the update of `main` went; filled as it goes, so a stop still reports it."""

    candidate_ref: str | None = None
    updated: bool = False


def _new_result(t: Target, report: gp.Report) -> dict:
    """The result of a run whose preflight gave ``report``, before anything is built."""
    return {
        "command": "integrate",
        **_binding_keys(t.binding),
        "verdict": report.verdict,
        "reason": report.reason,
        "main_before": report.evidence["main_tip"],
        "main_after": report.evidence["main_tip"],
        "reviewed": t.reviewed,
        "source_before": report.evidence["topic_tip"],
        "candidate_sha": None,
        "first_parent": None,
        "second_parent": None,
        "message": None,
        "verification": "NOT_RUN",
        "verification_seconds": None,
        "evidence": None,
        "evidence_reason": None,
        "candidate_ref": None,
    }


def _fast_forward(t: Target, candidate_sha: str, source_before: str, main_before: str, reuse: dict | None,
                  result: dict, moved: Moved) -> str:
    """The last drift checks, the recovery ref, the update of `main` and its ledger line, in this order; the step's
    result."""
    repo, main, branch, reviewed = t.repo, t.main, t.branch, t.reviewed
    # Final source and target checks are inside the cooperative slot.
    if rev(repo, branch, fresh=True) != source_before or source_before != reviewed:
        raise stop("REF_DRIFT", "source tip changed after candidate verification; main unchanged", after_candidate=True)
    if rev(repo, main, fresh=True) != main_before or rev(repo, "HEAD", fresh=True) != main_before:
        raise stop("REF_DRIFT", f"{main} drifted after candidate verification; main unchanged", after_candidate=True)
    if git(repo, "status", "--porcelain", "--untracked-files=no", fresh=True).stdout.strip():
        raise stop("REF_DRIFT", "integration checkout became dirty; main unchanged", after_candidate=True)

    candidate_ref = moved.candidate_ref = f"{CANDIDATE_REFS}/{candidate_sha}"
    ref_create = git(repo, "update-ref", candidate_ref, candidate_sha, check=False)
    if ref_create.returncode:
        raise Refused("CANDIDATE_REF_FAILED", f"could not retain candidate recovery ref: {(ref_create.stderr or ref_create.stdout).strip()}")
    result["candidate_ref"] = candidate_ref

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
        _note_integration(repo, result, candidate_sha, reviewed, t.binding, t.carried_from, main_before,
                          t.verifier, reuse_note(reuse))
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
            result["evidence"] = str(write_evidence(repo, {
                "schema": evidence_schema(built.report),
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
    return "WRITE_FAILED" if result.get("integration_record_warning") else \
        "WRITE_FAILED evidence" if result.get("evidence_reason") == "WRITE_FAILED" else "OK"


def integrate(t: Target, steps: cli_conventions.Steps | None = None) -> tuple[int, dict]:
    """Integrate ``t``; ``steps`` prints a line as each step ends, on stderr (docs/WORKFLOW.md § 5. The Owner
    integrates)."""
    repo, main, branch, reviewed = t.repo, t.main, t.branch, t.reviewed
    with IntegrationSlot(repo):
        gp.memo_invalidate()  # the run reads the refs as of the slot, not as `resolve` read them
        main_tip_for_refs = rev(repo, main)
        stale_candidate_refs = []
        for line in git(repo, "for-each-ref", "--format=%(refname) %(objectname)", CANDIDATE_REFS).stdout.splitlines():
            name, _, sha = line.partition(" ")
            if sha != main_tip_for_refs:
                stale_candidate_refs.append({"ref": name, "sha": sha})
        recovered_candidates: list[dict] = []
        recovered = _recover_interrupted_update(
            repo, main, branch, reviewed, t.binding, recovered_candidates
        )
        if recovered is not None:
            code, recovered_result = recovered
            if stale_candidate_refs:
                recovered_result["stale_candidate_refs"] = stale_candidate_refs
            return code, recovered_result
        if branch is None:
            raise stop("ALREADY_MERGED", f"the reviewed SHA {reviewed} is already reachable from {main}; nothing to integrate")
        if steps is not None:
            steps.begin()
        report = merge_preflight(repo, branch, reviewed, main)
        main_before = report.evidence["main_tip"]
        source_before = report.evidence["topic_tip"]
        result = _new_result(t, report)
        if recovered_candidates:
            result["recovered_candidates"] = recovered_candidates
        if stale_candidate_refs:
            result["stale_candidate_refs"] = stale_candidate_refs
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
        cli_conventions.step_done(steps, "preflight", report.verdict + (f" reuse {reuse_reason}" if reuse_reason else ""))
        built = Built()
        moved = Moved()
        try:
            with build_and_verify(
                repo, main_before, reviewed, report.verdict, t.verify_argv, t.timeout, built,
                branch=branch, records_only=t.binding.records_only, timeout_source=t.timeout_source,
                steps=steps, reuse=reuse, reuse_reason=None if reuse else reuse_reason,
                tasks=t.binding.tasks, project=t.project,
            ):
                built.fill(result)
                with cli_conventions.timed_step(steps, "fast-forward") as outcome:
                    outcome.value = _fast_forward(t, built.candidate_sha, source_before, main_before, reuse, result,
                                                  moved)
                with cli_conventions.timed_step(steps, "ledger") as outcome:
                    outcome.value = _record_run(t, built, main_before, reuse, result)
            code = 0
        except Refused as exc:
            built.fill(result)
            result["refusal"] = exc
            if moved.updated:
                result["recovery_required"] = True
            elif built.candidate_sha and reuse is None and exc.token in VERIFIER_FAILURES \
                    and not t.binding.records_only:
                record_candidate(t, report.verdict, main_before, built, FAIL)
            code = exc.code
        finally:
            if built.cleanup_warning:
                result["candidate_cleanup_warning"] = built.cleanup_warning
            # Keep the immutable candidate ref when integration/verification
            # failed. On success main now retains the commit through its branch.
            if (
                moved.candidate_ref
                and not result.get("recovery_required")
                and result.get("verification") == "PASS"
                and result.get("main_after") == result.get("candidate_sha")
            ):
                git(repo, "update-ref", "-d", moved.candidate_ref, check=False)
                result["candidate_ref"] = None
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
        f"CHECK {verdict} {reason}: {t.project} branch={t.branch or '-'} tip={gp.short(tip)} "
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


class _Parser(argparse.ArgumentParser):
    """Argument errors take the `ERROR <TOKEN> <detail>` form of § Command results."""

    def error(self, message: str):
        raise Refused("USAGE", message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="atc integrate", allow_abbrev=False, **cli_conventions.form(
        "Fast-forward main to a task's reviewed branch through a verified candidate. The Owner runs it.",
        "The reviewed SHA is the one the newest PASS review report of the task names\n"
        "(~/.atc/reports/ID-SHA-review.md), or --sha. The branch is the one the task record names; commits after\n"
        "the reviewed SHA stop it, and a branch rebased onto main carries the approval over when every patch-id\n"
        "matches. The verifier and its timeout are the ones AGENTS.md on main declares.\n\n"
        "Progress goes to stderr, also under --json: 'STEP <step> <name> <seconds>s <result>' as each of fetch,\n"
        "preflight, candidate, verify, fast-forward and ledger ends, a refusal's token as the result where a step\n"
        "stops. verify also has a line as it starts naming the verifier's log, and the verifier's lines follow\n"
        "as '  verify: ' lines while it runs. --check prints no step line.",
        exit="0 integrated, or CHECK FF / CHECK NO_FF; 1 STOP before a candidate exists; 2 ERROR; 3 STOP after the "
             "candidate exists, main unchanged, or a required recovery",
        see="GIT_WORKFLOW.md § Integrate, § Command results"))
    parser.add_argument("task", metavar="ID", help="the task record ID; its prefix names the repository")
    parser.add_argument("--sha", metavar="SHA", help="the reviewed SHA: " + SHA_FORM + " (default: the newest PASS "
                                                     "review report's)")
    parser.add_argument("--check", action="store_true",
                        help="write nothing: resolve, preflight and warn without a slot or candidate; exit 0 when "
                             "the integration would proceed")
    cli_conventions.add_json(parser)
    return parser


def _report_refusal(report: gp.Report) -> dict:
    return {"verdict": report.verdict, "reason": report.reason, "detail": report.detail, "hint": report.next}


def _print_stop_report(report: gp.Report, payload: dict, as_json: bool) -> None:
    print(f"{report.verdict} {report.reason}: {report.detail}", file=sys.stderr)
    if report.next:
        print(f"hint: {report.next}", file=sys.stderr)
    if as_json:
        print(json.dumps({**payload, "preflight": asdict(report), "refusal": _report_refusal(report)}, indent=2))


def _print_refusal(refusal: Refused, payload: dict, as_json: bool) -> None:
    print("\n".join(refusal.lines()), file=sys.stderr)
    if as_json:
        print(json.dumps({**payload, "refusal": refusal.as_dict()}, indent=2))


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
            f"repository's .pre-commit-config.yaml holds a whitespace hook, DIFF_CHECK_FAILED on an atc-testkit "
            f"before 0.15.0")


def check(t: Target, as_json: bool) -> int:
    payload = {"command": "integrate", "check": True, "resolved": {**asdict(t), "repo": str(t.repo)}}
    gp.memo_invalidate()  # the run reads the refs anew, not as `resolve` read them
    recovered = _recover_interrupted_update(t.repo, t.main, t.branch, t.reviewed, t.binding, [], check=True)
    if recovered is not None:
        code, result = recovered
        refusal = result.pop("refusal", None)
        if refusal is not None:
            _print_refusal(refusal, {**payload, **result}, as_json)
        elif as_json:
            print(json.dumps({**payload, **result}, indent=2))
        else:
            print(render_check(result["verdict"], result["reason"], t, result["main_after"]))
        return code
    if t.branch is None:
        _print_refusal(
            stop("ALREADY_MERGED", f"the reviewed SHA {t.reviewed} is already reachable from {t.main}; nothing to integrate"),
            payload, as_json,
        )
        return STOP_BEFORE_CANDIDATE
    if warning := diff_check_warning(t.repo, t.main, t.reviewed):
        t.warnings.append(warning)
        payload["resolved"]["warnings"] = list(t.warnings)
        print(f"WARNING {warning}", file=sys.stderr)
    report = merge_preflight(t.repo, t.branch, t.reviewed, t.main)
    if report.verdict == "STOP":
        _print_stop_report(report, payload, as_json)
        return STOP_BEFORE_CANDIDATE
    carried = None
    if t.carried_from:
        try:
            carried = carry_over(t.repo, t.main, t.carried_from, t.reviewed, report.evidence["main_tip"])
        except Refused as refusal:
            _print_refusal(refusal, {**payload, "preflight": asdict(report)}, as_json)
            return refusal.code
    if t.binding.records_only and (refusal := check_records_tree(t, report.verdict, report.evidence["main_tip"])):
        _print_refusal(refusal, {**payload, "preflight": asdict(report)}, as_json)
        return refusal.code
    reuse = check_reuse(t, report.verdict, report.evidence["main_tip"])
    if as_json:
        print(json.dumps({**payload, "preflight": asdict(report), **({"carried_over": carried} if carried else {}),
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


def main(argv: list[str] | None = None, root: Path = hw.ROOT, cwd: str | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except Refused as refusal:
        print("\n".join(refusal.lines()), file=sys.stderr)
        return refusal.code
    with _human_streams(args.json), gp.memo():
        return _main(args, root, cwd)


def _main(args: argparse.Namespace, root: Path, cwd: str | None) -> int:
    payload = {"command": "integrate"}
    try:
        locations.enter()
        steps = None if args.check else cli_conventions.Steps("")
        target = resolve(target_args(args.task, args.sha, root, check=args.check), root, cwd or os.getcwd(), steps)
        _name_paths(target)
        for warning in target.warnings:
            print(f"WARNING {warning}", file=sys.stderr)
        if args.check:
            return check(target, args.json)
        code, result = integrate(target, steps)
    except locations.Refusal as refusal:
        print(f"STOP {refusal.token}: {refusal.detail}", file=sys.stderr)
        if args.json:
            print(json.dumps({**payload, "refusal": {
                "verdict": "STOP", "reason": refusal.token, "detail": refusal.detail, "hint": None,
            }}, indent=2))
        return refusal.code
    except Refused as refusal:
        _print_refusal(refusal, payload, args.json)
        return refusal.code
    except (GitError, RuntimeError) as exc:
        _print_refusal(Refused("GIT" if isinstance(exc, GitError) else "RUNTIME", str(exc)), payload, args.json)
        return ERROR
    log = result.pop(LOG_KEY, None)
    result["project"] = target.project
    result["warnings"] = target.warnings
    report = result.pop("report", None)
    refusal = result.pop("refusal", None)
    if not args.json:
        for key in ("verification_warning", "candidate_cleanup_warning", "integration_record_warning", "push_warning"):
            if result.get(key):
                print(f"WARNING {result[key]}", file=sys.stderr)
        for entry in result.get("recovered_candidates", []):
            print(
                f"NOTE recovery ref for candidate {entry['candidate_sha']}: {entry['disposition']}"
                f" ({', '.join(entry['candidate_refs'])})",
                file=sys.stderr,
            )
        if (result.get("ledger_backfill") or {}).get("added"):
            print(f"ledger: backfilled {result['ledger_backfill']['added']} lines", file=sys.stderr)
    if report is not None:
        _print_stop_report(report, result, args.json)
    elif refusal is not None:
        _print_refusal(refusal, result, args.json)
    elif args.json:
        print(json.dumps({**result, "hint": f"atc task close {args.task}"}, indent=2))
    else:
        print(render_result(result, target.binding, target.project, log))
    return code


def verify(t: Target, as_json: bool, steps: cli_conventions.Steps | None = None) -> int:
    """`atc test ID --candidate`: preflight as `--check` does, then `build_and_verify` with no slot; ``steps`` reports
    each step on stderr."""
    payload = {"command": "test", "resolved": {**asdict(t), "repo": str(t.repo)}}
    gp.memo_invalidate()  # the run reads the refs anew, not as `resolve` read them
    if t.branch is None:
        _print_refusal(
            stop("ALREADY_MERGED", f"the reviewed SHA {t.reviewed} is already reachable from {t.main}; nothing to verify"),
            payload, as_json,
        )
        return STOP_BEFORE_CANDIDATE
    if steps is not None:
        steps.begin()
    report = merge_preflight(t.repo, t.branch, t.reviewed, t.main)
    cli_conventions.step_done(steps, "preflight", f"STOP {report.reason}" if report.verdict == "STOP" else report.verdict)
    if report.verdict == "STOP":
        _print_stop_report(report, payload, as_json)
        return STOP_BEFORE_CANDIDATE
    payload["preflight"] = asdict(report)
    main_before = report.evidence["main_tip"]
    if main_before != t.main_tip:
        _print_refusal(stop(
            "REF_DRIFT", f"{t.main} moved from {t.main_tip}, whose verification section was read, to {main_before}",
        ), payload, as_json)
        return STOP_BEFORE_CANDIDATE
    if t.carried_from:
        try:
            payload["carried_over"] = carry_over(t.repo, t.main, t.carried_from, t.reviewed, main_before)
        except Refused as refusal:
            _print_refusal(refusal, payload, as_json)
            return refusal.code
    result: dict = {}
    built = Built()
    try:
        with build_and_verify(
            t.repo, main_before, t.reviewed, report.verdict, t.verify_argv, t.timeout, built,
            branch=t.branch, records_only=t.binding.records_only, timeout_source=t.timeout_source, steps=steps,
            command="verify", tasks=t.binding.tasks, project=t.project,
        ):
            pass
    except Refused as refusal:
        built.fill(result)
        if built.candidate_sha and refusal.token in VERIFIER_FAILURES and not t.binding.records_only:
            result["candidate_record"] = record_candidate(t, report.verdict, main_before, built, FAIL)
        log = result.pop(LOG_KEY, None)
        _print_refusal(refusal, {**payload, **result, "log": log}, as_json)
        return refusal.code
    built.fill(result)
    if built.report is not None and not t.binding.records_only:
        result["candidate_record"] = record_candidate(t, report.verdict, main_before, built, PASS)
    log = result.pop(LOG_KEY, None)
    if built.cleanup_warning:
        print(f"WARNING {built.cleanup_warning}", file=sys.stderr)
    if as_json:
        print(json.dumps({**payload, **result, "verdict": "PASS", "exit_code": 0, "hint": None,
                          "merge": report.verdict, "log": log,
                          "candidate_cleanup_warning": built.cleanup_warning}, indent=2))
        return 0
    if built.warning:
        print(f"WARNING {built.warning}", file=sys.stderr)
    print(f"PASS candidate {built.candidate_sha} {report.verdict}" + (f" log {log}" if log else ""))
    return 0


def run_candidate(task: str, sha: str | None, root: Path = hw.ROOT, cwd: str | None = None,
                  as_json: bool = False) -> int:
    """`atc test ID --candidate [--sha SHA]`: the candidate `atc integrate ID` would build, verified without the
    Integration Slot, a ref update or authority; the SHA defaults to the branch tip the record names."""
    with _human_streams(as_json), gp.memo():
        try:
            locations.enter()
            steps = cli_conventions.Steps("")
            target = resolve(target_args(task, sha or branch_tip(task, root), root, check=True, verify_only=True),
                             root, cwd or os.getcwd(), steps)
            _name_paths(target)
            for warning in target.warnings:
                print(f"WARNING {warning}", file=sys.stderr)
            return verify(target, as_json, steps)
        except locations.Refusal as refusal:
            print(f"STOP {refusal.token}: {refusal.detail}", file=sys.stderr)
            return refusal.code
        except Refused as refusal:
            _print_refusal(refusal, {"command": "test"}, as_json)
            return refusal.code
        except (GitError, RuntimeError) as exc:
            _print_refusal(Refused("GIT" if isinstance(exc, GitError) else "RUNTIME", str(exc)), {"command": "test"},
                           as_json)
            return ERROR


if __name__ == "__main__":
    sys.exit(main())
