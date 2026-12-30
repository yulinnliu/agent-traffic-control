"""docs/TESTKIT.md § Input evidence: only a run in the environment the project's verifier prepares is recorded, and no
file with a skipped test."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv
import zipfile

import pytest

import verifier_twin
from atc_testkit import inputs, python_toolchain, testrun, verifier_environment
from atc_testkit.locations import Refusal
from atc_testkit.verifier_environment import PROJECT_ENVIRONMENT, Prepared

CLASSIFIED = (["docs/a.md"], ["uv.lock"])
BOTH = {"one": "1.0", "two": "2.0"}
TASK = "ATC-0044"
RUN = ("import sys\nfrom atc_testkit import testrun\nfrom atc_testkit.locations import Refusal\n"
       "try:\n    sys.exit(testrun.run(sys.argv[1:]))\n"
       "except Refusal as refusal:\n    print(f'{refusal.token} {refusal.detail}', file=sys.stderr)\n"
       "    sys.exit(refusal.code)\n")


def packages(environment: Path) -> Path:
    (found,) = [*environment.glob("Lib/site-packages"), *environment.glob("lib/python*/site-packages")]
    return found


def lay(environment: Path, distributions: Mapping[str, str], files: Mapping[str, str] | None = None) -> str:
    """A small environment with these distributions and ``files`` in its packages directory; its interpreter."""
    if not environment.exists():
        venv.EnvBuilder(with_pip=False).create(environment)
    for name, version in distributions.items():
        info = packages(environment) / f"{name}-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    for name, text in (files or {}).items():
        (packages(environment) / name).write_text(text, encoding="utf-8")
    return str(python_toolchain.environment_python(environment))


class Verifier:
    """A verifier argv: the environment it lays at ``UV_PROJECT_ENVIRONMENT``, and what it does without it."""

    def __init__(self, distributions: Mapping[str, str] = BOTH, files: Mapping[str, str] | None = None,
                 completes: Callable[[], object] = lambda: None) -> None:
        self.distributions, self.files, self.completes = distributions, files, completes
        self.calls: list[str | None] = []

    def __call__(self, environ: Mapping[str, str]) -> tuple[list[str], list[str]]:
        self.calls.append(environ.get(PROJECT_ENVIRONMENT))
        if self.calls[-1] is None:
            self.completes()
        else:
            lay(Path(self.calls[-1]), self.distributions, self.files)
        return CLASSIFIED


def prepare(tmp_path: Path, verifier: Callable, python: str) -> Prepared:
    tree, place = tmp_path / "tree", tmp_path / "place"
    tree.mkdir(exist_ok=True)
    place.mkdir(exist_ok=True)
    return verifier_environment.prepare(verifier, tree, place, python, {},
                                        testrun.pythonpath_directories(tree))


def unequal(first: str) -> Prepared:
    return Prepared(None, f"the run's environment is not the verifier's ({first}); prepare the .venv anew as "
                          "AGENTS.md says")


@pytest.mark.integration
def test_an_equal_environment_is_recorded(tmp_path: Path) -> None:
    verifier = Verifier()
    assert prepare(tmp_path, verifier, lay(tmp_path / "own", BOTH)) == Prepared(CLASSIFIED)
    assert verifier.calls == [str(tmp_path / "place" / "reference")], "an equal environment is not completed"
    assert list((tmp_path / "place").iterdir()) == []


@pytest.mark.integration
@pytest.mark.parametrize(("own", "files", "first"), [
    pytest.param({**BOTH, "three": "3.0"}, {}, "three 3.0 is not the verifier's", id="one-more"),
    pytest.param({"one": "1.0"}, {}, "two is missing", id="one-missing"),
    pytest.param({**BOTH, "two": "2.1"}, {}, "two 2.1 is not the verifier's", id="another-version"),
    pytest.param(BOTH, {"two-2.0.dist-info/direct_url.json": "{}"}, "two 2.0 is not the verifier's",
                 id="another-source"),
    pytest.param(BOTH, {"mine.pth": ""}, "mine.pth is not the verifier's", id="a-pth-by-hand"),
])
def test_a_difference_is_not_recorded(tmp_path: Path, own: dict[str, str], files: dict[str, str], first: str) -> None:
    verifier = Verifier()
    assert prepare(tmp_path, verifier, lay(tmp_path / "own", own, files)) == unequal(first)
    assert verifier.calls[1:] == [None] and list((tmp_path / "place").iterdir()) == []


LISTED = {"python": "3.13.14 (main, one)", "distributions": [["one", "1.0", ""]], "pth": [], "path": ["<env>/lib"]}


@pytest.mark.unit
@pytest.mark.parametrize(("change", "words"), [
    ({}, ""),
    ({"python": "3.13.15 (main, one)"}, "python 3.13.15, the verifier's 3.13.14"),
    ({"python": "3.13.14 (main, two)"}, "python 3.13.14 (main, two), the verifier's 3.13.14 (main, one)"),
    ({"path": ["<env>/lib", "C:/more"]}, "sys.path differs at C:/more"),
    ({"path": []}, "sys.path differs at <env>/lib"),
    ({"distributions": [["one", "1.0", ""], ["one", "1.0", ""]]}, "a distribution is installed more than once"),
    ({"python": "3.13.15 (x)", "distributions": [["two", "2", ""]]},
     "python 3.13.15, the verifier's 3.13.14, and 2 more"),
])
def test_a_difference_is_named(change: dict, words: str) -> None:
    assert verifier_environment.difference(LISTED, {**LISTED, **change}) == words


@pytest.mark.integration
def test_a_missing_package_is_completed_first(tmp_path: Path) -> None:
    own = tmp_path / "own"
    python = lay(own, {"one": "1.0"})
    verifier = Verifier(completes=lambda: lay(own, {"two": "2.0"}))
    assert prepare(tmp_path, verifier, python) == Prepared(CLASSIFIED)
    assert verifier.calls == [str(tmp_path / "place" / "reference"), None]


@pytest.mark.integration
def test_a_reference_left_behind_is_removed_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reference of a killed run held a package the verifier does not install; the run's environment has it."""
    python = lay(tmp_path / "own", {**BOTH, "three": "3.0"})
    left = tmp_path / "place" / "reference"
    lay(left, {"three": "3.0"})
    assert prepare(tmp_path, Verifier(), python) == unequal("three 3.0 is not the verifier's")
    lay(left, {})
    monkeypatch.setattr(verifier_environment.scratch, "remove_tree", lambda *_args, **_options: "in use")
    verifier = Verifier()
    assert prepare(tmp_path, verifier, python) == Prepared(
        None, f"the reference environment {left} of an earlier run cannot be removed")
    assert verifier.calls == []


