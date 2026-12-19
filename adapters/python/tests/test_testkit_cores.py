"""docs/TESTKIT.md § Processor use."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from atc_testkit import cores

windows = pytest.mark.skipif(os.name != "nt", reason="only Windows holds a process to the efficiency cores")
BELOW_NORMAL, IDLE, ABOVE_NORMAL = 0x4000, 0x40, 0x8000
OPTED_OUT = [1, 0]
"""``ControlMask`` and ``StateMask`` of a process that opted out; both are 0 in one that made no call."""
STATE = """
import ctypes
from ctypes import wintypes
kernel = ctypes.WinDLL("kernel32")
kernel.GetCurrentProcess.restype = wintypes.HANDLE
kernel.GetPriorityClass.argtypes = [wintypes.HANDLE]
kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel.GetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]

def state():
    process = kernel.GetCurrentProcess()
    throttling = (wintypes.ULONG * 3)(1, 0, 0)
    assert kernel.GetProcessInformation(process, 4, throttling, ctypes.sizeof(throttling))
    return [kernel.GetPriorityClass(process), [throttling[1], throttling[2]]]
"""
PROJECT_CONFTEST = STATE + """
import json, os, pathlib
pytest_plugins = ("atc_testkit.plugin",)

def pytest_sessionfinish(session):
    name = os.environ.get("PYTEST_XDIST_WORKER", "controller")
    (pathlib.Path(__file__).parent / f"{name}.json").write_text(json.dumps(state()), encoding="utf-8")
