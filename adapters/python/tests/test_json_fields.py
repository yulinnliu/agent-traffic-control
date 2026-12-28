"""The table of promised `--json` fields (shared/conformance/CLI.md § JSON fields): every command has a row, every row is
held against its command's output by a test, and `json_fields.missing` finds what is gone."""
from __future__ import annotations

import ast
from pathlib import Path
import re

import pytest

import json_fields
from test_cli_conventions import LEAVES, without_json

pytestmark = pytest.mark.unit
TESTS = Path(__file__).resolve().parent


def collected(directory: Path) -> set[str]:
    """The rows the tests of ``directory`` hold, this file's own left out."""
    found: set[str] = set()
    for path in sorted(directory.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            where = f"{path.name}:{getattr(node, 'lineno', 0)}"
            assert not (isinstance(node, ast.ImportFrom) and node.module == "json_fields"), (
                f"{where}: write import json_fields, whose held calls are counted")
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "held"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "json_fields"):
                continue
            row = node.args[0] if node.args else None
            assert isinstance(row, ast.Constant) and isinstance(row.value, str), (
                f"{where}: name the row as a string literal")
            found.add(row.value)
    return found


def test_every_command_has_a_row() -> None:
    listed = without_json()
    commands = {" ".join(name) for name in LEAVES if name not in listed} | {
        " ".join((*name, form)) for name, forms in listed.items() for form in forms}

    def named(cell: str) -> set[str]:
        """The commands a cell of the first column names, without an option that is not part of the form."""
        words = set(re.findall(r"`([^`]+)`", cell.split(", refused with ")[0].split(", without ")[0]))
        return {next((c for c in sorted(commands, key=len, reverse=True) if word == c or word.startswith(f"{c} ")), word)
                for word in words - {"RECOVERED"}}
    promised = set().union(*(named(cells[0]) for cells in json_fields.rows(0)))
    left_out = set().union(*(named(cells[0]) for cells in json_fields.rows(1)))
    assert promised == commands - {"test --timings", "host"}
    assert {"test --timings", "host"} <= left_out and left_out <= commands


def test_every_row_is_held() -> None:
    assert collected(TESTS) == set(json_fields.table())


def test_a_row_named_here_alone_is_not_held(tmp_path: Path) -> None:
    (tmp_path / Path(__file__).name).write_text('json_fields.held("doctor", {})\n', encoding="utf-8")
    assert collected(tmp_path) == set()
    other = tmp_path / "test_other.py"
    other.write_text('held(1)\njson_fields.held("guard", {})\n', encoding="utf-8")
    assert collected(tmp_path) == {"guard"}
    other.write_text("\njson_fields.held(row, {})\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="test_other.py:2: name the row"):
        collected(tmp_path)
    other.write_text("from json_fields import held\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="test_other.py:1: write import json_fields"):
        collected(tmp_path)


FIELDS = ["a", "b.c", "d[].e", "f[].g[].h"]
PRINTED = {"a": 1, "b": {"c": 1}, "d": [{"e": 1}, {"e": 1}], "f": [{"g": [{"h": 1}]}]}


@pytest.mark.parametrize(("change", "lacks"), [
    ({}, []),
    ({"z": 1, "b": {"c": 1, "z": 1}, "d": [{"e": 1, "z": 1}]}, []),
    ({"a": None, "b": {"c": None}, "d": [{"e": None}], "f": [{"g": [{"h": None}]}]}, []),
    ({"b": {"renamed": 1}}, ["b.c"]),
    ({"b": None}, ["b.c"]),
    ({"d": [{"e": 1}, {"renamed": 1}]}, ["d[].e"]),
    ({"d": []}, ["d[].e"]),
    ({"d": None}, ["d[].e"]),
    ({"f": [{"g": [{"h": 1}, {}]}]}, ["f[].g[].h"]),
    ({"f": [{"g": []}]}, ["f[].g[].h"]),
], ids=["same", "added", "null", "nested renamed", "parent null", "one element renamed", "empty list", "list null",
        "inner element", "inner empty"])
def test_a_renamed_or_removed_field_is_missing_and_an_added_one_is_not(change: dict, lacks: list[str]) -> None:
    assert json_fields.missing(FIELDS, {**PRINTED, **change}) == lacks


def test_a_removed_key_is_missing() -> None:
    assert json_fields.missing(FIELDS, {key: value for key, value in PRINTED.items() if key != "a"}) == ["a"]


@pytest.mark.parametrize(("found", "lacks"), [
    ([{}, {"x": 1, "y": None}], []),
    ([{"x": 1}, {"y": 1}], ["r[].y"]),
    ([], ["r[].x", "r[].y"]),
    (None, ["r[].x", "r[].y"]),
], ids=["one has both", "none has both", "empty", "null"])
def test_one_element_must_have_every_field_of_a_row_about_one(found: object, lacks: list[str]) -> None:
    assert json_fields.missing(["r[].x", "r[].y"], {"r": found}, one_of=True) == lacks


def test_held_names_the_row_and_the_field() -> None:
    row, fields = next(iter(json_fields.table().items()))
    with pytest.raises(AssertionError, match=f"{row}: no {fields[0]}, "):
        json_fields.held(row, {})
    with pytest.raises(AssertionError, match="has no row 'no such row'"):
        json_fields.held("no such row", {})
    assert [name for name in json_fields.table() if json_fields.ONE_OF.search(name)] == [
        "push, a refused or skipped repository", "sync, a checkout with changes", "sync, a committed checkout",
        "sync, a stopped checkout", "sync, an absent checkout"]
