"""No import cycle among the `atc` command modules (`src/atc_cli/scripts/`), an import inside a function counted like
one at load time; run by the lint stage (`.pre-commit-config.yaml`). It reads import statements only, so it does not
see a module loaded by a name in a string, as `release_pin.PARSERS` does.

usage: import_cycles.py

Prints one cycle, `CYCLE a -> b -> a`, each module importing the next. Exit 0 none, 1 a cycle.
"""
from __future__ import annotations

import sys
from graphlib import CycleError, TopologicalSorter

import select_tests

DIRECTORY = f"{select_tests.ADAPTER}/src/atc_cli/scripts/"


def cycle(graph: select_tests.Graph) -> list[str] | None:
    """An import cycle among the modules of ``DIRECTORY``, its first module repeated last; None without one."""
    names = sorted(name for name, module in graph.modules.items() if module.path.startswith(DIRECTORY))
    try:
        TopologicalSorter({name: sorted(graph.modules[name].imports.intersection(names)) for name in names}).prepare()
    except CycleError as error:
        return list(reversed(error.args[1]))
    return None


def main() -> int:
    found = cycle(select_tests.Graph())
    if found is None:
        return 0
    print(f"CYCLE {' -> '.join(found)}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