"""
CLAIM_AT = STATE + """
import json, sys
from atc_testkit import cores
kernel.SetPriorityClass(kernel.GetCurrentProcess(), int(sys.argv[1]))
before = state()
print(json.dumps([before, cores.claim(), state()]))
"""


@windows
@pytest.mark.integration
def test_a_pytest_process_and_its_workers_opt_out(tmp_path: Path, atc_tmp: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "fixture-project"\nversion = "1"\n', encoding="utf-8")
    (tmp_path / "conftest.py").write_text(PROJECT_CONFTEST, encoding="utf-8")
    (tmp_path / "test_a.py").write_text("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    pass\n", encoding="utf-8")
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    run = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-n", "2"], cwd=tmp_path,
                         env=environment, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                         creationflags=subprocess.NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW)
    assert run.returncode == 0, run.stdout + run.stderr
    states = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.glob("*.json")}
    assert states == dict.fromkeys(("controller", "gw0", "gw1"), [BELOW_NORMAL, OPTED_OUT])


@windows
@pytest.mark.integration
@pytest.mark.parametrize("priority", [IDLE, ABOVE_NORMAL])
def test_a_priority_other_than_normal_stays(priority: int) -> None:
    """The child raises or lowers itself: a class above ``Normal`` does not pass a virtual environment's launcher.
    Inside a run's Job the sweeper may have opted the child out before it reads its state (§ Processor use)."""
    run = subprocess.run([sys.executable, "-c", CLAIM_AT, str(priority)], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    assert run.returncode == 0, run.stderr
    (before, before_state), claimed, after = json.loads(run.stdout)
    assert before == priority and before_state in ([0, 0], OPTED_OUT)
    assert (claimed, after) == (True, [priority, OPTED_OUT])


@windows
@pytest.mark.unit
def test_a_missing_call_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    lowered = []
    kernel = SimpleNamespace(GetCurrentProcess=lambda: -1, GetPriorityClass=lambda _process: cores.NORMAL,
                             SetPriorityClass=lambda *call: lowered.append(call))
    monkeypatch.setattr(cores.ctypes, "WinDLL", lambda _name, **_options: kernel)
    assert cores.claim() is False
    assert lowered == []


@pytest.mark.unit
def test_other_systems_make_no_call(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = []
    with monkeypatch.context() as patch:
        patch.setattr(cores.os, "name", "posix")
        patch.setattr(cores.ctypes, "WinDLL", loaded.append, raising=False)
        claimed = cores.claim()
    assert claimed is False
    assert loaded == []


TREE = STATE + """
import json, pathlib, subprocess, sys, time
if sys.argv[1] == "parent":
    subprocess.Popen([sys.executable, __file__, "grandchild", sys.argv[2]], creationflags=0x08000000).wait()
else:
    deadline = time.monotonic() + 20
    while state()[1] != [1, 0] and time.monotonic() < deadline:
        time.sleep(0.05)
    pathlib.Path(sys.argv[2]).write_text(json.dumps(state()[1]), encoding="utf-8")
"""
"""A parent that does not opt out starts a grandchild that reports its own state once opted out, or after 20 s."""


@windows
@pytest.mark.integration
def test_a_stage_jobs_grandchild_is_opted_out(tmp_path: Path) -> None:
    from atc_testkit import children, workers
    script, report = tmp_path / "tree.py", tmp_path / "state.json"
    script.write_text(TREE, encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(script), "parent", str(report)], stdin=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW | 0x4)  # CREATE_SUSPENDED
    job = workers.StageJob(process)
    try:
        assert job.sweeper is not None
        children._resume(process)
        assert process.wait(timeout=60) == 0
        assert json.loads(report.read_text(encoding="utf-8")) == OPTED_OUT
    finally:
        job.terminate()
        job.close()
    assert job.sweeper is None


class FakeKernel:
    """The calls a sweep makes, with process handles equal to their process IDs."""

    def __init__(self, listed: list[int], created: dict[int, int], closed: set[int] = frozenset(),
                 refused: set[int] = frozenset(), untimed: set[int] = frozenset()):
        self.listed, self.created, self.closed, self.refused = listed, created, set(closed), set(refused)
        self.untimed = set(untimed)
        self.opted: list[int] = []
        self.handles: list[int] = []

    def QueryInformationJobObject(self, _job, information, listing, size, _returned):
        assert information == cores.PROCESS_ID_LIST and size == ctypes.sizeof(listing)
        listing[0] = (len(self.listed) << 32) | len(self.listed)
        for slot, pid in enumerate(self.listed[:len(listing) - 1], 1):
            listing[slot] = pid
        return 1

    def OpenProcess(self, _access, _inherit, pid):
        return 0 if pid in self.closed else pid

    def GetProcessTimes(self, handle, created, *_times):
        if handle in self.untimed:
            return 0
        created._obj.value = self.created[handle]
        return 1

    def SetProcessInformation(self, handle, information, state, size):
        assert information == cores.POWER_THROTTLING and state._obj.ControlMask == 1 and state._obj.StateMask == 0
        handle = handle.value
        if handle in self.refused:
            return 0
        self.opted.append(handle)
        return 1

    def CloseHandle(self, handle):
        self.handles.append(handle)


@pytest.mark.unit
def test_a_sweep_opts_out_each_member_once_and_retries_what_failed() -> None:
    kernel = FakeKernel([10, 11, 12, 13], {10: 1, 11: 1, 12: 1, 13: 1}, closed={11}, refused={12}, untimed={13})
    sweeper = cores.Sweeper(99)
    sweeper.sweep(kernel)
    assert kernel.opted == [10] and kernel.handles == [10, 12, 13]
    kernel.closed, kernel.refused, kernel.untimed, kernel.listed = set(), set(), set(), [10, 11, 12]
    sweeper.sweep(kernel)
    assert kernel.opted == [10, 11, 12]
    sweeper.sweep(kernel)
    assert kernel.opted == [10, 11, 12]
    kernel.created[10] = 2  # the ID now names a new process
    sweeper.sweep(kernel)
    assert kernel.opted == [10, 11, 12, 10]


@windows
@pytest.mark.unit
def test_members_reads_the_jobs_process_ids() -> None:
    from atc_testkit import children, workers
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdin=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW | 0x4)
    job = workers.StageJob(process)
    try:
        assert cores.members(cores._kernel(), job.handle) == [process.pid]
        children._resume(process)
    finally:
        job.terminate()
        job.close()


@pytest.mark.unit
def test_a_jobs_listing_that_cannot_be_read_is_empty() -> None:
    class Refusing(FakeKernel):
        def QueryInformationJobObject(self, job, information, listing, size, returned):
            super().QueryInformationJobObject(job, information, listing, size, returned)
            return 0

    assert cores.members(Refusing([10, 11], {}), 99) == []
    assert cores.members(FakeKernel([10, 11], {}), 99) == [10, 11]


@pytest.mark.unit
def test_a_listing_longer_than_the_buffer_gives_what_the_buffer_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cores, "LISTED_MOST", 2)
    assert cores.members(FakeKernel([10, 11, 12, 13], {}), 99) == [10, 11]


