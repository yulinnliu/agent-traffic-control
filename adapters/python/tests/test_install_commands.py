"""Every command that installs `atc` names one exact patch of the Python `requires-python` declares."""
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

import release_pin

pytestmark = pytest.mark.unit

CHECKOUT = Path(__file__).resolve().parents[3]
# The documents that give the command. The notes of a release give it too, while the tree holds them.
DOCUMENTS = ("README.md", "README.zh-TW.md", "docs/OVERVIEW.md", "docs/WORKFLOW.md", "adapters/python/README.md",
             "adapters/python/PYPI.md")


def installs(path: Path) -> list[str]:
    """The lines that install `atc`, from the package index or from a Git tag."""
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    return [line for line in lines if line.startswith("uv tool install ")
            and (release_pin.DISTRIBUTION in line or "git+" in line)]


def test_the_named_python_is_the_one_the_distribution_declares() -> None:
    project = tomllib.loads((CHECKOUT / "adapters/python/pyproject.toml").read_text(encoding="utf-8"))["project"]
    major, minor, patch = release_pin.PYTHON.split(".")
    assert patch.isdigit()
    assert project["requires-python"] == f">={major}.{minor},<{major}.{int(minor) + 1}"


def test_every_documented_install_names_that_python() -> None:
    option = f" --python {release_pin.PYTHON} "
    found = {name: installs(CHECKOUT / name) for name in DOCUMENTS}
    assert all(found.values()), found
    # A release's notes are held to the index line alone: their Git lines stay as that release published them.
    notes = [line for path in sorted((CHECKOUT / "docs/releases").glob("*.md")) for line in installs(path)
             if "git+" not in line]
    assert not [line for line in [*sum(found.values(), []), *notes] if option not in line]


def test_the_link_script_names_that_python() -> None:
    script = (CHECKOUT / "scripts/link-skills.sh").read_text(encoding="utf-8")
    lines = [line for line in script.splitlines() if "uv tool install " in line]
    assert lines and all(f" --python {release_pin.PYTHON} " in line for line in lines), lines
