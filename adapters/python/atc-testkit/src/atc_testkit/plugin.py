"""The pytest plugin a project's root ``conftest.py`` registers (docs/TESTKIT.md § Adoption, § Markers).

It registers the markers, enforces the marker contract, groups tests that share a wider-scoped fixture for
``--dist loadgroup`` (docs/TESTKIT.md § Stages), moves the temporary directory (docs/ATC_HOME.md § Resolving the
locations), ends child processes (docs/TESTKIT.md § Child processes), makes Python's private directories readable in a
sandbox (docs/TESTKIT.md § Isolated environment), on Windows sets how its process uses the processor (docs/TESTKIT.md
§ Processor use) and, on the interactive desktop, refuses Tk windows of tests not marked ``interactive_desktop``
(docs/TESTKIT.md § Private desktop).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from . import children, config as project_config, cores, desktop_guard, inputs, locations, private_directory
from .markers import MARKER_DESCRIPTIONS, load_unmarked_baseline, marker_contract_violations

TEMP_ROOT_VARIABLE = "PYTEST_DEBUG_TEMPROOT"
REAP_OPTION = "atc_testkit_reap_seconds"
REAP_INVALID = "REAP_SECONDS_INVALID"
GROUP_MARK = "xdist_group"
FIXTURE_INFO_MISSING = "FIXTURE_INFO_MISSING"
REFUSAL_KEY = "atc_testkit_collection_refusal"
OUTCOMES_VARIABLE = inputs.OUTCOMES
COLLECTED_VARIABLE = inputs.COLLECTED
_outcomes: dict[str, str] = {}


def pytest_addoption(parser):
    parser.addini(REAP_OPTION, f"seconds a child may outlive the run, above 0 and up to {children.REAP_SECONDS:g}",
                  default=None)


def reap_seconds(config) -> float:
    """The survivor window: the ini option, or ``children.REAP_SECONDS``; any other value is a usage error."""
    value = config.getini(REAP_OPTION)
    if value in (None, ""):
        return children.REAP_SECONDS
    try:
        seconds = float(value)
    except ValueError:
        seconds = -1.0
    if not 0 < seconds <= children.REAP_SECONDS:
        raise pytest.UsageError(f"{REAP_INVALID} {REAP_OPTION} = {value!r} is not a number above 0 and up to "
                                f"{children.REAP_SECONDS:g}")
    return seconds


def pytest_configure(config):
    private_directory.install()
    cores.claim()
    for name, description in MARKER_DESCRIPTIONS.items():
        config.addinivalue_line("markers", f"{name}: {description}")
    reap_seconds(config)
    if desktop_guard.enabled(os.environ):
        config.pluginmanager.register(desktop_guard.Guard().install(), "atc_desktop_guard")
    if config.option.basetemp or os.environ.get(TEMP_ROOT_VARIABLE):
        return
    try:
        if not locations.temporary_directory_below_tmp():
            locations.enter()
    except locations.Refusal as refusal:
        pytest.exit(f"{refusal.token} {refusal.detail}", returncode=refusal.code)


def _unmarked_baseline(config) -> frozenset[str]:
    name = project_config.tool_table(config.rootpath).get("unmarked_baseline")
    return load_unmarked_baseline(Path(config.rootpath) / name) if name else frozenset()


def shared_group(item) -> str | None:
    """The ``xdist_group`` of a test that uses a package-, module- or class-scoped fixture; ``None`` otherwise."""
    if not isinstance(item, pytest.Function):
        return None
    info = getattr(item, "_fixtureinfo", None)
    if info is None or not hasattr(info, "name2fixturedefs"):
        raise pytest.UsageError(f"{FIXTURE_INFO_MISSING} {item.nodeid}: pytest's fixture information is not where "
                                "the testkit reads it; the tests cannot be grouped")
    scopes = {definitions[-1].scope: definitions[-1] for definitions in info.name2fixturedefs.values() if definitions}
    module = item.nodeid.split("::", 1)[0]
    if "package" in scopes:
        return f"package:{scopes['package'].baseid or '.'}"
    if "module" in scopes or ("class" in scopes and item.cls is None):
        return module
    if "class" in scopes:
        return f"{module}::{item.cls.__name__}"
    return None


def _check_and_group(config, items) -> None:
    violations = marker_contract_violations(items, allowed_unmarked=_unmarked_baseline(config))
    if violations:
        detail = "\n".join(f"- {violation}" for violation in violations)
        raise pytest.UsageError(f"pytest marker contract violations:\n{detail}")
    for item in items:
        if item.get_closest_marker(GROUP_MARK) is None and (group := shared_group(item)) is not None:
            item.add_marker(pytest.mark.xdist_group(group))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Runs before xdist's worker hook, which reads ``xdist_group`` to name the scheduler's groups. A worker leaves
    its refusal for the controller, which ends the run with it."""
    try:
        _check_and_group(config, items)
    except pytest.UsageError as refusal:
        if hasattr(config, "workerinput"):
            config.workeroutput[REFUSAL_KEY] = str(refusal)
        raise


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    """Raises a worker's refusal in the controller, so the run ends with it as a run without workers does."""
    refusal = getattr(node, "workeroutput", {}).get(REFUSAL_KEY)
    if refusal is not None:
        raise pytest.UsageError(refusal)


