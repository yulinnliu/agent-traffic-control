"""docs/TESTKIT.md § Adoption, § Markers and the plugin's walk from a direct pytest to its temporary directory."""
from __future__ import annotations

import getpass
import os
import subprocess
import sys
from pathlib import Path

import pytest

from atc_testkit import private_directory

PYPROJECT = """[project]
name = "fixture-project"
version = "1"
[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "--strict-markers"
[tool.atc-testkit]
unmarked_baseline = "baseline.txt"
"""
CONFTEST = 'pytest_plugins = ("atc_testkit.plugin",)\n'
REPORTING_TEST = """import os, tempfile
import pytest

@pytest.mark.unit
def test_reports(tmp_path):
    print("TEMPDIR", tempfile.gettempdir())
    print("TMP_PATH", tmp_path)
    print("ATC_TMP", os.environ.get("ATC_TMP"))
"""


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "tests").mkdir(parents=True)
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (root / "conftest.py").write_text(CONFTEST, encoding="utf-8")
    (root / "baseline.txt").write_text("# none\n", encoding="utf-8")
    (root / "tests/test_a.py").write_text(REPORTING_TEST, encoding="utf-8")
    return root


def pytest_in(root: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    environment.update(env, PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-s", "-n", "0", *args], cwd=root,
                          env=environment, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)


def reported(output: str, name: str) -> str:
    """The value a test printed; pytest's progress prefix can share the line under ``-s``."""
    return next(line.split(name + " ", 1)[1] for line in output.splitlines() if name + " " in line)


def test_a_direct_pytest_ends_up_below_systmp(project: Path, atc_tmp: Path) -> None:
    run = pytest_in(project)
    assert run.returncode == 0, run.stdout + run.stderr
    systmp = atc_tmp / "systmp"
    assert reported(run.stdout, "TEMPDIR") == str(systmp)
    assert reported(run.stdout, "ATC_TMP") == str(atc_tmp)
    assert Path(reported(run.stdout, "TMP_PATH")).is_relative_to(systmp / f"pytest-of-{getpass.getuser()}" / "pytest-0")


def test_a_temporary_directory_below_the_root_stays(project: Path, atc_tmp: Path) -> None:
    scratch = atc_tmp / "scratch"
    scratch.mkdir()
    run = pytest_in(project, TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
    assert reported(run.stdout, "TEMPDIR") == str(scratch)


def test_a_basetemp_changes_nothing(project: Path, atc_tmp: Path, tmp_path: Path) -> None:
    run = pytest_in(project, "--basetemp", str(tmp_path / "given"))
    assert run.returncode == 0, run.stdout + run.stderr
    assert reported(run.stdout, "TEMPDIR") != str(atc_tmp / "systmp")
    assert not (atc_tmp / "systmp").exists()


def test_a_debug_temproot_changes_nothing(project: Path, atc_tmp: Path, tmp_path: Path) -> None:
    run = pytest_in(project, PYTEST_DEBUG_TEMPROOT=str(tmp_path))
    assert run.returncode == 0, run.stdout + run.stderr
    assert reported(run.stdout, "TEMPDIR") != str(atc_tmp / "systmp")
    assert Path(reported(run.stdout, "TMP_PATH")).is_relative_to(tmp_path)


def test_ci_keeps_the_platform_location(project: Path, atc_tmp: Path) -> None:
    run = pytest_in(project, CI="1")
    assert run.returncode == 0, run.stdout + run.stderr
    assert reported(run.stdout, "TEMPDIR") != str(atc_tmp / "systmp")


def test_an_unsuitable_root_stops_the_run_with_its_token(project: Path, atc_tmp: Path) -> None:
    run = pytest_in(project, ATC_TMP="relative")
    assert run.returncode == 9, run.stdout + run.stderr
    assert "ATC_TMP_UNSUITABLE" in run.stdout + run.stderr


def test_xdist_workers_inherit_the_location(project: Path, atc_tmp: Path) -> None:
    run = pytest_in(project, "-n", "2")
    assert run.returncode == 0, run.stdout + run.stderr
    bases = list((atc_tmp / "systmp").glob("pytest-of-*/pytest-0/popen-gw*"))
    assert bases


def test_the_plugin_loads_no_other_plugin_into_a_project(project: Path, atc_tmp: Path) -> None:
    assert "pytester" not in pytest_in(project, "--fixtures").stdout


def test_every_marker_is_registered_with_one_description(project: Path, atc_tmp: Path) -> None:
    run = pytest_in(project, "--markers")
    for name in ("unit", "integration", "render", "statistical", "slow", "serial", "interactive_desktop"):
        assert run.stdout.count(f"@pytest.mark.{name}:") == 1


@pytest.mark.parametrize(("body", "expected"), [
    ("def test_x(): pass\n", "unmarked test is not in the legacy baseline"),
    ("import pytest\n@pytest.mark.slow\ndef test_x(): pass\n", "slow requires one semantic marker"),
    ("import pytest\n@pytest.mark.unit\n@pytest.mark.render\ndef test_x(): pass\n", "multiple semantic markers"),
])
def test_the_marker_contract_is_enforced(project: Path, atc_tmp: Path, body: str, expected: str) -> None:
    (project / "tests/test_b.py").write_text(body, encoding="utf-8")
    run = pytest_in(project)
    assert run.returncode != 0 and expected in run.stdout + run.stderr


WORKERS = pytest.mark.parametrize("workers", [("-n", "0"), ("-n", "4", "--dist", "loadgroup")],
                                  ids=["serial", "xdist"])
OFFERED = """
def pytest_xdist_node_collection_finished(node, ids):
    print("OFFERED", node.gateway.id)
"""


@pytest.mark.integration
@WORKERS
def test_a_marker_refusal_names_every_test_with_and_without_workers(project: Path, atc_tmp: Path,
                                                                    workers: tuple[str, ...]) -> None:
    (project / "conftest.py").write_text(CONFTEST + OFFERED, encoding="utf-8")
    (project / "tests/test_b.py").write_text("def test_x(): pass\ndef test_y(): pass\n", encoding="utf-8")
    (project / "tests/test_c.py").write_text("def test_z(): pass\n", encoding="utf-8")
    run = pytest_in(project, *workers)
    assert run.returncode == pytest.ExitCode.USAGE_ERROR, run.stdout + run.stderr
    assert run.stderr.strip().splitlines() == [
        "ERROR: pytest marker contract violations:",
        *(f"- {test}: unmarked test is not in the legacy baseline: give it one marker of integration, render, "
          f"statistical, unit, or list {test} in the unmarked baseline"
          for test in ("tests/test_b.py::test_x", "tests/test_b.py::test_y", "tests/test_c.py::test_z"))]
    assert "INTERNALERROR" not in run.stdout and "passed" not in run.stdout
    assert "OFFERED" not in run.stdout, "a refusing worker's tests reached the scheduler"


NO_FIXTURE_INFO = """import pytest

@pytest.hookimpl(tryfirst=True)
def pytest_itemcollected(item):
    del item._fixtureinfo
"""


@pytest.mark.integration
@WORKERS
def test_a_missing_fixture_info_is_named_with_and_without_workers(project: Path, atc_tmp: Path,
                                                                  workers: tuple[str, ...]) -> None:
    (project / "conftest.py").write_text(CONFTEST + NO_FIXTURE_INFO, encoding="utf-8")
    run = pytest_in(project, *workers)
    assert run.returncode == pytest.ExitCode.USAGE_ERROR, run.stdout + run.stderr
    assert run.stderr.startswith("ERROR: FIXTURE_INFO_MISSING tests/test_a.py::test_reports:")
    assert "INTERNALERROR" not in run.stdout


def test_the_named_baseline_allows_a_listed_test(project: Path, atc_tmp: Path) -> None:
    (project / "tests/test_b.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (project / "baseline.txt").write_text("tests/test_b.py::test_x\n", encoding="utf-8")
    run = pytest_in(project)
    assert run.returncode == 0, run.stdout + run.stderr


CHILD_TEST = """import subprocess, sys, time
import pytest
from atc_testkit import children

SLEEPER = "import sys,time; time.sleep(120)"

@pytest.mark.unit
def test_starts(tmp_path):
    children.start([sys.executable, "-c", SLEEPER, str(tmp_path)])
"""
ESCAPED_TEST = """import pathlib, subprocess, sys
import pytest

@pytest.mark.unit
def test_escapes(tmp_path):
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", str(tmp_path)], creationflags=flags)
    (pathlib.Path(__file__).resolve().parents[2] / "pid.txt").write_text(str(child.pid))
"""


def test_a_child_started_through_the_testkit_ends_with_its_test(project: Path, atc_tmp: Path) -> None:
    (project / "tests/test_a.py").write_text(CHILD_TEST, encoding="utf-8")
    run = pytest_in(project)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "CHILD_PROCESSES_ALIVE" not in run.stdout


@pytest.mark.parametrize("workers", [(), ("-n", "2")], ids=["serial", "xdist"])
def test_a_surviving_child_fails_the_run_with_its_token(project: Path, tmp_path: Path, atc_tmp: Path,
                                                        workers: tuple[str, ...]) -> None:
    (project / "tests/test_a.py").write_text(ESCAPED_TEST, encoding="utf-8")
    base = tmp_path / "base"
    run = pytest_in(project, "--basetemp", str(base), "-o", "atc_testkit_reap_seconds=1", *workers)
    pid = int((tmp_path / "pid.txt").read_text())
    try:
        assert run.returncode == 1, run.stdout + run.stderr
        assert "CHILD_PROCESSES_ALIVE" in run.stdout and str(pid) in run.stdout
    finally:
        from atc_testkit import desktop
        desktop.kill_tree(pid)


def test_sessions_with_other_base_directories_do_not_fail_one_another(project: Path, tmp_path: Path, atc_tmp: Path) -> None:
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", str(tmp_path / "other-base")],
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    try:
        run = pytest_in(project, "--basetemp", str(tmp_path / "base"))
        assert run.returncode == 0, run.stdout + run.stderr
    finally:
        other.kill()
        other.wait()


GROUPED_TEST = """import os, pathlib
import pytest

pytestmark = pytest.mark.unit
BUILT = pathlib.Path(__file__).parent / "built.txt"


@pytest.fixture(scope="module")
def shared():
    with BUILT.open("a", encoding="utf-8") as sink:
        sink.write(f"{os.getpid()}\\n")
    return 1


@pytest.mark.parametrize("n", range(8))
def test_shared(shared, n):
    assert shared == 1


@pytest.mark.parametrize("n", range(8))
def test_alone(n):
    pass


@pytest.mark.xdist_group("mine")
def test_marked():
    pass


class TestKind:
    @pytest.fixture(scope="class")
    def kind(self):
        return 2

    def test_kind(self, kind):
        assert kind == 2
"""


@pytest.mark.integration
def test_tests_sharing_a_wider_fixture_run_on_one_worker(project: Path, atc_tmp: Path) -> None:
    (project / "tests/test_g.py").write_text(GROUPED_TEST, encoding="utf-8")
    run = pytest_in(project, "-n", "2", "--dist", "loadgroup", "-v", "tests/test_g.py")
    assert run.returncode == 0, run.stdout + run.stderr
    assert len((project / "tests/built.txt").read_text(encoding="utf-8").splitlines()) == 1
    assert "tests/test_g.py::test_shared[0]@tests/test_g.py" in run.stdout
    assert "tests/test_g.py::test_marked@mine" in run.stdout
    assert "tests/test_g.py::TestKind::test_kind@tests/test_g.py::TestKind" in run.stdout
    assert "tests/test_g.py::test_alone[0] " in run.stdout or "tests/test_g.py::test_alone[0]\n" in run.stdout


@pytest.mark.integration
@pytest.mark.parametrize("value", ["0", "-1", "11", "soon"])
def test_a_bad_reap_window_is_a_usage_error(project: Path, atc_tmp: Path, value: str) -> None:
    run = pytest_in(project, "-o", f"atc_testkit_reap_seconds={value}")
    assert run.returncode == 4, run.stdout + run.stderr
    assert "REAP_SECONDS_INVALID" in run.stdout + run.stderr


GUARDED_TEST = '''import tkinter
import pytest

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def shared_root():
    root = tkinter.Tk()
    yield root
    root.destroy()


def test_unmarked():
    tkinter.Tk().destroy()


def test_swallowed():
    try:
        tkinter.Tk().destroy()
    except Exception:
        pass


def test_tcl_only():
    tkinter.Tcl()


@pytest.mark.interactive_desktop
def test_marked(shared_root):
    assert shared_root.winfo_exists()
'''


def guarded_run(project: Path, *args: str, **env: str) -> tuple[int, str]:
    """A child pytest on a private desktop, so a window the guard lets through shows nowhere."""
    from atc_testkit import desktop
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    environment.update(env, PYTHONIOENCODING="utf-8")
    process, _kind = desktop.start([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-n", "0", "-rA", *args],
                                   cwd=project, env=environment, private=True)
    output = process.stdout.read().decode("utf-8", errors="replace")
    return process.wait(), output


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="the interactive desktop is a Windows notion")
def test_the_desktop_guard_refuses_unmarked_tk_roots(project: Path, atc_tmp: Path) -> None:
    pytest.importorskip("tkinter")
    (project / "tests/test_tk.py").write_text(GUARDED_TEST, encoding="utf-8")
    code, output = guarded_run(project, "tests/test_tk.py", ATC_DESKTOP_GUARD="1")
    assert code == 1, output
    assert "FAILED tests/test_tk.py::test_unmarked" in output and "ERROR tests/test_tk.py::test_swallowed" in output
    assert "PASSED tests/test_tk.py::test_tcl_only" in output and "PASSED tests/test_tk.py::test_marked" in output
    assert "INTERACTIVE_DESKTOP_WINDOW tests/test_tk.py::test_swallowed" in output
    code, output = guarded_run(project, "tests/test_tk.py::test_unmarked", ATC_DESKTOP_GUARD="0")
    assert code == 0, output


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="the interactive desktop is a Windows notion")
def test_a_tk_root_at_collection_is_refused(project: Path, atc_tmp: Path) -> None:
    pytest.importorskip("tkinter")
    (project / "tests/test_early.py").write_text("import tkinter\nROOT = tkinter.Tk()\n", encoding="utf-8")
    code, output = guarded_run(project, "tests/test_early.py", ATC_DESKTOP_GUARD="1")
    assert code == 2 and "INTERACTIVE_DESKTOP_WINDOW collection or session start" in output, output


@pytest.mark.integration
def test_a_bad_desktop_guard_value_is_a_usage_error(project: Path, atc_tmp: Path) -> None:
    run = pytest_in(project, ATC_DESKTOP_GUARD="yes")
    assert run.returncode == 4 and "DESKTOP_GUARD_INVALID" in run.stdout + run.stderr


SANDBOX = ("S-1-5-21-11-22-33-44", "S-1-5-21-11-22-33-55")
RESTRICTED_CHILD = """import os, sys
from pathlib import Path
from atc_testkit import private_directory
if sys.argv[2] == "install":
    assert private_directory.install()
outer = Path(sys.argv[1]) / sys.argv[2]
try:
    outer.mkdir(mode=0o700)
    (outer / "inner").mkdir(mode=0o700)
    (outer / "inner/file.txt").write_text("x")
    names = os.listdir(outer / "inner")
except PermissionError:
    sys.exit(5)
sys.exit(0 if names == ["file.txt"] else 6)
"""


INSTALLING_CONFTEST = """import os
from atc_testkit import private_directory
made = []
def install():
    python = os.mkdir
    def mkdir(path, mode=0o777, *, dir_fd=None):
        made.append(os.path.realpath(path))
        return python(path, mode, dir_fd=dir_fd)
    os.mkdir = mkdir
    return True
private_directory.install = install
pytest_plugins = ("atc_testkit.plugin",)
"""
INSTALLED_TEST = """import os
import pytest
import conftest

@pytest.mark.unit
def test_the_base_directory_is_made_by_the_replacement(tmp_path_factory):
    assert os.path.realpath(tmp_path_factory.getbasetemp()) in conftest.made
"""


@pytest.mark.integration
@pytest.mark.parametrize("workers", ["0", "2"])
def test_the_plugin_installs_before_a_base_directory_is_made(project: Path, tmp_path: Path, workers: str) -> None:
    (project / "conftest.py").write_text(INSTALLING_CONFTEST, encoding="utf-8")
    (project / "tests/test_a.py").write_text(INSTALLED_TEST, encoding="utf-8")
    run = pytest_in(project, "-n", workers, "--basetemp", str(tmp_path / "base"))
    assert run.returncode == 0 and "1 passed" in run.stdout, run.stdout + run.stderr


@pytest.mark.unit
def test_the_descriptor_of_a_private_directory() -> None:
    assert private_directory.descriptor("S-1-5-21-9-9-9-1001", SANDBOX) == (
        "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;S-1-5-21-9-9-9-1001)"
        "(A;OICI;0x1301ff;;;S-1-5-21-11-22-33-44)(A;OICI;0x1301ff;;;S-1-5-21-11-22-33-55)")


def token(monkeypatch, restricting: list[str]) -> None:
    sids = {private_directory.TOKEN_USER: ["S-1-5-21-9-9-9-1001"],
            private_directory.TOKEN_GROUPS: ["S-1-5-21-9-9-9-513", "S-1-1-0"],
            private_directory.TOKEN_RESTRICTED_SIDS: restricting}
    monkeypatch.setattr(private_directory, "_token_sids", sids.__getitem__)
    monkeypatch.setattr(private_directory.os, "name", "nt")


@pytest.mark.unit
def test_only_the_sids_of_the_sandbox_itself_are_granted(monkeypatch) -> None:
    token(monkeypatch, [SANDBOX[0], "S-1-5-21-9-9-9-513", "S-1-5-21-9-9-9-1001", "S-1-5-5-0-4711", "S-1-1-0"])
    found = private_directory.sandbox_sids()
    monkeypatch.undo()
    assert found == (SANDBOX[0],)


@pytest.mark.unit
def test_without_a_sandbox_os_mkdir_stays(monkeypatch) -> None:
    before = os.mkdir
    monkeypatch.setattr(os, "mkdir", before)
    monkeypatch.setattr(private_directory, "sandbox_sids", lambda: ())
    assert private_directory.install() is False and os.mkdir is before


@pytest.mark.unit
def test_a_token_that_cannot_be_read_leaves_os_mkdir(monkeypatch) -> None:
    def refused(_kind: int) -> list[str]:
        raise PermissionError(13, "no")

    before = os.mkdir
    monkeypatch.setattr(os, "mkdir", before)
    monkeypatch.setattr(private_directory, "_token_sids", refused)
    assert private_directory.sandbox_sids() == ()
    monkeypatch.setattr(private_directory, "sandbox_sids", lambda: SANDBOX)
    assert private_directory.install() is False and os.mkdir is before


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows access lists")
@pytest.mark.parametrize("kind", [str, Path, os.fsencode])
def test_the_replacement_fails_as_pythons_own(tmp_path: Path, kind, monkeypatch) -> None:
    """In every language of Windows: `ctypes` keeps the full stop of an English message, which Python drops."""
    import ctypes
    monkeypatch.setattr(ctypes, "FormatError", lambda _code=None: "It is there already. ")
    user, = private_directory._token_sids(private_directory.TOKEN_USER)
    replacement = private_directory._mkdir(private_directory.descriptor(user, SANDBOX), os.mkdir)
    (tmp_path / "there").mkdir()
    for name in ("there", "absent/below"):
        path = kind(tmp_path / name)
        raised = []
        for mkdir in (os.mkdir, replacement):
            with pytest.raises(OSError) as error:
                mkdir(path, 0o700)
            raised.append((type(error.value), error.value.filename, error.value.strerror, error.value.winerror,
                           error.value.errno))
        assert raised[0] == raised[1]
    replacement(kind(tmp_path / "made"), 0o700)
    listed = subprocess.run(["icacls", str(tmp_path / "made")], capture_output=True, text=True, errors="replace",
                            check=True, stdin=subprocess.DEVNULL).stdout
    assert all(f"{sid}:(OI)(CI)(M,DC)" in listed for sid in SANDBOX), listed
    with pytest.raises(ValueError, match="null"):
        replacement(kind(tmp_path / "cut\0short"), 0o700)
    assert not (tmp_path / "cut").exists()
    replacement(kind(tmp_path / "plain"))
    assert (tmp_path / "plain").is_dir()


def restricted(command: list[str], sandbox: str) -> int:
    """The exit code of ``command`` under this process's token, restricted for writes to ``sandbox``, the logon SID and
    Everyone, as Codex's sandbox restricts it."""
    import ctypes
    from ctypes import wintypes

    class SidAndAttributes(ctypes.Structure):
        _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]

    class StartupInfo(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("names", wintypes.LPWSTR * 3), ("numbers", wintypes.DWORD * 8),
                    ("shows", wintypes.WORD * 2), ("reserved", ctypes.c_void_p), ("handles", wintypes.HANDLE * 3)]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE), ("ids", wintypes.DWORD * 2)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    security.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    security.CreateRestrictedToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(SidAndAttributes), ctypes.POINTER(wintypes.HANDLE)]
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    security.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL),
                                                   ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
    security.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    security.CreateProcessAsUserW.argtypes = [
        wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
        wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(StartupInfo),
        ctypes.POINTER(ProcessInformation)]

    def checked(result: int) -> None:
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())

    write_restricted, all_access, detached, default_dacl, seconds = 0x8, 0xF01FF, 0x8, 6, 60
    logon = [sid for sid in private_directory._token_sids(private_directory.TOKEN_GROUPS) if sid.startswith("S-1-5-5-")]
    names = [sandbox, *logon, "S-1-1-0"]
    entries = (SidAndAttributes * len(names))()
    own, limited, objects = wintypes.HANDLE(), wintypes.HANDLE(), ctypes.c_void_p()
    try:
        for entry, name in zip(entries, names, strict=True):
            pointer = ctypes.c_void_p()
            checked(security.ConvertStringSidToSidW(name, ctypes.byref(pointer)))
            entry.sid = pointer.value
        checked(security.OpenProcessToken(kernel.GetCurrentProcess(), all_access, ctypes.byref(own)))
        checked(security.CreateRestrictedToken(own, write_restricted, 0, None, 0, None, len(names), entries,
                                               ctypes.byref(limited)))
        # the objects the child makes for itself admit the sandbox, or it cannot start
        user, = private_directory._token_sids(private_directory.TOKEN_USER)
        checked(security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            f"D:(A;;GA;;;SY)(A;;GA;;;{user})(A;;GA;;;{sandbox})", 1, ctypes.byref(objects), None))
        dacl, present, defaulted = ctypes.c_void_p(), wintypes.BOOL(), wintypes.BOOL()
        checked(security.GetSecurityDescriptorDacl(objects, ctypes.byref(present), ctypes.byref(dacl),
                                                   ctypes.byref(defaulted)))
        checked(security.SetTokenInformation(limited, default_dacl, ctypes.byref(dacl), ctypes.sizeof(dacl)))
        startup, started = StartupInfo(), ProcessInformation()
        startup.cb = ctypes.sizeof(startup)
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
        checked(security.CreateProcessAsUserW(limited, None, line, None, None, False, detached, None, None,
                                              ctypes.byref(startup), ctypes.byref(started)))
        try:
            if kernel.WaitForSingleObject(started.process, seconds * 1000) != 0:
                kernel.TerminateProcess(started.process, 1)
                raise TimeoutError(f"{command[0]} ran longer than {seconds} s")
            code = wintypes.DWORD()
            checked(kernel.GetExitCodeProcess(started.process, ctypes.byref(code)))
            return code.value
        finally:
            kernel.CloseHandle(started.process)
            kernel.CloseHandle(started.thread)
    finally:
        for handle in (own, limited):
            if handle:
                kernel.CloseHandle(handle)
        for memory in (objects, *(entry.sid for entry in entries)):
            kernel.LocalFree(memory)


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows restricted tokens")
def test_a_restricted_process_uses_the_private_directory_it_makes(tmp_path: Path) -> None:
    place = tmp_path / "place"
    user, = private_directory._token_sids(private_directory.TOKEN_USER)
    private_directory._mkdir(private_directory.descriptor(user, SANDBOX[:1]), os.mkdir)(place, 0o700)
    script = place / "child.py"
    script.write_text(RESTRICTED_CHILD, encoding="utf-8")
    codes = {way: restricted([sys.executable, str(script), str(place), way], SANDBOX[0]) for way in ("plain", "install")}
    assert codes == {"plain": 5, "install": 0}
