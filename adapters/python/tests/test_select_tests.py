"""`scripts/select_tests.py`: this adapter's test selection, read from this checkout's code."""
from __future__ import annotations

import ast
import json
import re

import pytest

import select_tests
from selector_graph import small_graph

pytestmark = pytest.mark.integration

ADAPTER = "adapters/python"


@pytest.fixture(scope="module")
def graph() -> select_tests.Graph:
    return select_tests.Graph()


def chosen(graph: select_tests.Graph, *paths: str) -> list[str] | None:
    return select_tests.pytest_args(select_tests.select(paths, graph))


def test_a_script_selects_its_own_tests(graph):
    assert chosen(graph, f"{ADAPTER}/scripts/build_testkit_release.py") == [
        "tests/test_select_tests.py", "tests/test_testkit_release.py"]


def test_a_script_selects_the_tests_that_reach_it_through_another_module(graph):
    selected = chosen(graph, f"{ADAPTER}/src/atc_cli/scripts/git_preflight.py")
    assert {"tests/test_git_preflight.py", "tests/test_managed_worktree.py", "tests/test_git_integrate.py"} <= set(selected)
    assert "tests/test_testkit_release.py" not in selected


def test_a_testkit_module_selects_the_tests_that_reach_it(graph):
    selected = chosen(graph, f"{ADAPTER}/atc-testkit/src/atc_testkit/verifier.py")
    assert {"tests/test_integration_verify.py", "tests/test_testkit_gate.py", "tests/test_testkit_verifier.py"} <= set(selected)
    assert "tests/test_pretooluse_hook.py" not in selected


def test_a_testkit_module_selects_the_tests_that_scan_the_whole_package(graph):
    selected = chosen(graph, f"{ADAPTER}/atc-testkit/src/atc_testkit/gate.py")
    assert {"tests/test_testkit_tmp.py", "tests/test_testkit_release.py"} <= set(selected)


def test_a_declared_reader_must_be_a_test_file(monkeypatch):
    monkeypatch.setattr(select_tests, "directory_readers",
                        lambda workspace: {f"{ADAPTER}/tests/test_missing.py": (select_tests.SCRIPTS,)})
    with pytest.raises(ValueError, match="test_missing.py"):
        select_tests.Graph()


def test_the_declared_readers_are_the_pyproject_dependents_table(graph):
    assert graph.readers[f"{ADAPTER}/tests/test_integration_verify.py"] == ("AGENTS.md",)
    assert "*.md" in graph.readers[f"{ADAPTER}/tests/test_shell_install.py"]


def test_a_test_file_selects_itself_and_the_test_files_that_import_it(graph):
    assert chosen(graph, f"{ADAPTER}/tests/test_tooling.py") == [
        "tests/test_bootstrap.py", "tests/test_cli_conventions.py", "tests/test_host_command.py",
        "tests/test_integration_verify.py", "tests/test_json_fields.py", "tests/test_manifest_content.py",
        "tests/test_run_command.py", "tests/test_select_tests.py", "tests/test_shell_install.py", "tests/test_sync_commit.py", "tests/test_sync_prune.py", "tests/test_tooling.py",
        "tests/test_verification_start.py"]
    assert "tests/test_integrate_moving_main.py" in chosen(graph, f"{ADAPTER}/tests/test_git_integrate.py")


def test_a_removed_test_file_selects_nothing_unless_another_module_imports_it(graph):
    assert chosen(graph, f"{ADAPTER}/tests/test_gone.py") == ["tests/test_json_fields.py", "tests/test_select_tests.py"]
    graph.modules["test_tooling_helpers_user"] = select_tests.Module(
        "test_tooling_helpers_user", f"{ADAPTER}/tests/test_tooling_helpers_user.py", None, imports={"test_gone"})
    try:
        assert chosen(graph, f"{ADAPTER}/tests/test_gone.py") == []
    finally:
        del graph.modules["test_tooling_helpers_user"]


def test_the_selector_and_its_guard_select_the_full_suite(graph):
    """`conftest.py` loads the reader guard, which imports the selector and its testkit modules."""
    for path in (f"{ADAPTER}/scripts/select_tests.py", f"{ADAPTER}/tests/root_reads.py",
                 f"{ADAPTER}/atc-testkit/src/atc_testkit/selection.py", f"{ADAPTER}/atc-testkit/src/atc_testkit/git.py"):
        assert chosen(graph, path) == [], path