@pytest.mark.integration
def test_an_argv_that_breaks_the_environment_stops(tmp_path: Path) -> None:
    own = tmp_path / "own"
    python = lay(own, {})
    with pytest.raises(Refusal) as refused:
        prepare(tmp_path, Verifier(completes=lambda: shutil.rmtree(own)), python)
    assert (refused.value.token, refused.value.code) == ("VENV_MISSING", 9)
    assert list((tmp_path / "place").iterdir()) == []


@pytest.mark.integration
@pytest.mark.parametrize(("module", "named"), [
    ("pkg/__init__.py", "pkg"), ("single.py", "single"), ("ns/mod.py", "ns"), ("ns/deep/mod.py", "ns")])
def test_a_module_that_needs_pythonpath_is_not_recorded(tmp_path: Path, module: str, named: str) -> None:
    """No module is imported: each one here raises."""
    source = tmp_path / "tree" / "src"
    (source / module).parent.mkdir(parents=True)
    (source / module).write_text("raise SystemExit(3)\n", encoding="utf-8")
    assert prepare(tmp_path, Verifier(), lay(tmp_path / "own", BOTH)) == Prepared(
        None, f"the run needs PYTHONPATH: {named} is not found at its own file without it")
    linked = {"tree.pth": f"{source}\n"}
    assert prepare(tmp_path, Verifier(files=linked), lay(tmp_path / "own", {}, linked)) == Prepared(CLASSIFIED)


@pytest.mark.integration
@pytest.mark.parametrize(("copied", "named"), [
    pytest.param(("pkg/__init__.py",), "pkg", id="a-package"),
    pytest.param(("ns/one.py",), "ns.late", id="in-a-namespace"),
])
def test_an_installed_copy_does_not_stand_for_the_source(tmp_path: Path, copied: tuple[str, ...], named: str) -> None:
    """The copy lies below the tree, in its own ``.venv``, and lacks a module the source has."""
    source, own = tmp_path / "tree" / "src", tmp_path / "tree" / ".venv"
    python = lay(own, {})
    for name in (*copied, f"{Path(copied[0]).parent}/late.py"):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text("", encoding="utf-8")

    def install(environment: Path) -> None:
        for name in copied:
            (packages(environment) / name).parent.mkdir(exist_ok=True)
            (packages(environment) / name).write_text("", encoding="utf-8")
    install(own)

    def verifier(environ: Mapping[str, str]) -> tuple[list[str], list[str]]:
        reference = Path(environ[PROJECT_ENVIRONMENT])
        lay(reference, {})
        install(reference)
        return CLASSIFIED
    assert prepare(tmp_path, verifier, python) == Prepared(
        None, f"the run needs PYTHONPATH: {named} is not found at its own file without it")


