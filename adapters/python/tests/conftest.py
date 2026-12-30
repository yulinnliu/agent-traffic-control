from __future__ import annotations

import os
import secrets
import shutil
import stat
import sys
import tempfile
from pathlib import Path

import pytest
from atc_testkit import card, locations, owner, stages, workers

pytest_plugins = ("atc_testkit.plugin",)

ROOT_NAME_LENGTH = 9
SHORTEST_ROOT_NAME = 3
ROOT_MARGIN = len("/new")
SESSION_RESERVE = 1 + 5 + ROOT_MARGIN  # a separator, a test's root of five characters and its margin
HOST_TMP = Path(os.path.realpath(os.environ.get("ATC_TMP") or Path.home() / ".atc" / "tmp"))
ADAPTER = Path(__file__).resolve().parents[1]
SCRIPTS = ADAPTER / "src" / "atc_cli" / "scripts"
TOOLS = ADAPTER / "scripts"
for directory in (TOOLS, SCRIPTS):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

import root_reads  # noqa: E402  (needs TOOLS on the path for select_tests)


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(root_reads.RootReads.for_checkout(), "root_reads")


@pytest.fixture(autouse=True)
def _no_host_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Code a test runs in process reads no ``~/.atc/config.toml`` of the host; a test that needs one supplies it."""
    monkeypatch.setattr(stages, "host_config", lambda: SCRIPTS / "no-host-config.toml")


@pytest.fixture(autouse=True)
def _no_host_settings_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook's settings files are those of the home a test names, never of the folder the host's agents use."""
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_host_content_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Code a test runs in process keeps the content cache of a workspace without ``governance_checkout`` in the
    test's own directory and fetches no remote; a test that needs a remote supplies one."""
    import content
    monkeypatch.setattr(content, "cache_dir", lambda name, environ=None: tmp_path / "content-cache" / f"{name}.git")
    monkeypatch.setattr(content, "remote_url", lambda name: str(tmp_path / "no-remote" / f"{name}.git"))
    content._FETCHED.clear()


