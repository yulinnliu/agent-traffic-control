"""The tests of this adapter that a change can affect, and why each one runs.

Writers, reviewers and the integration verifier run this selection; the full
suite runs in a dispatched CI run (`README.md` § Selected tests). Paths are relative to the workspace
root. Selection is by test file and reads the static structure of the code:

- A Python module of `scripts/`, `src/atc_cli/` or `atc-testkit/src/` selects
  every test file that reaches it, through imports or by naming it in a string
  (a script's module name or file name), transitively. A test file is such a
  module too: it selects itself and the test files that import it.
- A test file that reads a directory or file of this checkout the graph cannot
  see (a glob, a copy, a script reading its own checkout) is declared in
  `[tool.atc-testkit.dependents]` of `pyproject.toml` and runs for a change a
  pattern of it names (docs/TESTKIT.md § Declared dependents).
- A guarded path (`GUARDED`: `shared/governance/`, `shared/skills/`, the
  rendered `.claude/skills/`, `.agents/skills/` and `.dsh/skills/`, and every
  Markdown file outside `shared/` and outside a `.venv` environment) selects
  its declared readers. Markdown there selects them only, never through names,
  and so does a directory; a file of another kind adds the test files whose
  reach names its file name. With no test file, Markdown selects nothing and
  another file the full suite.
- A module name a file declares in `DATA_NAMES` is data that file never runs:
  naming it in a string adds no edge; importing it still does.
- An import inside a function counts like one at load time: it reaches for the
  test files that reach its module, and nothing more.
- `conftest.py`, the pytest plugin and everything they import, at load time or
  inside a function, transitively (the reader guard `tests/root_reads.py` and
  this script among them), `pyproject.toml`, `uv.lock` and the unmarked
  baseline select the full suite. A fixture of `conftest.py` that patches a
  module every test does not reach imports nothing: it patches the module only
  when a test file has loaded it.
- A path under `shared/<area>/` selects the test files whose reach names
  `<area>` or `shared/<area>`; a task record under `.atc/tasks/` selects the
  test files that themselves name `.atc/tasks`; another path selects the test
  files whose reach names its file name.
- A path no rule maps selects the full suite: a module no test reaches, a
  removed module, a removed test file another module still names, a `shared/`
  area no test reads, task records when no test names `.atc/tasks`, and a
  non-Markdown file no test names. Markdown no test names selects nothing.

Usage, from `adapters/python`::

    uv run --locked python scripts/select_tests.py                  # this checkout against main
    uv run --locked python scripts/select_tests.py --base REF       # against another base
    uv run --locked python scripts/select_tests.py --paths A B ...  # explain given paths
    uv run --locked python scripts/select_tests.py --run [-- PYTEST ARGS]
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath

from atc_testkit import dependents
from atc_testkit.selection import Selection, string_literals

ADAPTER_DIR = Path(__file__).resolve().parents[1]
WORKSPACE = ADAPTER_DIR.parents[1]
ADAPTER = "adapters/python"
TESTS = f"{ADAPTER}/tests"
CONFTEST = f"{TESTS}/conftest.py"
PLUGIN_MODULE = "atc_testkit.plugin"
SELF_TEST = "test_select_tests.py"
STAGE_RUNNER = (sys.executable, "-m", "atc_testkit.ci", "--stages")
# Files that name other modules as data, not as inputs: only their imports are edges.
IMPORTS_ONLY = frozenset({"select_tests.py", SELF_TEST})
# Module names a file writes in strings as data it never runs, per file: no edge, unless the file imports the name.
# `shell_words.py` maps `python -m atc_cli` to the `atc` command it classifies.
DATA_NAMES = {"shell_words.py": frozenset({"atc_cli"})}
FULL_FILES = frozenset({
    CONFTEST,
    f"{ADAPTER}/pyproject.toml",
    f"{ADAPTER}/uv.lock",
    f"{ADAPTER}/atc-testkit/pyproject.toml",
    f"{TESTS}/unmarked_baseline.txt",
})
# Source roots and the package each holds; a top-level file of either `scripts/` is its own module.
SOURCE_ROOTS = {
    f"{ADAPTER}/scripts": None,
    f"{ADAPTER}/src/atc_cli/scripts": None,
    f"{ADAPTER}/src/atc_cli": "atc_cli",
    f"{ADAPTER}/atc-testkit/src/atc_testkit": "atc_testkit",
}
SHARED = "shared"
TASK_RECORDS = ".atc/tasks"
SCRIPTS = f"{ADAPTER}/scripts"
# The root's own guidance, skills and rendered copies, and Markdown outside `shared/`: only their
# declared readers select for them. Markdown under another `shared/<area>/` keeps its area's rule.
TOP_MARKDOWN = "*.md"  # every Markdown file at the workspace root
MARKDOWN = "**/*.md"  # every Markdown file outside `shared/` and outside a `.venv` environment
GUARDED = (
    "shared/governance", "shared/skills", ".claude/skills", ".agents/skills", ".dsh/skills", MARKDOWN,
)
# What `scripts/link-skills.sh` and `check-skills.sh` read of their own checkout.
SCRIPT_READS = (
    "shared/governance", "shared/skills", ".claude/skills", ".agents/skills", ".dsh/skills", TOP_MARKDOWN,
    "shared/templates",
)
def directory_readers(workspace: Path = WORKSPACE) -> dict[str, tuple[str, ...]]:
    """The test files and directories `[tool.atc-testkit.dependents]` declares, relative to ``workspace``, each with
    the patterns of what it reads; `tests/root_reads.py` fails a session whose test files read a guarded path
    undeclared."""
    declared = dependents.load(workspace / ADAPTER, workspace)
    return {f"{ADAPTER}/{test}": patterns for test, patterns in declared.entries.items()}


def covers(entry: str, path: str) -> bool:
    """Whether ``path`` is the declared ``entry`` or lies below it, whatever its separators and case.

    ``TOP_MARKDOWN`` covers itself and every Markdown file at the workspace root; ``MARKDOWN`` covers
    itself and every Markdown file outside ``shared/`` and outside a ``.venv`` environment.
    """
    entry = entry.replace("\\", "/").rstrip("/").casefold()
    path = path.replace("\\", "/").rstrip("/").casefold()
    if entry == TOP_MARKDOWN:
        return path == entry or ("/" not in path and path.endswith(".md"))
    if entry == MARKDOWN:
        parts = path.split("/")
        return path == entry or (path.endswith(".md") and parts[0] != SHARED and ".venv" not in parts)
    return path == entry or path.startswith(f"{entry}/")


@dataclass
class Module:
    name: str
    path: str
    package: str | None
    imports: set[str] = field(default_factory=set)
    literals: list[str] = field(default_factory=list)

    @cached_property
    def text(self) -> str:
        return "\n".join(self.literals)

    @cached_property
    def reads_literals(self) -> bool:
        return PurePosixPath(self.path).name not in IMPORTS_ONLY


def module_name(path: str) -> tuple[str, str | None] | None:
    """The importable name and package of a source file, or None outside the source roots."""
    pure = PurePosixPath(path)
    if pure.suffix != ".py":
        return None
    if str(pure.parent) == TESTS:
        return (pure.stem, None) if pure.name != "conftest.py" else ("conftest", None)
    for root, package in SOURCE_ROOTS.items():
        if str(pure.parent) != root:
            continue
        if package is None:
            return pure.stem, None
        return (package if pure.stem == "__init__" else f"{package}.{pure.stem}"), package
    return None


def _resolve(node: ast.ImportFrom, package: str | None) -> str:
    if node.level and package:
        return package if not node.module else f"{package}.{node.module}"
    return node.module or ""


def parse(path: Path, name: str, rel: str, package: str | None) -> Module:
    """A source file's imports, wherever they stand, and its string literals."""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    module = Module(name, rel, package, literals=string_literals(source).split("\n"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = _resolve(node, package)
            names = {base, *(f"{base}.{alias.name}" for alias in node.names)}
        else:
            continue
        module.imports |= names
    return module