@pytest.mark.integration
def test_what_no_import_reaches_needs_no_pythonpath(tmp_path: Path) -> None:
    """A directory behind a module of its name, one without Python files and a name that is no identifier; a nested
    module that raises when imported is only located."""
    source = tmp_path / "tree" / "src"
    for name in ("one.py", "one/hidden.py", "pkg/__init__.py", "pkg/sub/deep/mod.py", "pkg/data/a.txt",
                 "pkg/a-script.py", "a-dir/mod.py"):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text("raise SystemExit(3)\n", encoding="utf-8")
    linked = {"tree.pth": f"{source}\n"}
    assert prepare(tmp_path, Verifier({}, linked), lay(tmp_path / "own", {}, linked)) == Prepared(CLASSIFIED)


def git(repo: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          check=True, capture_output=True, text=True, env=env).stdout.strip()


def repository(root: Path, files: Mapping[str, str], below: str = ".") -> Path:
    """A committed repository whose test tree ``below`` holds ``files``; the test tree."""
    tree = root / below
    base = {"conftest.py": 'pytest_plugins = ("atc_testkit.plugin",)\n', "pyproject.toml": "[tool.pytest.ini_options]\n"}
    for name, text in {**base, **files}.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return tree


def run(tmp_path: Path, tree: Path, argv: list[str]) -> tuple[int, str, list[str]]:
    """A run of every test: its exit code, its evidence line and the recorded files."""
    argv_file = tmp_path / "verify.json"
    argv_file.write_text(json.dumps(argv), encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "GIT_"))}
    done = subprocess.run([sys.executable, "-c", RUN, "--scratch", "ev", "--task", TASK, "--tree", str(tree),
                           "--python", sys.executable, "--verifier-argv", str(argv_file)], capture_output=True,
                          text=True, encoding="utf-8", stdin=subprocess.DEVNULL, env={**env, "PYTHONIOENCODING": "utf-8"})
    lines = [line for line in done.stdout.splitlines() if line.startswith(("EVIDENCE ", testrun.INPUTS_NOT_RECORDED))]
    assert len(lines) == 1, done.stdout + done.stderr
    records = inputs.store(inputs.common_directory(tree)).glob("*.json")
    return done.returncode, lines[0], sorted(json.loads(path.read_text(encoding="utf-8"))["identity"]["file"]
                                             for path in records)


PASSES = "import pytest\n\n\n@pytest.mark.unit\ndef test_one():\n    pass\n"
SKIPS = f"{PASSES}\n\n@pytest.mark.unit\n@pytest.mark.skip(reason='x')\ndef test_two():\n    pass\n"
SKIPPING = {
    "tests/test_mark.py": SKIPS,
    "tests/test_call.py": f"{PASSES}\n\n@pytest.mark.unit\ndef test_two():\n    pytest.skip('x')\n",
    "tests/helper.py": "import pytest\n\n\ndef needs():\n    pytest.skip('x')\n",
    "tests/test_helper.py": f"import helper\n{PASSES}\n\n@pytest.mark.unit\ndef test_two():\n    helper.needs()\n",
    "tests/lender.py": "import pytest\n\n\n@pytest.mark.unit\ndef test_two():\n    pytest.skip('x')\n",
    "tests/test_borrowed.py": f"from lender import test_two  # noqa: F401\n{PASSES}",
    "tests/base.py": "import pytest\n\n\nclass Base:\n    @pytest.mark.unit\n    def test_two(self):\n"
                     "        pytest.skip('x')\n",
    "tests/test_base.py": f"from base import Base\n{PASSES}\n\nclass TestOwn(Base):\n    pass\n",
}
WHOLE = {
    "tests/test_plain.py": PASSES,
    "tests/test_expected.py": f"{PASSES}\n\n@pytest.mark.unit\n@pytest.mark.xfail\ndef test_two():\n    assert False\n",
}
FAILS = f"{SKIPS}\n\n@pytest.mark.unit\ndef test_three():\n    assert False\n"


