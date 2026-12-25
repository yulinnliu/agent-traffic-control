"""The `--json` fields the promise of `atc` covers (shared/conformance/CLI.md § JSON fields), read from their table, and
the check that a printed result has them. A test calls it as `json_fields.held("<row>", result)`."""
from __future__ import annotations

import functools
from pathlib import Path
import re

CONTRACT = Path(__file__).resolve().parents[3] / "shared/conformance/CLI.md"
# A row that applies to one element of its list: `push`, a refused repository.
ONE_OF = re.compile(r", an? .*\b(repository|checkout)\b")


def rows(which: int) -> list[list[str]]:
    """The cells of the section's first (0) or second (1) table, without its header."""
    section = CONTRACT.read_text(encoding="utf-8").split("\n## JSON fields\n")[1].split("\n## ")[0]
    tables = [part.splitlines() for part in section.split("\n\n") if part.startswith("| ")]
    return [[cell.strip() for cell in line.strip("|").split(" | ")] for line in tables[which][2:]]


@functools.cache
def table() -> dict[str, list[str]]:
    """The first table: each result, backticks taken off, with its fields."""
    return {result.replace("`", ""): re.findall(r"`([^`]+)`", fields) for result, fields in rows(0)}


def _has(value: object, parts: list[str]) -> bool:
    if not parts:
        return True
    name = parts[0].removesuffix("[]")
    if not isinstance(value, dict) or name not in value:
        return False
    if name == parts[0]:
        return _has(value[name], parts[1:])
    return isinstance(value[name], list) and bool(value[name]) and all(_has(one, parts[1:]) for one in value[name])


def missing(fields: list[str], printed: dict, one_of: bool = False) -> list[str]:
    """The paths of ``fields`` that ``printed`` lacks. A list must hold an element, and each element the rest of the
    path; with ``one_of`` one element of the outer list is enough, when it has the rest of every path."""
    if not one_of:
        return [field for field in fields if not _has(printed, field.split("."))]
    [outer] = {field.split(".")[0] for field in fields}
    found = printed.get(outer.removesuffix("[]"))
    lacks = [[field for field in fields if not _has(one, field.split(".")[1:])]
             for one in (found if isinstance(found, list) else [])]
    return min(lacks, key=len, default=fields)


def held(result: str, printed: dict) -> None:
    """Fail unless ``printed`` has every field the row ``result`` lists, naming the row and the fields."""
    assert result in table(), f"CLI.md § JSON fields has no row {result!r}"
    lacks = missing(table()[result], printed, one_of=ONE_OF.search(result) is not None)
    assert not lacks, f"{result}: no {', '.join(lacks)} in {printed}"