class Graph:
    """The adapter's modules and test files with the edges between them."""

    def __init__(self, workspace: Path = WORKSPACE):
        self.workspace = workspace
        self.modules: dict[str, Module] = {}
        for rel_dir in (TESTS, *SOURCE_ROOTS):
            for file in sorted((workspace / rel_dir).glob("*.py")):
                rel = f"{rel_dir}/{file.name}"
                name, package = module_name(rel)
                self.modules[name] = parse(file, name, rel, package)
        self.by_path = {m.path: m for m in self.modules.values()}
        self._reach_literals: dict[str, tuple[set[str], str]] = {}
        self.tests = tuple(sorted(m.path for m in self.modules.values()
                                  if m.path.startswith(f"{TESTS}/test_")))
        self.edges = {name: self._edges(module) for name, module in self.modules.items()}
        self.load_set = self._load_set()
        self.reach = {test: self._closure(self.by_path[test].name) for test in self.tests}
        self.readers: dict[str, tuple[str, ...]] = {}
        undeclared = []
        for key, patterns in directory_readers(workspace).items():
            covered = [test for test in self.tests if test == key or test.startswith(f"{key}/")]
            undeclared += [] if covered else [key]
            for test in covered:
                self.readers[test] = (*self.readers.get(test, ()), *patterns)
        if undeclared:
            raise ValueError(f"declared directory readers are not test files: {sorted(undeclared)}")

    def _edges(self, module: Module) -> set[str]:
        imported = {name for name in module.imports if name in self.modules}
        if PurePosixPath(module.path).name in IMPORTS_ONLY:
            return imported - {module.name}
        found = set(imported)
        literals = set(module.literals)
        text = "\n".join(module.literals)
        for other in self.modules.values():
            if other is module or other.name == "conftest":
                continue
            if other.name in literals:
                found.add(other.name)
            elif other.package is None and PurePosixPath(other.path).name in text:
                found.add(other.name)
            elif other.package is not None and other.package == module.package \
                    and other.name.rsplit(".", 1)[-1] in literals:
                found.add(other.name)
        data = DATA_NAMES.get(PurePosixPath(module.path).name, frozenset())
        return (found - data | imported) - {module.name}

    def _closure(self, start: str) -> set[str]:
        return self._closure_over((start,), self.edges.__getitem__)

    def _load_set(self) -> set[str]:
        """Modules code of every test session can run: conftest and the plugin with every import of theirs and of
        what they import, top-level or inside a function, transitively."""
        return self._closure_over(("conftest", PLUGIN_MODULE),
                                  lambda name: {n for n in self.modules[name].imports if n in self.modules})

    def _closure_over(self, roots: Iterable[str], step) -> set[str]:
        seen, stack = set(roots), list(roots)
        while stack:
            for name in step(stack.pop()) - seen:
                seen.add(name)
                stack.append(name)
        return seen

    def importers(self, name: str) -> set[str]:
        """Modules that import ``name`` or name its file in a string, whether or not it still exists."""
        return {other.name for other in self.modules.values()
                if other.reads_literals
                and (any(i == name or i.startswith(f"{name}.") for i in other.imports)
                     or f"{name}.py" in other.text)}

    def literals_of(self, test: str) -> tuple[set[str], str]:
        if test not in self._reach_literals:
            names = [name for name in self.reach[test] if self.modules[name].reads_literals]
            self._reach_literals[test] = (
                {lit for name in names for lit in self.modules[name].literals},
                "\n".join(lit for name in names for lit in self.modules[name].literals))
        return self._reach_literals[test]

    def naming(self, needles: Iterable[str], exact: Iterable[str] = ()) -> set[str]:
        """Test files whose reach names one of ``needles`` in a string, or equals one of ``exact``."""
        needles, exact = tuple(needles), set(exact)
        found = set()
        for test in self.tests:
            literals, text = self.literals_of(test)
            if literals & exact or any(n in text for n in needles):
                found.add(test)
        return found