@pytest.fixture(autouse=True)
def _atc_reap_children():
    yield
    children.reap()


def _note(nodeid: str, failed: bool) -> None:
    file = nodeid.split("::", 1)[0]
    if file:
        _outcomes[file] = "failed" if failed or _outcomes.get(file) == "failed" else "passed"


def pytest_runtest_logreport(report):
    _note(report.nodeid, report.failed)


def pytest_collectreport(report):
    if report.failed:
        _note(report.nodeid, True)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_finish(session):
    """The files of the selected tests, where ``ATC_COLLECTED_FILES`` names
    (docs/development/TESTKIT_INTERNALS.md § Input evidence). pytest calls this after a refused collection too; a
    worker raises its refusal again before xdist's hook offers the tests to the scheduler."""
    refusal = getattr(session.config, "workeroutput", {}).get(REFUSAL_KEY)
    if refusal is not None:
        raise pytest.UsageError(refusal)
    target = os.environ.get(COLLECTED_VARIABLE)
    if target and not hasattr(session.config, "workerinput"):
        files = sorted({item.nodeid.split("::", 1)[0] for item in session.items})
        Path(target).write_text(json.dumps({"rootdir": str(session.config.rootpath), "files": files}, indent=1),
                                encoding="utf-8")


def write_outcomes(config, exitstatus) -> None:
    """Each test file's outcome, where ``ATC_FILE_OUTCOMES`` names (docs/development/TESTKIT_INTERNALS.md § Input
    evidence): a file passed when every report of its tests passed or skipped. A run that ended other than passed or
    failed writes none."""
    target = os.environ.get(OUTCOMES_VARIABLE)
    if not target or int(exitstatus) not in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED):
        return
    Path(target).write_text(json.dumps({"rootdir": str(config.rootpath), "files": dict(sorted(_outcomes.items()))},
                                       indent=1), encoding="utf-8")


def _base_directory(config) -> Path | None:
    factory = getattr(config, "_tmp_path_factory", None)
    base = getattr(factory, "_basetemp", None) or getattr(factory, "_given_basetemp", None)
    return Path(base) if base else None


def pytest_sessionfinish(session, exitstatus):
    config = session.config
    if hasattr(config, "workerinput"):
        return
    base = _base_directory(config)
    if base is None:
        write_outcomes(config, session.exitstatus)
        return
    try:
        alive = [f"{process.pid} {process.command}" for process in children.lasting_survivors(base, reap_seconds(config))]
    except Exception as error:  # noqa: BLE001 - an unknown process list fails the run
        alive = [f"process inventory failed: {error!r}"]
    if alive:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        lines = [f"{children.ALIVE_TOKEN} under {base}", *alive]
        reporter = config.pluginmanager.get_plugin("terminalreporter")
        if reporter is None:
            print("\n".join(lines))
        else:
            reporter.write_sep("=", "child processes still running", red=True)
            for line in lines:
                reporter.write_line(line)
        return
    write_outcomes(config, session.exitstatus)
