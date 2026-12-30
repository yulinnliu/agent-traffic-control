"""A repository whose Owner pre-authorized kinds of work, a task on it and that task's review, for the tests of
`atc integrate --standing` (docs/WORKFLOW.md § 5, Pre-authorized work)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import git_history
from test_git_integrate import main_tip, run_git, task_id, task_record

TASK = "ATC-0001"  # `task_id("topic")`
POLICY = """version: 1
kinds:
  - name: documents
    paths: ["docs/**"]
  - name: everything
    paths: ["**"]
owner:
  - path: "src/Billing/**"
    reason: Critical for this project.
"""


def ledger(repo: Path, line: dict) -> None:
    path = repo / ".git" / "atc" / "integrations.jsonl"
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(line) + "\n")


def on_main(repo: Path, files: dict[str, str | None], kind: str | None = "owner_words") -> str:
    """Commit ``files`` on main; with ``kind``, the ledger says an integration of that authority brought them."""
    before = main_tip(repo)
    for name, content in files.items():
        path = repo / name
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "change main")
    commit = main_tip(repo)
    if kind is not None:
        ledger(repo, {"candidate_sha": commit, "reviewed": commit, "main_before": before, "commits": [commit],
                      "task": "ATC-0900", "authority": {"kind": kind}, "records_only": False,
                      "integrated_at": "2026-01-01T00:00:00+00:00"})
    return commit


def granted(repo: Path, policy: str = POLICY) -> str:
    """The commit that puts ``policy`` on main by an integration the Owner ran."""
    return on_main(repo, {"policies/standing-integration.yaml": policy})


def work(repo: Path, files: dict[str, str | None], level: str | None = "standard", branch: str = "topic") -> str:
    """The tip of a new ``branch`` whose one commit changes ``files`` and adds the task's record."""
    record = task_record(branch) + (f"tests: {level}\n" if level else "")
    change = git_history.Commit({f".atc/tasks/{task_id(branch)}.yaml": record, **files}, f"work on {branch}")
    return git_history.import_commits(repo, branch, [change], start="main")[-1]


def review(reports: Path, sha: str, first: str = "PASS", last: str | None = None, age: float = 0) -> Path:
    """The review file of ``TASK`` at ``sha``, written ``age`` seconds ago; ``last`` replaces its last line."""
    last = f"atc integrate {TASK} --sha {sha} --standing" if last is None else last
    path = reports / f"{TASK}-{sha}-review.md"
    path.write_text(f"{first}\n\nFindings: none\n\n{last}\n", encoding="utf-8")
    if age:
        at = path.stat().st_mtime - age
        os.utime(path, (at, at))
    return path