class TestSelection(Selection):
    """The shared selection result, keyed by test file, remembering why each test file runs."""

    def __init__(self, tests: tuple[str, ...]):
        super().__init__(test_order=tests)
        self.causes: dict[str, list[str]] = {}

    def add(self, path: str, dirs: Iterable[str], why: str) -> None:
        dirs = set(dirs)
        super().add(path, dirs, why)
        for test in dirs:
            self.causes.setdefault(test, []).append(path)


def classify(path: str, selection: TestSelection, graph: Graph) -> None:
    """Add ``path``'s test impact to ``selection``."""
    pure = PurePosixPath(path)
    if path in FULL_FILES:
        selection.widen(path, "collection, dependency or marker input of every test")
        return
    readers = {test for test, patterns in graph.readers.items() if any(dependents.matches(p, path) for p in patterns)}
    if any(covers(entry, path) for entry in GUARDED):
        if pure.suffix.lower() != ".md" and not path.endswith("/") and not (graph.workspace / path).is_dir():
            readers |= graph.naming((pure.name,))
        if readers:
            selection.add(path, readers, "declared readers in this checkout")
        elif pure.suffix.lower() == ".md":
            selection.add(path, (), "Markdown no declared test reads")
        else:
            selection.widen(path, "guarded path no declared test reads")
        return
    if readers:
        selection.add(path, readers, "declared reader of its whole directory")
    if str(pure.parent) == TESTS and pure.name.startswith("test_") and pure.suffix == ".py":
        if path in graph.tests:
            reached = {test for test in graph.tests if pure.stem in graph.reach[test]}
            selection.add(path, reached, "the test file and the test files that reach it")
        elif graph.importers(pure.stem):
            selection.widen(path, "removed test file that another module still names")
        else:
            selection.add(path, (), "removed test file")
        return
    named = module_name(path)
    if named is not None:
        name = named[0]
        if name not in graph.modules:
            selection.widen(path, "removed module")
        elif name in graph.load_set:
            selection.widen(path, "loaded by conftest.py or the pytest plugin in every test")
        else:
            reached = {test for test in graph.tests if name in graph.reach[test]}
            if reached:
                selection.add(path, reached, f"test files that reach {name}")
            else:
                selection.widen(path, f"no test file reaches {name}")
        return
    if pure.parts[0] == SHARED and len(pure.parts) >= 3:
        area = pure.parts[1]
        readers = graph.naming((f"{SHARED}/{area}",), exact=(area,))
        if readers:
            selection.add(path, readers, f"test files that read {SHARED}/{area}")
        else:
            selection.widen(path, f"no test file reads {SHARED}/{area}")
        return
    if path.startswith(f"{TASK_RECORDS}/"):
        readers = {test for test in graph.tests if PurePosixPath(test).name not in IMPORTS_ONLY
                   and any(TASK_RECORDS in lit for lit in graph.by_path[test].literals)}
        if readers:
            selection.add(path, readers, f"test files that name {TASK_RECORDS}")
        else:
            selection.widen(path, f"no test file names {TASK_RECORDS}")
        return
    readers = graph.naming((pure.name,))
    if readers:
        selection.add(path, readers, f"test files that name {pure.name}")
    elif pure.suffix.lower() == ".md":
        selection.add(path, (), "Markdown no test file names")
    else:
        selection.widen(path, "no selection rule")


