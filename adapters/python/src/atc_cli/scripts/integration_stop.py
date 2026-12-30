"""The stops of an integration and their exit codes (GIT_WORKFLOW.md § Command results)."""
from __future__ import annotations

import cli_conventions
import git_preflight as gp

STOP_BEFORE_CANDIDATE = 1
ERROR = 2
STOP_AFTER_CANDIDATE = 3

_RERUN = "run again; the preflight reassesses the table against the new refs"
_CORRECT = (
    "correct the cause on the topic branch with a new commit and re-review it, "
    "or correct the project's verifier, then run again"
)
_GIT_MESSAGE = "fix what Git's message names, then run again"
_NO_CANDIDATE = "docs/WORKFLOW.md § 5 says how when no candidate can pass"
_OWNERS = "the Owner integrates this one, without --standing"
# Refusals outside the preflight table (`GIT_WORKFLOW.md` § Command results).
NEXT = {
    **gp.NEXT,
    "VERIFICATION_SECTION_MISSING": (
        "obtain the section from the owner, add it under GIT_WORKFLOW.md § Project verification section, "
        "then run again"
    ),
    "REF_DRIFT": _RERUN,
    "VERIFICATION_FAILED": _CORRECT,
    "VERIFICATION_TIMEOUT": _CORRECT,
    "WORKER_WAIT_TIMEOUT": "run again when the host's test workers are free; the runs holding them: atc doctor -v",
    "VERIFIER_TURN_TIMEOUT": "run it again later; what runs and waits: atc host",
    "CANDIDATE_CHANGED": _CORRECT,
    "RECOVERY_REQUIRED": (
        "reconcile main and its checkout with the retained candidate ref the detail names "
        "before any other integration of this repository"
    ),
    "LEDGER_WRITE_FAILED": (
        "make the ledger the detail names writable, then run the same command again; it writes the line from the "
        "retained recovery ref"
    ),
    "CARRY_OVER_REFUSED": "the rebased tip needs a fresh review; integrate the SHA that review names",
    "TASK_NOT_FOUND": "commit the task's record on the topic branch and re-review, or name the task the record holds",
    "TASK_BRANCH_MISMATCH": "integrate the branch the record binds, or correct the record on the topic and re-review",
    "TASK_AUTHORITY_CHANGED": (
        "move the authority change into a range that changes only .atc/tasks/ and integrate it on its own; "
        "keep authority and authority_basis of records on main unchanged elsewhere"
    ),
    "TASK_ID_TAKEN": "take the next free number for the record on the topic, re-review, then run again",
    "AUTHORITY_REFERENCE_REFUSED": "integrate a range that touches .atc/tasks/ under the ID of a record it changes",
    "NO_BRANCH": "restore the record's branch at the reviewed SHA, or correct the record's branch and re-review",
    "GIT_FAILED": "fix what Git's message names, then run it again",
    "RUNTIME": "fix what the error names, then run it again",
    "REPO_LINKED_WORKTREE": "name the main checkout as the project's repo in workspace.yaml",
    "CANDIDATE_NOT_CREATED": _GIT_MESSAGE,
    "CANDIDATE_MERGE_FAILED": _GIT_MESSAGE,
    "CANDIDATE_REF_FAILED": _GIT_MESSAGE,
    "VERIFIER_ARGV_INVALID": f"make the file on main a JSON array of strings, the program first; {_NO_CANDIDATE}",
    "VERIFY_TIMEOUT_INVALID": "give Verifier timeout: a number of seconds above 0 in AGENTS.md on main",
    "NO_PASS_REVIEW": "the reviewer's PASS comes first; --check checks the branch before it",
    "STANDING_STOPPED": _OWNERS,
    "NOT_PREAUTHORIZED": _OWNERS,
    "NOT_VERIFIED": "verify the candidate first: atc test ID --candidate --sha SHA",
    "POLICY_INVALID": "correct policies/standing-integration.yaml on main; until then the Owner integrates",
}


def program_hint(argv0: str) -> str:
    """The way out when the verifier's program ``argv0`` cannot be run."""
    return f"install {argv0} or correct the argv file AGENTS.md names; {_NO_CANDIDATE}"


class Refused(cli_conventions.Refusal):
    """A refusal of an integration: `STOP <TOKEN>` with exit 1 or 3, or `ERROR <TOKEN>` with exit 2. Its hint is
    ``hint``, else the token's row of ``NEXT``."""

    def __init__(self, token: str, detail: str, code: int = ERROR, extra: list[str] | None = None,
                 evidence: dict | None = None, hint: str | None = None) -> None:
        super().__init__(token, detail, hint or NEXT[token], code)
        self.extra = extra or []
        self.evidence = evidence

    def as_dict(self) -> dict:
        found = super().as_dict()
        return {**found, "evidence": self.evidence} if self.evidence is not None else found


def stop(token: str, detail: str, *, after_candidate: bool = False, extra: list[str] | None = None,
         evidence: dict | None = None, hint: str | None = None) -> Refused:
    """The stop ``token``; ``hint`` is the step that resolves this one, in place of the token's own."""
    return Refused(token, detail, STOP_AFTER_CANDIDATE if after_candidate else STOP_BEFORE_CANDIDATE, extra, evidence,
                   hint)