@pytest.mark.integration
def test_a_file_with_a_skipped_test_is_not_recorded(tmp_path: Path, atc_tmp: Path) -> None:
    """By a mark, a call, a helper, a borrowed test and a base class; an expected failure ran. A skip in a file that
    also failed belongs to that file and leaves the others recorded."""
    tree = repository(tmp_path / "repo", {**SKIPPING, **WHOLE, "tests/test_failing.py": FAILS})
    code, line, recorded = run(tmp_path, tree, verifier_twin.argv())
    assert (code, recorded) == (1, sorted(WHOLE))
    assert line.startswith("EVIDENCE 2 test files recorded for ")
    assert line.endswith("; 5 with a skipped test not recorded")


@pytest.mark.integration
def test_the_report_of_a_run_without_workers_names_the_same_files(tmp_path: Path) -> None:
    tree = repository(tmp_path / "repo", {**SKIPPING, **WHOLE})
    report = tmp_path / "report.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist",
                    f"--junitxml={report}", f"--basetemp={tmp_path / 'bt'}"], cwd=tree, capture_output=True,
                   env={**os.environ, "PYTEST_DEBUG_TEMPROOT": str(tmp_path)}, stdin=subprocess.DEVNULL)
    files = [name for name in (*SKIPPING, *WHOLE) if "/test_" in name]
    assert verifier_environment.skipped_files(report, files) == ({name for name in SKIPPING if "/test_" in name}, "")


@pytest.mark.integration
def test_a_skip_below_the_repository_top_is_matched(tmp_path: Path, atc_tmp: Path) -> None:
    tree = repository(tmp_path / "repo", {"tests/test_mark.py": SKIPS, "tests/test_plain.py": PASSES}, "adapters/python")
    code, line, recorded = run(tmp_path, tree, verifier_twin.argv())
    assert (code, recorded) == (0, ["adapters/python/tests/test_plain.py"]), line


@pytest.mark.integration
def test_a_skip_that_matches_no_file_records_nothing(tmp_path: Path, atc_tmp: Path) -> None:
    tree = repository(tmp_path / "repo", {
        "tests/test_mark.py": SKIPS, "tests/test_plain.py": PASSES,
        "pyproject.toml": '[tool.pytest.ini_options]\naddopts = "--junitprefix=other"\n'})
    assert run(tmp_path, tree, verifier_twin.argv()) == (
        0, f"{testrun.INPUTS_NOT_RECORDED} the skipped test other.tests.test_mark::test_two belongs to no file of the "
           "run", [])


@pytest.mark.integration
def test_a_run_of_skipping_files_alone_records_nothing(tmp_path: Path, atc_tmp: Path) -> None:
    tree = repository(tmp_path / "repo", {"tests/test_mark.py": SKIPS})
    assert run(tmp_path, tree, verifier_twin.argv()) == (
        0, f"{testrun.INPUTS_NOT_RECORDED} no test file passed whole without a skipped test", [])


@pytest.mark.unit
def test_a_missing_report_leaves_the_skips_unknown_and_the_longest_path_owns_a_case(tmp_path: Path) -> None:
    report = tmp_path / "report.xml"
    assert verifier_environment.skipped_files(report, ["a.py"]) == (
        set(), "no readable junit report, so skipped tests are unknown")
    report.write_text('<testsuites><testsuite><testcase classname="tests.a.b.TestX" name="t"><skipped '
                      'type="pytest.skip"/></testcase></testsuite></testsuites>', encoding="utf-8")
    assert verifier_environment.skipped_files(report, ["tests/a.py", "tests/a/b.py"]) == ({"tests/a/b.py"}, "")


@pytest.mark.integration
def test_an_argv_that_prepares_nothing_is_not_recorded(tmp_path: Path, atc_tmp: Path) -> None:
    tree = repository(tmp_path / "repo", {"tests/test_plain.py": PASSES})
    assert run(tmp_path, tree, verifier_twin.argv(prepares=False)) == (
        0, f"{testrun.INPUTS_NOT_RECORDED} the verifier argv prepares no environment at UV_PROJECT_ENVIRONMENT to "
           "compare with", [])


def evidence_of(tmp_path: Path, tree: Path, given: Mapping[str, str], environ: Mapping[str, str]) -> Prepared:
    argv_file = tmp_path / "verify.json"
    argv_file.write_text(json.dumps(["verify"]), encoding="utf-8")
    place = tmp_path / "place"
    place.mkdir(exist_ok=True)
    source = testrun.RunSource.of(tree, place, None)
    return testrun.prepare_evidence(source, argv_file, tree, place, sys.executable, given, environ)


