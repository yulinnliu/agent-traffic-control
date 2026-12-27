"""`atc scratch list` and `atc scratch clean` (src/atc_cli/scripts/scratch_command.py, docs/ATC_HOME.md § Scratch
registry and § Deleting) on a real registry: which scratches each acts on, and what a refused one leaves."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import json_fields
import scratch_command
from atc_testkit import scratch

pytestmark = pytest.mark.integration

TASK = "ATC-0001"
OTHER = "ATC-0002"


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    """A workspace with no project: `scratch` acts on the registry alone."""
    place = tmp_path / "workspace"
    place.mkdir()
    (place / "workspace.yaml").write_text(f"version: 1\nworkspace_root: '{place}'\nprojects: {{}}\n", encoding="utf-8")
    return place


def run(root: Path, atc_tmp: Path, *argv: str) -> int:
    return scratch_command.main(list(argv), root=root, environ={"ATC_TMP": str(atc_tmp)})


def registered(atc_tmp: Path, name: str, task: str, tree: Path | None = None) -> Path:
    place = atc_tmp / name
    (place / "tree").mkdir(parents=True)
    (place / "tree" / "f.txt").write_text("x", encoding="utf-8")
    scratch.register(atc_tmp, place, tree or place / "tree", task=task)
    return place


def refusing(place: Path):
    """The scratch's refusal: a mutant run holds it, as docs/ATC_HOME.md § Deleting step 3 has it."""
    return scratch.mutants_lock(place)