def test_an_import_inside_a_function_reaches_for_the_tests_that_reach_its_module(tmp_path, monkeypatch):
    graph = small_graph(tmp_path, monkeypatch, {
        "tests/conftest.py": "", "scripts/caller.py": "def run():\n    import callee\n", "scripts/callee.py": "",
        "tests/test_caller.py": "import caller\n", "tests/test_other.py": "",
    })
    assert chosen(graph, f"{ADAPTER}/scripts/callee.py") == ["tests/test_caller.py"]


def test_what_conftest_or_a_module_it_loads_imports_inside_a_function_selects_the_full_suite(tmp_path, monkeypatch):
    graph = small_graph(tmp_path, monkeypatch, {
        "tests/conftest.py": "import loaded\n\ndef fixture():\n    import direct\n",
        "scripts/loaded.py": "def hook():\n    import deep\n", "scripts/direct.py": "", "scripts/deep.py": "",
        "tests/test_deep.py": "import deep\n", "tests/test_other.py": "",
    })
    for module in ("loaded", "direct", "deep"):
        assert chosen(graph, f"{ADAPTER}/scripts/{module}.py") == [], module


def test_a_conftest_patch_of_a_module_it_does_not_import_selects_the_tests_that_reach_it(tmp_path, monkeypatch):
    graph = small_graph(tmp_path, monkeypatch, {
        "tests/conftest.py": "import sys\n\ndef fixture():\n    module = sys.modules.get('patched')\n",
        "scripts/patched.py": "", "tests/test_patched.py": "import patched\n", "tests/test_other.py": "",
    })
    assert chosen(graph, f"{ADAPTER}/scripts/patched.py") == ["tests/test_patched.py"]


def test_a_name_a_file_declares_as_data_adds_no_edge_unless_the_file_imports_it(tmp_path, monkeypatch):
    monkeypatch.setattr(select_tests, "DATA_NAMES", {"table.py": frozenset({"target"}),
                                                     "loader.py": frozenset({"target"})})
    graph = small_graph(tmp_path, monkeypatch, {
        "tests/conftest.py": "", "scripts/target.py": "",
        "scripts/table.py": "TABLE = {'target': 'atc'}\n",
        "scripts/loader.py": "TABLE = {'target': 'atc'}\n\ndef run():\n    import target\n",
        "scripts/runner.py": "MODULE = 'target'\n",
        "tests/test_table.py": "import table\n", "tests/test_loader.py": "import loader\n",
        "tests/test_runner.py": "import runner\n",
    })
    assert chosen(graph, f"{ADAPTER}/scripts/target.py") == ["tests/test_loader.py", "tests/test_runner.py"]


LOADERS = frozenset({"import_module", "__import__", "run_module"})
MODULE_OPTION = re.compile(r"(?:^|\s)-m\s+([\w.]+)")