@windows
@pytest.mark.unit
def test_stop_after_the_first_pass_returns_once_the_thread_has_ended_and_twice_does_nothing(
        monkeypatch: pytest.MonkeyPatch) -> None:
    passes, swept = [], threading.Event()

    def sweep(_self, _kernel) -> None:
        passes.append(1)
        swept.set()

    monkeypatch.setattr(cores, "_kernel", lambda: object())
    monkeypatch.setattr(cores.Sweeper, "sweep", sweep)
    sweeper = cores.Sweeper(5)
    sweeper.start()
    thread = sweeper._thread
    assert swept.wait(30)
    sweeper.stop()
    assert thread is not None and not thread.is_alive() and sweeper._thread is None
    count = len(passes)
    sweeper.stop()
    assert len(passes) == count
    cores.Sweeper(6).stop()


@windows
@pytest.mark.unit
def test_a_sweeper_stopped_at_once_still_makes_its_first_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    passes = []
    monkeypatch.setattr(cores, "_kernel", lambda: object())
    monkeypatch.setattr(cores.Sweeper, "sweep", lambda _self, _kernel: passes.append(1))
    sweeper = cores.Sweeper(5)
    sweeper._stop.set()
    sweeper.start()
    sweeper.stop()
    assert passes == [1]


@windows
@pytest.mark.unit
def test_a_stage_job_that_cannot_be_made_starts_no_sweeper(monkeypatch: pytest.MonkeyPatch) -> None:
    from atc_testkit import workers

    def refuse(_handle):
        raise OSError("no Job")

    started = []
    monkeypatch.setattr(workers, "_process_handle", lambda _process: 1)
    monkeypatch.setattr(workers, "_kill_on_close_job", refuse)
    monkeypatch.setattr(workers.cores, "Sweeper", lambda handle: started.append(handle))
    job = workers.StageJob(object())
    assert (job.handle, job.sweeper, started) == (None, None, [])
    job.close()


@pytest.mark.unit
def test_other_systems_start_no_sweeper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cores, "os", SimpleNamespace(name="posix"))
    sweeper = cores.Sweeper(5)
    sweeper.start()
    assert sweeper._thread is None
    assert cores.opt_out(5) is False


@windows
@pytest.mark.unit
def test_a_stage_job_stops_its_sweeper_before_it_closes_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    from atc_testkit import workers
    calls = []

    class Recorder:
        def __init__(self, handle):
            calls.append(("sweeper", handle))

        def start(self):
            calls.append("start")

        def stop(self):
            calls.append("stop")

    monkeypatch.setattr(workers, "_kill_on_close_job", lambda _handle: 1234)
    monkeypatch.setattr(workers, "_process_handle", lambda _process: 1)
    monkeypatch.setattr(workers, "_job_peak", lambda _handle: None)
    monkeypatch.setattr(workers.cores, "Sweeper", Recorder)
    monkeypatch.setattr(ctypes.windll.kernel32, "CloseHandle", lambda handle: calls.append(("close", handle)))
    job = workers.StageJob(object())
    job.close()
    assert calls == [("sweeper", 1234), "start", "stop", ("close", 1234)]


@windows
@pytest.mark.unit
def test_a_childs_opt_out_comes_before_it_resumes(monkeypatch: pytest.MonkeyPatch) -> None:
    from atc_testkit import children
    order = []
    resume = children._resume
    monkeypatch.setattr(cores, "opt_out", lambda handle: order.append(("opt_out", handle)) or True)
    monkeypatch.setattr(children, "_resume", lambda process: order.append(("resume", int(process._handle)))
                        or resume(process))
    process = children.start([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL)
    process.wait(timeout=60)
    assert [step for step, _ in order] == ["opt_out", "resume"] and order[0][1] == order[1][1]


@windows
@pytest.mark.integration
def test_a_child_the_testkit_starts_runs_opted_out(tmp_path: Path) -> None:
    from atc_testkit import children
    script = tmp_path / "state.py"
    script.write_text(STATE + "\nimport json\nprint(json.dumps(state()[1]))\n", encoding="utf-8")
    # the base interpreter, since a virtual environment's launcher runs the interpreter as its own child
    process = children.start([sys._base_executable, "-I", str(script)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, text=True)
    out, _ = process.communicate(timeout=60)
    assert json.loads(out) == OPTED_OUT