@pytest.mark.integration
def test_the_reference_gets_the_callers_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller's store of interpreters, and nothing a run's isolated environment removes."""
    tree = repository(tmp_path / "repo", {"pyproject.toml": '[tool.atc-testkit]\ncredential_variables = ["MY_CRED"]\n'})
    seen: list[dict[str, str]] = []
    monkeypatch.setattr(testrun.inputs, "classify", lambda _argv, _top, env, _commit: seen.append(dict(env)))
    kept = {"PATH": "p", "UV_PYTHON_INSTALL_DIR": "the caller's", "PLAIN": "1"}
    dropped = {name: "x" for name in ("VIRTUAL_ENV", "PYTHONPATH", "UV_PROJECT_ENVIRONMENT", "A_TOKEN", "AN_API_KEY",
                                      "MY_CRED", "GIT_DIR", "HAMI_X", inputs.OUTCOMES)}
    found = evidence_of(tmp_path, tree, {**kept, **dropped},
                        {"UV_PYTHON_INSTALL_DIR": "the run's", "PYTHONPYCACHEPREFIX": "cache"})
    assert seen == [{**kept, "PYTHONPYCACHEPREFIX": "cache",
                     PROJECT_ENVIRONMENT: str(tmp_path / "place" / "reference")}]
    commit = git(tree, "rev-parse", "HEAD")
    assert found == Prepared(None, f"the verifier did not classify {commit[:12]}'s input set")


@pytest.mark.integration
def test_a_changed_tree_builds_no_reference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = repository(tmp_path / "repo", {"tests/test_plain.py": PASSES})
    (tree / "new.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(testrun.inputs, "classify", lambda *_args: pytest.fail("the verifier argv ran"))
    commit = git(tree, "rev-parse", "HEAD")
    assert evidence_of(tmp_path, tree, {}, {}) == Prepared(None, f"the tree is not {commit[:12]} (changed: ?? new.txt)")


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv on PATH")
def test_uv_builds_the_reference(tmp_path: Path) -> None:
    """A real ``uv run`` that takes one wheel of the tree and downloads nothing: it completes a bare ``.venv``, and
    leaves a package that is too much."""
    tree = tmp_path / "tree"
    tree.mkdir()
    info = "demo_wheel-1.0.dist-info"
    with zipfile.ZipFile(tree / "demo_wheel-1.0-py3-none-any.whl", "w") as wheel:
        wheel.writestr("demo_wheel.py", "")
        wheel.writestr(f"{info}/METADATA", "Metadata-Version: 2.1\nName: demo-wheel\nVersion: 1.0\n")
        wheel.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        wheel.writestr(f"{info}/RECORD", "")
    (tree / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "1"\nrequires-python = ">=3.11"\n'
        '[project.optional-dependencies]\nmore = ["demo-wheel"]\n[tool.uv]\npackage = false\n'
        '[tool.uv.sources]\ndemo-wheel = { path = "demo_wheel-1.0-py3-none-any.whl" }\n', encoding="utf-8")
    environ = {**{key: value for key, value in os.environ.items() if key.upper() not in verifier_environment.SHADOWING},
               "UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never", "UV_CACHE_DIR": str(tmp_path / "cache"),
               "UV_PYTHON": getattr(sys, "_base_executable", sys.executable)}
    for command in (["lock"], ["sync", "--locked"]):
        subprocess.run(["uv", *command], cwd=tree, env=environ, check=True, capture_output=True)
    script = f"import json; print(json.dumps({{'commit': 'c', 'excluded': [], 'dependency_files': {[]!r}}}))"
    argv = ["uv", "run", "--locked", "--extra", "more", "python", "-c", script]

    def classify(given: Mapping[str, str]) -> tuple[list[str], list[str]] | None:
        return inputs.classify(argv, tree, given, "c")
    (tmp_path / "place").mkdir()
    python = str(python_toolchain.environment_python(tree / ".venv"))

    def prepared() -> Prepared:
        return verifier_environment.prepare(classify, tree, tmp_path / "place", python, environ, [])
    assert not list(packages(tree / ".venv").glob("demo_wheel*"))
    assert prepared() == Prepared(([], []))
    assert list(packages(tree / ".venv").glob("demo_wheel*")) and list((tmp_path / "place").iterdir()) == []
    lay(tree / ".venv", {"extra": "1.0"})
    assert prepared() == unequal("extra 1.0 is not the verifier's")