def test_clean_deletes_only_the_scratches_of_the_task(root: Path, atc_tmp: Path,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    mine = [registered(atc_tmp, name, TASK) for name in ("ATC-0001-aaaaaaa", "ATC-0001")]
    other = registered(atc_tmp, "ATC-0002-bbbbbbb", OTHER)
    assert run(root, atc_tmp, "clean", TASK) == 0
    assert capsys.readouterr().out == f"CLEAN {TASK}: 2 scratches deleted\n"
    assert not any(place.exists() for place in mine) and other.is_dir()
    assert [row.task for row in scratch.registered(atc_tmp)] == [OTHER]
    assert run(root, atc_tmp, "clean", TASK) == 0
    assert capsys.readouterr().out == f"CLEAN {TASK}: no scratch\n"
    assert run(root, atc_tmp, "clean", TASK, "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"verdict": "CLEAN", "task_id": TASK, "items": []}


def test_clean_names_each_item_and_skips_a_missing_one(root: Path, atc_tmp: Path,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    place = registered(atc_tmp, "ATC-0001-aaaaaaa", TASK)
    gone = atc_tmp / "ATC-0001-ccccccc"
    scratch.register(atc_tmp, gone, gone, task=TASK)
    assert run(root, atc_tmp, "clean", TASK, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["verdict"], result["task_id"]) == ("CLEAN", TASK) and "refusal" not in result
    json_fields.held("scratch clean", result)
    assert result["items"] == [{"verdict": "DELETED", "path": str(place), "detail": None},
                               {"verdict": "SKIPPED", "path": str(gone), "detail": "not found"}]


@pytest.mark.parametrize(("beside", "code", "verdict"), [(None, 1, "STOP"), ("scratch", 3, "PARTIAL"),
                                                         ("dependent run", 3, "PARTIAL")])
def test_a_refused_scratch_exits_1_and_after_a_deletion_3(root: Path, atc_tmp: Path, beside: str | None, code: int,
                                                          verdict: str, capsys: pytest.CaptureFixture[str]) -> None:
    held = registered(atc_tmp, "ATC-0001-aaaaaaa", TASK)
    if beside == "scratch":
        registered(atc_tmp, "ATC-0001-bbbbbbb", TASK)
    elif beside:  # another task's run made on the refused scratch's export
        registered(atc_tmp, "ATC-0002-bbbbbbb", OTHER, tree=held / "tree")
    with refusing(held):
        assert run(root, atc_tmp, "clean", TASK, "--json") == code
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert (result["verdict"], result["refusal"]["reason"]) == (verdict, "ITEM_REFUSED")
    assert result["hint"] == "each REFUSED line names the scratch and why"
    json_fields.held("scratch clean", result)
    [refused] = [one for one in result["items"] if one["verdict"] == "REFUSED"]
    assert refused["path"] == str(held) and refused["detail"]
    assert sum(one["verdict"] == "DELETED" for one in result["items"]) == (0 if beside is None else 1)
    assert captured.err.startswith("STOP ITEM_REFUSED: 1 refused\nhint: ")
    assert held.is_dir() and [Path(row.scratch).name for row in scratch.registered(atc_tmp)] == [held.name]


def test_the_text_of_a_refused_clean_counts_the_deleted(root: Path, atc_tmp: Path,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    held = registered(atc_tmp, "ATC-0001-aaaaaaa", TASK)
    registered(atc_tmp, "ATC-0001-bbbbbbb", TASK)
    with refusing(held):
        assert run(root, atc_tmp, "clean", TASK) == 3
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"REFUSED {TASK}: 1 scratches deleted" and lines[1].startswith(f"  REFUSED {held} (")


def test_a_path_with_parentheses_keeps_its_reason_apart() -> None:
    path = os.path.join("C:", "a (b)", "ATC-0001")
    assert scratch_command.item(f"REFUSED {path} (held (now))", [path]) == {
        "verdict": "REFUSED", "path": path, "detail": "held (now)"}
    assert scratch_command.item(f"DELETED {path}", [path, path + "-x"])["path"] == path
    assert scratch_command.item("ANOMALY C:\\x", [path]) is None


def test_list_names_every_scratch_or_the_tasks_alone(root: Path, atc_tmp: Path,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    for name, task in (("ATC-0001-aaaaaaa", TASK), ("ATC-0002-bbbbbbb", OTHER)):
        registered(atc_tmp, name, task)
    leftover = atc_tmp / "candidates" / "abc"
    leftover.mkdir(parents=True)
    (atc_tmp / "candidates" / "abc.owner.json").write_text(json.dumps(
        {"pid": 0, "created": 1, "command": "atc integrate", "repo": "r", "task": TASK, "started_at": "x"}),
        encoding="utf-8")
    assert run(root, atc_tmp, "list") == 0
    listed = capsys.readouterr().out
    assert "ATC-0001-aaaaaaa" in listed and "ATC-0002-bbbbbbb" in listed and "candidates/abc" in listed
    assert run(root, atc_tmp, "list", TASK) == 0
    [line] = capsys.readouterr().out.splitlines()
    assert line.split() == ["ATC-0001-aaaaaaa", "tree", "0m", TASK]
    assert run(root, atc_tmp, "list", TASK, "--json") == 0
    [row] = json.loads(capsys.readouterr().out)["scratches"]
    assert (row["task_id"], row["size"]) == (TASK, 1) and Path(row["path"]).name == "ATC-0001-aaaaaaa"
    assert run(root, atc_tmp, "list", "--json") == 0
    assert len(json.loads(capsys.readouterr().out)["scratches"]) == 2


@pytest.mark.parametrize("argv", [[], ["clean"], ["clean", TASK, "extra"], ["list", TASK, "extra"]])
def test_a_wrong_form_is_a_usage_error(root: Path, atc_tmp: Path, argv: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(root, atc_tmp, *argv)
    assert stopped.value.code == 2


def test_a_listed_column_without_a_value_is_null(root: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    registered(atc_tmp, "ATC-0001-aaaaaaa", "")
    registered(atc_tmp, "ATC-0001-bbbbbbb", TASK)
    assert run(root, atc_tmp, "list", "--json") == 0
    rows = json.loads(capsys.readouterr().out)["scratches"]
    assert [row["task_id"] for row in rows] == [None, TASK]
    assert not [name for row in rows for name, value in row.items() if value == ""]
    assert run(root, atc_tmp, "list") == 0
    assert "None" not in capsys.readouterr().out