def select(paths: Iterable[str], graph: Graph | None = None) -> TestSelection:
    graph = graph or Graph()
    selection = TestSelection(graph.tests)
    for path in paths:
        classify(path.replace("\\", "/"), selection, graph)
    return selection


def changed_paths(base: str, workspace: Path = WORKSPACE) -> list[str]:
    """Paths changed from the merge base of ``base`` and HEAD to the working tree, untracked files included."""
    def git(*args: str) -> list[str]:
        out = subprocess.run(["git", "-C", str(workspace), *args], check=True, capture_output=True,
                             text=True, encoding="utf-8").stdout
        return [line for line in out.splitlines() if line]
    merge_base = git("merge-base", base, "HEAD")[0]
    return sorted(set(git("diff", "--name-only", "--no-renames", merge_base))
                  | set(git("ls-files", "--others", "--exclude-standard")))


def pytest_args(selection: TestSelection) -> list[str] | None:
    """Pytest paths relative to the adapter, [] for the full suite, None for no tests."""
    paths = selection.pytest_paths()
    if paths is None or paths == []:
        return paths
    return [path.removeprefix(f"{ADAPTER}/") for path in paths]


def describe(selection: TestSelection, explain: bool = False) -> str:
    """The count and one reason line per changed path; with ``explain``, each selected test file and its cause too."""
    args = pytest_args(selection)
    total = len(selection.test_order)
    if args is None:
        head = "no test file selected"
    elif args == []:
        head = f"full suite, {total} test files"
    else:
        head = f"{len(args)} of {total} test files"
    lines = [f"test selection: {head}"]
    if args and explain:
        lines.append("tests:")
        lines += [f"  {arg}  <- {', '.join(selection.causes[f'{ADAPTER}/{arg}'])}" for arg in args]
    lines.append("paths:")
    lines += [f"  {reason}" for reason in selection.reasons] or ["  (no changed path)"]
    return "\n".join(lines)


