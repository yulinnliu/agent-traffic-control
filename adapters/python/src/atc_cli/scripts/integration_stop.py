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
# Stops outside the preflight table (`GIT_WORKFLOW.md` § Command results).
NEXT = {
    **gp.NEXT,
    "VERIFICATION_SECTION_MISSING": (
        "obtain the section from the owner, add it under GIT_WORKFLOW.md § Project verification section, "
        "then run again"
    ),
    "REF_DRIFT": _RERUN,
    "VERIFICATION_FAILED": _CORRECT,
    "VERIFICATION_TIMEOUT": _CORRECT,
    "WORKER_WAIT_TIMEOUT": "run again when the host's test workers are free; atc doctor lists the runs holding them",
    "VERIFIER_TURN_TIMEOUT": (
        "run again when the host's other verifier has ended; atc doctor -v names the run holding the verifier turn"
    ),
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
    "NO_PASS_REVIEW": "the reviewer's PASS comes first; --check checks the branch before it",
}


class Refused(Exception):
    """A refusal: `STOP <TOKEN>` with exit 1 or 3, or `ERROR <TOKEN>` with exit 2."""

    def __init__(self, token: str, detail: str, code: int = ERROR, extra: list[str] | None = None,
                 evidence: dict | None = None, hint: str | None = None) -> None:
        super().__init__(detail)
        self.token, self.detail, self.code = token, detail, code
        self.next = hint or (NEXT[token] if code != ERROR else None)
        self.extra = extra or []
        self.evidence = evidence

    def lines(self) -> list[str]:
        if self.code == ERROR:
            return [f"ERROR {self.token} {self.detail}", *self.extra]
        return [f"STOP {self.token}: {self.detail}", f"hint: {self.next}", *self.extra]

    def as_dict(self) -> dict:
        found = {"verdict": cli_conventions.EXIT_NAMES[self.code], "reason": self.token,
                 "detail": self.detail, "hint": self.next}
        return {**found, "evidence": self.evidence} if self.evidence is not None else found


def stop(token: str, detail: str, *, after_candidate: bool = False, extra: list[str] | None = None,
         evidence: dict | None = None, hint: str | None = None) -> Refused:
    """The stop ``token``; ``hint`` is the step that resolves this one, in place of the token's own."""
    return Refused(token, detail, STOP_AFTER_CANDIDATE if after_candidate else STOP_BEFORE_CANDIDATE, extra, evidence,
                   hint)