@pytest.fixture(scope="session")
def _test_worker_pool(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("worker-pool")


@pytest.fixture(autouse=True)
def _no_host_worker_pool(monkeypatch: pytest.MonkeyPatch, _test_worker_pool: Path) -> None:
    """Code a test runs, in process or in a child, takes tokens from a pool of the session, never the host's. In
    process it sizes workers without the host's free memory; a child reads that memory unless its script replaces
    ``workers.available_memory`` too. A test that needs either supplies it."""
    monkeypatch.setattr(workers, "available_memory", lambda: None)
    monkeypatch.setenv(workers.POOL_DIRECTORY, str(_test_worker_pool))
    named = stages.pool_directory
    monkeypatch.setattr(stages, "pool_directory",
                        lambda environ: named(environ) if environ.get(workers.POOL_DIRECTORY) else _test_worker_pool)
    for name in (workers.HELD, workers.WAIT_FILE, workers.MAX_WAIT):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_host_graphics_card(monkeypatch: pytest.MonkeyPatch) -> None:
    """Graphics work a test registers in process does not wait for what the host's own card shows."""
    monkeypatch.setattr(card, "present", lambda: False)


@pytest.fixture(autouse=True)
def _guard_checks_no_live_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    """`atc_cli.main` guards a checkout holding no workspace.yaml unless a test names one, whatever branch runs the suite.

    A test file that runs `atc_cli.main` in process imports `atc_cli` when it loads; this fixture imports nothing, so a
    change to `atc_cli` selects only the test files that reach it (`scripts/select_tests.py`)."""
    cli = sys.modules.get("atc_cli")
    if cli is not None:
        monkeypatch.setattr(cli, "GUARDED_CHECKOUT", SCRIPTS)


@pytest.fixture(autouse=True)
def _no_host_leftovers(monkeypatch: pytest.MonkeyPatch) -> None:
    """`atc doctor` run by a test inventories nothing of the host; `test_leftovers.py` binds ``collect`` when it loads."""
    found = sys.modules.get("leftovers")
    if found is not None:
        monkeypatch.setattr(found, "collect", lambda root, environ, now=None: {
            "home": [], "tmp": [], "scratches": [], "worktrees": [], "errors": []})


def _writable_retry(function, target, _error) -> None:
    os.chmod(target, stat.S_IWRITE)
    function(target)


@pytest.fixture()
def restored_process():
    """The process's environment, temporary directory and working directory come back after the test."""
    environ, temporary, cwd = dict(os.environ), tempfile.tempdir, os.getcwd()
    yield
    os.chdir(cwd)
    os.environ.clear()
    os.environ.update(environ)
    tempfile.tempdir = temporary


def _mark(root: Path) -> None:
    """A root directly under the host's ``<tmp>`` names this process as its owner, so the prune takes it once a
    killed session left it."""
    if root.parent == HOST_TMP:
        owner.write_marker(root, owner.TEST_ROOT, ADAPTER.parents[1], None)


def _drop(root: Path) -> None:
    """Remove ``root`` and the marker ``_mark`` gave it, without ``Path.unlink``, which a test may have replaced."""
    shutil.rmtree(root, onexc=_writable_retry)
    if root.parent == HOST_TMP:
        os.unlink(owner.marker(root))


def _new_root(reserve: int) -> Path:
    """A new directory inside the caller's root that leaves ``reserve`` characters within the bound; a skip when none fits."""
    caller = Path(os.path.realpath(os.environ.get("ATC_TMP") or Path.home() / ".atc" / "tmp"))
    length = min(ROOT_NAME_LENGTH, locations.TMP_NAME_BOUND - reserve - len(str(caller)) - 1)
    if length < SHORTEST_ROOT_NAME:
        pytest.skip(f"{caller} leaves no room for a directory within the bound")
    caller.mkdir(parents=True, exist_ok=True)
    while True:
        root = caller / secrets.token_hex(ROOT_NAME_LENGTH)[:length]
        try:
            root.mkdir()
        except FileExistsError:
            continue
        _mark(root)
        return root


@pytest.fixture(scope="session")
def _session_tmp():
    """A short ``<tmp>`` of the session inside the host's, leaving room for a test's own root below it; ``None``
    when the host's ``<tmp>`` leaves no room for one."""
    length = min(ROOT_NAME_LENGTH, locations.TMP_NAME_BOUND - SESSION_RESERVE - len(str(HOST_TMP)) - 1)
    if length < SHORTEST_ROOT_NAME:
        yield None
        return
    HOST_TMP.mkdir(parents=True, exist_ok=True)
    while True:
        root = HOST_TMP / secrets.token_hex(ROOT_NAME_LENGTH)[:length]
        try:
            root.mkdir()
        except FileExistsError:
            continue
        break
    root = Path(os.path.realpath(root))
    _mark(root)
    before = os.environ.get("ATC_TMP")
    os.environ["ATC_TMP"] = str(root)
    yield root
    if before is None:
        os.environ.pop("ATC_TMP", None)
    else:
        os.environ["ATC_TMP"] = before
    _drop(root)


@pytest.fixture(scope="session", autouse=True)
def _no_host_tmp(_session_tmp: Path | None) -> None:
    """Code the session runs, from session, module and test fixtures, in process or in a child, uses the session's
    ``<tmp>``, so no candidate, scratch or run directory lands in the host's; a test that needs another sets its own."""


@pytest.fixture(autouse=True)
def _session_tmp_each_test(monkeypatch: pytest.MonkeyPatch, _session_tmp: Path | None) -> None:
    """A test that changed ``ATC_TMP`` without restoring it leaves the next test the session's again."""
    if _session_tmp is not None:
        monkeypatch.setenv("ATC_TMP", str(_session_tmp))


@pytest.fixture()
def atc_tmp(restored_process, monkeypatch: pytest.MonkeyPatch):
    """A ``<tmp>`` of its own, outside ``AppData`` and every repository, set as ``ATC_TMP``; a test's root below it stays within the bound."""
    root = Path(os.path.realpath(_new_root(ROOT_MARGIN)))
    monkeypatch.setenv("ATC_TMP", str(root))
    monkeypatch.delenv("CI", raising=False)
    yield root
    _drop(root)


@pytest.fixture()
def fake_home():
    """A home directory whose default ``<tmp>``, ``.atc/tmp``, stays within the bound; a test requests it before ``atc_tmp``."""
    home = Path(os.path.realpath(_new_root(len(os.path.join(".atc", "tmp")) + 1)))
    yield home
    _drop(home)
