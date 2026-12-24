"""The pre-push gate, and what this project tells atc-testkit (docs/TESTKIT.md § What a project supplies)."""
from pathlib import Path

from atc_testkit import gate
from atc_testkit.project import Project
from atc_testkit.selection import Selection

ROOT = Path(__file__).resolve().parents[1]


def select(paths, baseline_deltas):
    """The whole suite for any change but Markdown."""
    selection = Selection(test_order=("tests",))
    if paths is None or any(not path.endswith(".md") for path in paths):
        selection.full = True
        selection.reasons.append("a path that is not Markdown")
    return selection


PROJECT = Project(root=ROOT, argv_file=ROOT / "scripts/integration-verify.json", select=select)

if __name__ == "__main__":
    raise SystemExit(gate.main(PROJECT))