def loaded_names(source: str) -> set[str]:
    """Module names a source loads beyond its import statements: the first string argument of
    ``importlib.import_module``, ``__import__`` or ``runpy.run_module``, and the string after ``-m`` in an argv list
    or a command string."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str):
            function = node.func
            name = function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", "")
            if name in LOADERS:
                found.add(node.args[0].value)
        elif isinstance(node, (ast.List, ast.Tuple)):
            values = [e.value if isinstance(e, ast.Constant) else None for e in node.elts]
            found |= {after for before, after in zip(values, values[1:])
                      if before == "-m" and isinstance(after, str)}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found |= set(MODULE_OPTION.findall(node.value))
    return found


@pytest.mark.parametrize(("source", "loaded"), [
    ("import importlib\nimportlib.import_module('x.y')\n", {"x.y"}),
    ("from importlib import import_module\nimport_module('x')\n", {"x"}),
    ("__import__('x')\n", {"x"}), ("import runpy\nrunpy.run_module('x')\n", {"x"}),
    ("ARGV = [sys.executable, '-m', 'x', 'run']\n", {"x"}), ("COMMAND = 'python -m x.cli --help'\n", {"x.cli"}),
    ("TABLE = {'x': 'atc'}\nif words[0:1] == ['-m']:\n    pass\n", set()),
])
def test_a_load_beyond_an_import_statement_is_found(source, loaded):
    assert loaded_names(source) == loaded


def declared_loads(graph: select_tests.Graph) -> list[str]:
    """Each wrong `DATA_NAMES` declaration of ``graph``: a declaring file that is no module, or one that loads a name
    it declares, by an import statement, a dynamic import or a ``-m`` argument."""
    wrong = []
    for file, names in select_tests.DATA_NAMES.items():
        modules = [m for m in graph.modules.values() if m.path.rsplit("/", 1)[-1] == file]
        if not modules:
            wrong.append(f"{file} declares data names but is no module of the graph")
        for module in modules:
            loads = module.imports | loaded_names((graph.workspace / module.path).read_text(encoding="utf-8"))
            loaded = {name for name in names if any(i == name or i.startswith(f"{name}.") for i in loads)}
            if loaded:
                wrong.append(f"{module.path} loads {sorted(loaded)}, which DATA_NAMES declares as data")
    return wrong


def test_a_declaration_whose_file_loads_the_name_or_is_no_module_is_wrong(tmp_path, monkeypatch):
    declared = frozenset({"target"})
    monkeypatch.setattr(select_tests, "DATA_NAMES", {
        "table.py": declared, "imported.py": declared, "dynamic.py": declared, "option.py": declared,
        "submodule.py": declared, "absent.py": declared})
    graph = small_graph(tmp_path, monkeypatch, {
        "tests/conftest.py": "", "scripts/target.py": "",
        "scripts/table.py": "TABLE = {'target': 'atc'}\n",
        "scripts/imported.py": "TABLE = {'target': 'atc'}\n\ndef run():\n    import target\n",
        "scripts/dynamic.py": "import importlib\nTABLE = {'target': 'atc'}\nimportlib.import_module('target')\n",
        "scripts/option.py": "ARGV = ['python', '-m', 'target']\n",
        "scripts/submodule.py": "COMMAND = 'python -m target.cli'\n",
    })
    assert declared_loads(graph) == [
        f"{ADAPTER}/scripts/imported.py loads ['target'], which DATA_NAMES declares as data",
        f"{ADAPTER}/scripts/dynamic.py loads ['target'], which DATA_NAMES declares as data",
        f"{ADAPTER}/scripts/option.py loads ['target'], which DATA_NAMES declares as data",
        f"{ADAPTER}/scripts/submodule.py loads ['target'], which DATA_NAMES declares as data",
        "absent.py declares data names but is no module of the graph"]


def test_a_declared_data_name_is_never_loaded_by_its_file(graph):
    """A file that starts to load a name it declares as data makes its declaration wrong: drop it from
    `DATA_NAMES`."""
    assert declared_loads(graph) == []


def test_the_hook_names_the_cli_as_data(graph, monkeypatch):
    """`shell_words.py` maps `python -m atc_cli` to `atc`: the tests that reach the hook reach the CLI only through
    what they import."""
    hook = next(m for m in graph.modules.values() if m.path.endswith("/shell_words.py"))
    assert "atc_cli" in hook.literals and "atc_cli" not in graph.edges[hook.name]
    monkeypatch.setattr(select_tests, "DATA_NAMES", {})
    assert len(chosen(graph, f"{ADAPTER}/src/atc_cli/__init__.py")) \
        < len(chosen(select_tests.Graph(), f"{ADAPTER}/src/atc_cli/__init__.py"))


def test_the_cli_selects_the_tests_that_reach_it_not_the_full_suite(graph):
    """`conftest.py` patches `atc_cli` only once a test file loaded it, so it loads `atc_cli` in no test."""
    selected = chosen(graph, f"{ADAPTER}/src/atc_cli/__init__.py")
    assert {"tests/test_atc_cli.py", "tests/test_git_integrate.py", "tests/test_build_checkout.py"} <= set(selected)
    assert len(selected) < len(graph.tests)


@pytest.mark.parametrize(("path", "readers"), [
    ("shared/governance/VERIFICATION.md", ["tests/test_shell_install.py"]),
    ("shared/skills/atc-review/SKILL.md", ["tests/test_reach_files.py", "tests/test_shell_install.py", "tests/test_tooling.py"]),
    (".claude/skills/atc-review/SKILL.md", ["tests/test_reach_files.py", "tests/test_shell_install.py"]),
    (".dsh/skills/atc-worktree/SKILL.md", ["tests/test_shell_install.py", "tests/test_tooling.py"]),
    ("AGENTS.md", ["tests/test_integration_verify.py", "tests/test_shell_install.py"]),
    ("CLAUDE.md", ["tests/test_shell_install.py"]),
    (r"shared\governance\CORE.md", ["tests/test_shell_install.py"]),
])
def test_a_guarded_path_selects_its_declared_readers_only(graph, path, readers):
    assert chosen(graph, path) == readers


def test_a_root_file_entry_selects_its_reader_and_nothing_beside_it(graph, monkeypatch):
    monkeypatch.setattr(graph, "readers", {f"{ADAPTER}/tests/test_integration_verify.py": ("AGENTS.md",)})
    assert chosen(graph, "AGENTS.md") == ["tests/test_integration_verify.py"]
    assert select_tests.covers("AGENTS.md", "AGENTS.md") and not select_tests.covers("AGENTS.md", "AGENTS.mdx")


@pytest.mark.parametrize(("path", "selected"), [
    ("shared/skills/atc-review/SKILL.md", True),
    (r"shared\skills\atc-review\SKILL.md", True),
    ("shared/skills/", True),
    ("Shared/Skills/atc-review/SKILL.md", False),
    ("shared/skillset/x.md", False),
])
def test_a_declared_pattern_matches_any_separator_in_its_own_case(graph, monkeypatch, path, selected):
    monkeypatch.setattr(graph, "readers", {f"{ADAPTER}/tests/test_tooling.py": ("shared/skills",)})
    assert ("tests/test_tooling.py" in (chosen(graph, path) or [])) is selected


def test_a_rename_selects_for_the_old_and_the_new_path(graph):
    assert chosen(graph, "shared/skills/atc-review/SKILL.md", "docs/NO_TEST_NAMES_THIS.md") == [
        "tests/test_reach_files.py", "tests/test_shell_install.py", "tests/test_tooling.py"]
    assert chosen(graph, "docs/NO_TEST_NAMES_THIS.md", "AGENTS.md") == [
        "tests/test_integration_verify.py", "tests/test_shell_install.py"]


def test_a_guarded_file_other_than_markdown_adds_the_tests_that_name_it(graph):
    named = graph.naming(("validate_workspace.py",))
    assert named
    assert set(chosen(graph, "shared/skills/demo/validate_workspace.py")) == {
        test.removeprefix(f"{ADAPTER}/") for test in named} | {
        "tests/test_reach_files.py", "tests/test_shell_install.py", "tests/test_tooling.py"}


def test_a_suffixless_guarded_file_adds_the_tests_that_name_it(graph):
    named = {test.removeprefix(f"{ADAPTER}/") for test in graph.naming(("pytest",))}
    assert named and set(chosen(graph, "shared/skills/demo/pytest")) == named | {
        "tests/test_reach_files.py", "tests/test_shell_install.py", "tests/test_tooling.py"}


@pytest.mark.parametrize(("path", "readers"), [
    ("README.md", ["tests/test_install_commands.py", "tests/test_shell_install.py"]),
    ("GLOSSARY.md", ["tests/test_shell_install.py"]),
    ("AGENTS.md", ["tests/test_integration_verify.py", "tests/test_shell_install.py"]),
])
def test_top_level_markdown_is_guarded(graph, path, readers):
    assert chosen(graph, path) == readers
    assert select_tests.covers(select_tests.TOP_MARKDOWN, path)
    assert not select_tests.covers(select_tests.TOP_MARKDOWN, f"docs/{path}")


@pytest.mark.parametrize(("path", "readers"), [
    (f"{ADAPTER}/README.md", ["tests/test_atc_cli.py", "tests/test_install_commands.py"]),
    ("docs/WORKFLOW.md", ["tests/test_install_commands.py"]),
    ("docs/LAYOUT.md", None),
    ("docs/TESTKIT.md", ["tests/test_minimal_project.py"]),
    (".out-of-scope/README.md", None),
    (f"{ADAPTER}/atc-testkit/README.md", ["tests/test_testkit_evidence.py", "tests/test_testkit_release.py"]),
])
def test_markdown_outside_shared_selects_its_declared_readers_only(graph, path, readers):
    assert chosen(graph, path) == readers


@pytest.mark.parametrize(("path", "covered"), [
    ("docs/x.md", True),
    ("Docs/Sub/X.MD", True),
    ("README.md", True),
    ("shared/templates/ATC_README.md", False),
    (f"{ADAPTER}/.venv/Lib/site-packages/pkg/README.md", False),
    ("docs/x.txt", False),
])
def test_the_markdown_entry_covers_markdown_outside_shared_and_environments(path, covered):
    assert select_tests.covers(select_tests.MARKDOWN, path) is covered


def test_markdown_under_a_shared_area_keeps_the_area_rule(graph):
    assert "tests/test_conformance.py" in chosen(graph, "shared/conformance/README.md")


def test_the_run_starts_no_stage_for_an_empty_selection_and_the_full_suite_for_a_widened_one(monkeypatch):
    started = []
    monkeypatch.setattr(select_tests.subprocess, "run",
                        lambda argv, cwd: started.append(argv) or select_tests.subprocess.CompletedProcess(argv, 0))
    runner = [select_tests.sys.executable, "-m", "atc_testkit.ci", "--stages"]
    assert select_tests.main(["--paths", "docs/NO_TEST_NAMES_THIS.md", "--run", "--", "-x"]) == 0
    assert started == []
    assert select_tests.main(["--paths", "somewhere/unknown.bin", "--run", "--", "-x"]) == 0
    assert started == [[*runner, "-x"]]
    started.clear()
    assert select_tests.main(["--paths", f"{select_tests.TESTS}/{select_tests.SELF_TEST}", "--run", "--workers", "16"]) == 0
    assert started == [[*runner, "--workers", "16", "tests/test_json_fields.py",
                        f"tests/{select_tests.SELF_TEST}"]]


@pytest.mark.parametrize(("path", "readers"), [
    ("shared/governance/", ["tests/test_shell_install.py"]),
    ("shared/governance", ["tests/test_shell_install.py"]),
    (".claude/skills/atc-review/", ["tests/test_reach_files.py", "tests/test_shell_install.py"]),
])
def test_a_guarded_directory_selects_its_declared_readers_only(graph, path, readers):
    assert chosen(graph, path) == readers


def test_a_guarded_path_no_declared_test_reads_selects_by_kind(graph, monkeypatch):
    monkeypatch.setattr(graph, "readers", {})
    assert chosen(graph, "shared/skills/atc-review/SKILL.md") is None
    assert chosen(graph, ".agents/skills/atc-review/no_test_names_this.py") == []


@pytest.mark.parametrize("path", [
    f"{ADAPTER}/tests/conftest.py",
    f"{ADAPTER}/pyproject.toml",
    f"{ADAPTER}/uv.lock",
    f"{ADAPTER}/atc-testkit/pyproject.toml",
    f"{ADAPTER}/tests/unmarked_baseline.txt",
    f"{ADAPTER}/atc-testkit/src/atc_testkit/plugin.py",
    f"{ADAPTER}/atc-testkit/src/atc_testkit/markers.py",
])
def test_a_full_trigger_selects_the_full_suite(graph, path):
    assert chosen(graph, path) == []
    assert chosen(graph, f"{ADAPTER}/scripts/build_testkit_release.py", path) == []


@pytest.mark.parametrize("path", [
    "somewhere/unknown.bin",
    f"{ADAPTER}/scripts/removed_script.py",
    "shared/unknown-area/file.txt",
])
def test_an_unmapped_path_falls_back_to_the_full_suite(graph, path):
    assert chosen(graph, path) == []


def test_shared_paths_select_the_tests_that_read_their_area(graph):
    selected = chosen(graph, "shared/conformance/generate-enforcement/example-policies/input/policies/hard-deny.yaml")
    assert {"tests/test_conformance.py", "tests/test_codex_rules.py", "tests/test_generate_enforcement.py"} <= set(selected)
    assert "tests/test_testkit_release.py" not in selected


@pytest.mark.parametrize("path", [
    ".atc/tasks/ATC-0004.yaml",
    r".atc\tasks\ATC-0004.yaml",
    ".atc/tasks/ATC-9999.yaml",
])
def test_a_task_record_selects_the_tests_that_name_the_record_directory(graph, path):
    selected = chosen(graph, path)
    assert {"tests/test_task_records.py", "tests/test_task_tests.py"} <= set(selected)
    assert "tests/test_testkit_verifier.py" in selected


def test_a_task_record_no_test_names_falls_back_to_the_full_suite(graph, monkeypatch):
    monkeypatch.setattr(select_tests, "TASK_RECORDS", ".atc/no-test-names-this")
    assert chosen(graph, ".atc/no-test-names-this/ATC-0004.yaml") == []


def test_markdown_no_test_names_selects_nothing(graph):
    assert chosen(graph, "docs/NO_TEST_NAMES_THIS.md") is None


def test_the_command_prints_a_summary_and_explains_on_request(capsys):
    paths = ["--paths", f"{ADAPTER}/scripts/build_testkit_release.py", "docs/NO_TEST_NAMES_THIS.md"]
    assert select_tests.main(paths) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("test selection: 2 of ")
    assert "tests:" not in out and not any("  <- " in line for line in out)
    assert "  docs/NO_TEST_NAMES_THIS.md: Markdown no declared test reads" in out
    assert select_tests.main([*paths, "--explain"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert f"  tests/test_testkit_release.py  <- {ADAPTER}/scripts/build_testkit_release.py" in out


def test_the_json_form_prints_the_files_to_run(capsys):
    guard = f"{ADAPTER}/scripts/build_testkit_release.py"
    assert select_tests.main(["--json", "--paths", guard]) == 0
    files = json.loads(capsys.readouterr().out)
    assert "tests/test_testkit_release.py" in files and all(not f.startswith(ADAPTER) for f in files)
    assert select_tests.main(["--json", "--paths", "docs/NO_TEST_NAMES_THIS.md"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert select_tests.main(["--json", "--paths", f"{ADAPTER}/tests/root_reads.py"]) == 0
    whole = json.loads(capsys.readouterr().out)
    assert len(whole) > 30 and "tests/test_select_tests.py" in whole
    for extra in (["--run"], ["--", "-x"], ["--explain"]):
        with pytest.raises(SystemExit) as stopped:
            select_tests.main(["--json", "--paths", guard, *extra])
        assert stopped.value.code == 2


@pytest.mark.integration
def test_the_declared_selector_prints_the_json_form():
    """`atc test run --select` runs the adapter's `[tool.atc-testkit]` selector with the tree's Python, in the tree."""
    import subprocess
    import sys
    import tomllib
    from pathlib import Path

    adapter = Path(select_tests.__file__).resolve().parents[1]
    selector = tomllib.loads((adapter / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["atc-testkit"]["selector"]
    done = subprocess.run([sys.executable, *selector, f"{ADAPTER}/scripts/build_testkit_release.py"], cwd=adapter,
                          capture_output=True, text=True, check=True)
    assert "tests/test_testkit_release.py" in json.loads(done.stdout)


def test_direct_is_the_changed_tests_and_the_tests_a_changed_module_reaches_through_helpers(graph, capsys):
    preflight = f"{ADAPTER}/src/atc_cli/scripts/git_preflight.py"
    assert "tests/test_git_preflight.py" in select_tests.direct([preflight], graph)
    assert set(select_tests.direct([preflight], graph)) < set(chosen(graph, preflight))
    assert select_tests.direct([f"{ADAPTER}/tests/test_tooling.py", "docs/NO_TEST_NAMES_THIS.md"], graph) == [
        "tests/test_tooling.py"]
    assert select_tests.main(["--json", "--paths", f"{ADAPTER}/scripts/build_testkit_release.py", "--direct"]) == 0
    assert json.loads(capsys.readouterr().out) == ["tests/test_testkit_release.py"]


def test_direct_follows_test_helper_modules_and_no_other_module(tmp_path, monkeypatch):
    graph = small_graph(tmp_path, monkeypatch, {
        "tests/conftest.py": "", "tests/aid.py": "import changed\n", "scripts/changed.py": "",
        "scripts/wrapper.py": "import changed\n", "tests/test_aid.py": "import aid\n",
        "tests/test_wrapper.py": "import wrapper\n",
    })
    assert select_tests.direct([f"{ADAPTER}/scripts/changed.py"], graph) == ["tests/test_aid.py"]


class _ReadCounter(list):
    reads = 0

    def __iter__(self):
        type(self).reads += 1
        return super().__iter__()


def test_a_second_lookup_reads_no_test_literals_again(tmp_path, monkeypatch):
    graph = small_graph(tmp_path, monkeypatch, {
        "tests/conftest.py": "", "tests/test_a.py": "import helper\nNAME = 'marker.txt'\n",
        "scripts/helper.py": "TEXT = 'other'\n"})
    for module in graph.modules.values():
        module.literals = _ReadCounter(module.literals)
    first = graph.naming(("marker.txt",))
    assert first and _ReadCounter.reads
    _ReadCounter.reads = 0
    assert graph.naming(("marker.txt",)) == first and graph.naming(("absent",)) == set()
    assert _ReadCounter.reads == 0
