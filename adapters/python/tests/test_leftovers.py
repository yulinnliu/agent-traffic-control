"""docs/ATC_HOME.md § Leftovers: what `atc doctor` names under the ATC home, in ``<tmp>`` and among the worktrees."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path

import pytest

from atc_testkit import owner, scratch
from leftovers import collect, home_entries  # bound here: conftest's _no_host_leftovers replaces the module's
from test_task_records import PROJECT, Workspace, run_git, ws  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration
NOW = datetime.now(UTC) + timedelta(days=8, minutes=1)
EMPTY = {"home": [], "tmp": [], "scratches": [], "worktrees": [], "errors": []}


@pytest.fixture()
def environ(atc_tmp: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    home = tmp_path / "home"
    (home / ".atc").mkdir(parents=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    return {"HOME": str(home), "USERPROFILE": str(home), "ATC_TMP": str(atc_tmp)}


def paths(found: dict[str, list], key: str) -> list[str]:
    assert found["errors"] == []
    return [entry["path"] for entry in found[key]]


def aged(path: Path, days: float = 8) -> Path:
    """``path``, made as a directory when it is missing, last modified ``days`` before ``NOW``."""
    if not path.exists():
        path.mkdir(parents=True)
    stamp = (NOW - timedelta(days=days)).timestamp()
    os.utime(path, (stamp, stamp))
    return path


def snapshot(root: Path) -> dict[str, int]:
    return {str(path): path.lstat().st_mtime_ns for path in sorted(root.rglob("*"))}


def test_an_entry_of_the_home_outside_the_layout_is_named(ws: Workspace, environ: dict[str, str]) -> None:
    home = Path(environ["HOME"]) / ".atc"
    for name in ("tmp", "run", "enforcement", "content", "cache", "reports", "notes", "jtloc"):
        (home / name).mkdir()
    for name in ("config.toml", "stray.txt"):
        (home / name).write_text("", encoding="utf-8")
    found = collect(ws.root, environ, NOW)
    assert paths(found, "home") == [str(home / "jtloc"), str(home / "stray.txt")]
    assert {entry["detail"] for entry in found["home"]} == {"outside the layout"}


def test_a_tmp_elsewhere_in_the_home_is_part_of_it(tmp_path: Path) -> None:
    home = tmp_path / ".atc"
    (home / "fast" / "t").mkdir(parents=True)
    (home / "stray").mkdir()
    assert [entry["path"] for entry in home_entries(home, home / "fast" / "t")] == [str(home / "stray")]


def test_an_old_entry_of_tmp_nothing_accounts_for_is_named(ws: Workspace, environ: dict[str, str], atc_tmp: Path) -> None:
    (atc_tmp / "DEMO-0208-log.txt").write_text("x", encoding="utf-8")
    stray = [aged(atc_tmp / "0cb"), aged(atc_tmp / "DEMO-0208-log.txt")]
    for name in ("systmp", "candidates"):
        aged(atc_tmp / name)
    scratch.register(atc_tmp, aged(atc_tmp / "mine"), atc_tmp / "mine/tree", NOW - timedelta(days=8), task="DEMO-0001")
    aged(owner.write_marker(aged(atc_tmp / "live"), owner.TEST_ROOT, ws.root, None))
    for name in (scratch.REGISTRY_NAME, scratch.LOCK_NAME):
        aged(atc_tmp / name)
    aged(atc_tmp / "young", 6)
    assert paths(collect(ws.root, environ, NOW), "tmp") == [str(path) for path in stray]


def test_a_directory_whose_marked_owner_is_gone_is_named(ws: Workspace, environ: dict[str, str], atc_tmp: Path) -> None:
    marker = owner.write_marker(aged(atc_tmp / "gone"), "verify", ws.root, None)
    marker.write_text(json.dumps({**json.loads(marker.read_text(encoding="utf-8")), "created": "0"}), encoding="utf-8")
    assert paths(collect(ws.root, environ, NOW), "tmp") == [str(atc_tmp / "gone")]


def test_an_old_scratch_line_without_task_and_source_is_named(ws: Workspace, environ: dict[str, str],
                                                              atc_tmp: Path) -> None:
    for name, days, extra in (("taskless", 8, {}), ("young", 6, {}), ("tasked", 8, {"task": "DEMO-0001"}),
                              ("checkout", 8, {"source": str(ws.repo), "commit": "a" * 40}), ("missing", 8, {})):
        if name != "missing":
            (atc_tmp / name).mkdir()
        scratch.register(atc_tmp, atc_tmp / name, atc_tmp / name / "tree", NOW - timedelta(days=days), **extra)
    found = collect(ws.root, environ, NOW)
    assert found["scratches"] == [{"path": str(atc_tmp / "taskless"), "detail": "names no task"}]


def test_a_worktree_outside_the_managed_places_is_named(ws: Workspace, environ: dict[str, str], atc_tmp: Path,
                                                        tmp_path: Path) -> None:
    ws.worktree(ws.repo, "claude+DEMO-0001", "claude+DEMO-0001")
    codex = Path(environ["HOME"]) / ".codex" / "worktrees" / "1a2b" / PROJECT
    places = [atc_tmp / "candidates" / "c1", atc_tmp / "review" / "tree", codex, tmp_path / "squash116"]
    for place in places:
        run_git(ws.repo, "worktree", "add", "-q", "--detach", str(place))
    run_git(ws.root, "worktree", "add", "-q", "--detach", str(tmp_path / "root-stray"))
    scratch.register(atc_tmp, atc_tmp / "review", atc_tmp / "review/tree", task="DEMO-0001")
    found = collect(ws.root, environ, NOW)
    assert paths(found, "worktrees") == [str(tmp_path / "root-stray"), str(tmp_path / "squash116")]
    assert found["worktrees"][1]["detail"] == f"a worktree of {PROJECT} outside the managed places"


@pytest.mark.parametrize("exists", [False, True], ids=["missing", "plain folder"])
def test_a_project_without_a_repository_hides_no_worktree_and_adds_none(ws: Workspace, environ: dict[str, str],
                                                                        tmp_path: Path, exists: bool) -> None:
    """In a plain folder Git answers for the workspace's own repository around it."""
    text = (ws.root / "workspace.yaml").read_text(encoding="utf-8")
    aside = "  aside:\n    repo: projects/aside\n    worktrees: worktrees/aside\n    state: state/aside\n"
    (ws.root / "workspace.yaml").write_text(text.replace("projects:\n", f"projects:\n{aside}", 1), encoding="utf-8")
    if exists:
        (ws.root / "projects" / "aside").mkdir()
    for repo, name in ((ws.root, "root-stray"), (ws.repo, "stray")):
        run_git(repo, "worktree", "add", "-q", "--detach", str(tmp_path / name))
    assert paths(collect(ws.root, environ, NOW), "worktrees") == [str(tmp_path / "root-stray"), str(tmp_path / "stray")]


