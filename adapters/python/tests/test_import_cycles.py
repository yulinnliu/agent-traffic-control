"""`scripts/import_cycles.py`: no import cycle among the command modules."""
from __future__ import annotations

import pytest

import import_cycles
import select_tests
from selector_graph import small_graph

pytestmark = pytest.mark.unit

COMMANDS = "src/atc_cli/scripts"
CYCLE = {f"{COMMANDS}/a.py": "import b\n", f"{COMMANDS}/b.py": "def run():\n    import a\n"}
THREE = {f"{COMMANDS}/a.py": "import b\n", f"{COMMANDS}/b.py": "import c\n", f"{COMMANDS}/c.py": "import a\n"}
ONE_DIRECTION = {f"{COMMANDS}/a.py": "import b\n", f"{COMMANDS}/b.py": "",
                 "scripts/c.py": "import d\n", "scripts/d.py": "import c\n"}


def test_a_cycle_through_an_import_inside_a_function_is_named(tmp_path, monkeypatch):
    found = import_cycles.cycle(small_graph(tmp_path, monkeypatch, {"tests/conftest.py": "", **CYCLE}))
    assert found is not None and found[0] == found[-1] and set(found) == {"a", "b"}


def test_modules_in_one_direction_and_other_directories_pass(tmp_path, monkeypatch):
    assert import_cycles.cycle(small_graph(tmp_path, monkeypatch, {"tests/conftest.py": "", **ONE_DIRECTION})) is None


@pytest.mark.parametrize(("files", "code", "lines"), [
    (CYCLE, 1, {"CYCLE a -> b -> a\n", "CYCLE b -> a -> b\n"}),
    (THREE, 1, {"CYCLE a -> b -> c -> a\n", "CYCLE b -> c -> a -> b\n", "CYCLE c -> a -> b -> c\n"}),
    (ONE_DIRECTION, 0, {""}),
], ids=["cycle", "three modules", "one direction"])
def test_the_command_exits_one_and_prints_the_cycle(tmp_path, monkeypatch, capsys, files, code, lines):
    graph = small_graph(tmp_path, monkeypatch, {"tests/conftest.py": "", **files})
    monkeypatch.setattr(select_tests, "Graph", lambda: graph)
    assert import_cycles.main() == code
    assert capsys.readouterr().out in lines