def direct(paths: Iterable[str], graph: Graph | None = None) -> list[str]:
    """The changed test files and the test files that import or name a changed module directly or through ``tests/``
    helper modules (not the closure), relative to the adapter: ``atc test ID``'s related subset, to which it adds
    the test files that import one of them."""
    graph = graph or Graph()
    helpers = {name for name, module in graph.modules.items()
               if module.path.startswith(f"{TESTS}/") and not PurePosixPath(module.path).name.startswith("test_")}
    reached = {test: graph._closure_over(graph.edges[graph.by_path[test].name] & helpers,
                                         lambda name: graph.edges[name] & helpers)
               for test in graph.tests}
    edges = {test: graph.edges[graph.by_path[test].name].union(*(graph.edges[name] for name in reached[test]))
             for test in graph.tests}
    chosen: set[str] = set()
    for path in (path.replace("\\", "/") for path in paths):
        if path in graph.tests:
            chosen.add(path)
            continue
        named = module_name(path)
        if named is not None and named[0] in graph.modules:
            chosen |= {test for test in graph.tests if named[0] in edges[test]}
    return sorted(test.removeprefix(f"{ADAPTER}/") for test in chosen)


def selected_files(selection: TestSelection) -> list[str]:
    """Every test file to run, relative to the adapter: the whole suite spelled out, ``[]`` for none."""
    args = pytest_args(selection)
    if args is None:
        return []
    return args or [order.removeprefix(f"{ADAPTER}/") for order in selection.test_order]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    extra: list[str] = []
    if "--" in argv:
        at = argv.index("--")
        argv, extra = argv[:at], argv[at + 1:]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--base", default="main", help="compare HEAD and the working tree with this base (default main)")
    source.add_argument("--paths", nargs="+", help="select for these workspace-relative paths instead")
    parser.add_argument("--run", action="store_true",
                        help="run the testkit's stages on the selection; arguments after -- go to pytest")
    parser.add_argument("--workers", help="worker count for --run, checked by the stage runner")
    parser.add_argument("--direct", action="store_true",
                        help="print as a JSON array only the changed test files and the test files that import a "
                             "changed module directly or through a test helper module")
    shown = parser.add_mutually_exclusive_group()
    shown.add_argument("--explain", action="store_true", help="also list each selected test file with its cause")
    shown.add_argument("--json", action="store_true",
                       help="print only the test files to run, relative to adapters/python, as a JSON array")
    args = parser.parse_args(argv)
    if args.json and (args.run or extra):
        parser.error("--json prints the selection; it takes no --run and no pytest arguments")
    paths = args.paths if args.paths else changed_paths(args.base)
    if args.direct:
        print(json.dumps(direct(paths)), flush=True)
        return 0
    selection = select(paths)
    if args.json:
        print(json.dumps(selected_files(selection)), flush=True)
        return 0
    print(describe(selection, args.explain), flush=True)
    if not args.run:
        return 0
    targets = pytest_args(selection)
    if targets is None:
        return 0
    workers = [] if args.workers is None else ["--workers", args.workers]
    return subprocess.run([*STAGE_RUNNER, *workers, *targets, *extra], cwd=ADAPTER_DIR).returncode


if __name__ == "__main__":
    sys.exit(main())