def test_a_list_that_cannot_be_read_leaves_the_others(ws: Workspace, environ: dict[str, str], atc_tmp: Path) -> None:
    (ws.root / "workspace.yaml").write_text("version: 1\n", encoding="utf-8")
    aged(atc_tmp / "0cb")
    found = collect(ws.root, environ, NOW)
    assert [entry["path"] for entry in found["tmp"]] == [str(atc_tmp / "0cb")]
    assert len(found["errors"]) == 1 and found["errors"][0].startswith("worktrees: MAP_INVALID: ")


def test_an_unsuitable_tmp_is_the_only_error(ws: Workspace, environ: dict[str, str]) -> None:
    found = collect(ws.root, {**environ, "ATC_TMP": "relative"}, NOW)
    assert len(found["errors"]) == 1 and found["errors"][0].startswith("tmp: ATC_TMP_UNSUITABLE ")
    assert {**found, "errors": []} == EMPTY


def test_ci_names_nothing_and_the_inventory_changes_nothing(ws: Workspace, environ: dict[str, str], atc_tmp: Path) -> None:
    aged(atc_tmp / "0cb")
    (Path(environ["HOME"]) / ".atc/jtloc").mkdir()
    before = snapshot(atc_tmp), snapshot(Path(environ["HOME"]))
    assert collect(ws.root, {**environ, "CI": "1"}, NOW) == EMPTY
    found = collect(ws.root, environ, NOW)
    assert len(found["tmp"]) == len(found["home"]) == 1
    assert (snapshot(atc_tmp), snapshot(Path(environ["HOME"]))) == before
