"""docs/TESTKIT.md § Processor use."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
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
                 refused: set[int] = frozenset(), untimed: set[int] = frozenset(), outside: set[int] = frozenset()):
        self.listed, self.created, self.closed, self.refused = listed, created, set(closed), set(refused)
        self.untimed, self.outside = set(untimed), set(outside)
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

    def IsProcessInJob(self, handle, _job, inside):
        inside._obj.value = handle not in self.outside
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


PORT, JOB, OWNER = 500, 99, ctypes.c_void_p(-1).value


class FakePort(FakeKernel):
    """A kernel whose Job reports to a port: each wait takes the next of ``answers``, a ``(message, pid)`` or an
    error number, and once they are used up blocks until a message is posted. The port's calls are functions in
    attributes, since the sweeper sets ``argtypes`` on them, which a bound method refuses."""

    def __init__(self, answers: list = (), *, made: bool = True, associated: bool = True, **options):
        super().__init__(options.pop("listed", []), options.pop("created", {}), **options)
        self.log: list = []
        self.opened: list[int] = []
        self.waits, self.error, answers = 0, 0, list(answers)
        self.reached, self.posted = threading.Condition(), threading.Event()

        def create(_file, _port, _key, _threads):
            return PORT if made else None

        def associate(job, information, association, size):
            assert (job, information, size) == (JOB, cores.COMPLETION_PORT, ctypes.sizeof(association._obj))
            assert association._obj.CompletionPort == PORT
            self.log.append("associate")
            return associated

        def wait(port, message, _key, pid, _milliseconds):
            assert port == PORT
            with self.reached:
                self.waits += 1
                self.reached.notify_all()
            if not answers:
                assert self.posted.wait(60)
                return 1
            answer = answers.pop(0)
            if isinstance(answer, int):
                self.error = answer
                return 0
            message._obj.value, pid._obj.value = answer
            return 1

        def post(port, _message, _key, _overlapped):
            assert port == PORT
            self.posted.set()
            return 1

        self.CreateIoCompletionPort, self.SetInformationJobObject = create, associate
        self.GetQueuedCompletionStatus, self.PostQueuedCompletionStatus = wait, post

    def QueryInformationJobObject(self, *call):
        with self.reached:
            self.log.append("list")
            self.reached.notify_all()
        return super().QueryInformationJobObject(*call)

    def OpenProcess(self, access, inherit, pid):
        self.opened.append(pid)
        return super().OpenProcess(access, inherit, pid)

    def CloseHandle(self, handle):
        super().CloseHandle(handle)
        self.log.append(("close", handle))

    def until(self, reached) -> None:
        with self.reached:
            assert self.reached.wait_for(reached, 30), (self.waits, self.log)


def swept(monkeypatch: pytest.MonkeyPatch, kernel: FakePort, reached) -> None:
    """Run a sweeper on ``kernel`` until ``reached()`` holds, then stop it."""
    monkeypatch.setattr(cores, "_kernel", lambda: kernel)
    monkeypatch.setattr(cores.ctypes, "get_last_error", lambda: kernel.error)
    sweeper = cores.Sweeper(JOB)
    sweeper.start()
    thread = sweeper._thread
    try:
        kernel.until(reached)
    finally:
        sweeper.stop()
    assert not thread.is_alive()


@windows
@pytest.mark.unit
def test_a_timed_out_wait_keeps_the_port(monkeypatch: pytest.MonkeyPatch) -> None:
    kernel = FakePort([cores.WAIT_TIMEOUT], listed=[10], created={10: 1})
    swept(monkeypatch, kernel, lambda: kernel.waits == 2)
    assert kernel.log[:2] == ["associate", "list"]
    assert kernel.opted == [OWNER, 10]
    assert kernel.log.count(("close", PORT)) == 1 and kernel.log[-1] == ("close", PORT)


@windows
@pytest.mark.unit
def test_a_failed_wait_leaves_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cores, "SWEEP_SECONDS", 0.05)
    kernel = FakePort([6])
    swept(monkeypatch, kernel, lambda: kernel.waits == 1 and kernel.log.count("list") >= 3)
    assert kernel.waits == 1 and kernel.log[-1] == ("close", PORT)


@windows
@pytest.mark.unit
def test_a_notice_for_an_ended_or_foreign_process_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    notices = [(cores.NEW_PROCESS, pid) for pid in (10, 11, 12)]
    kernel = FakePort(notices, created={11: 1, 12: 1}, closed={10}, outside={11})
    swept(monkeypatch, kernel, lambda: kernel.waits == 4)
    assert kernel.opened == [10, 11, 12] and kernel.opted == [OWNER, 12]


@windows
@pytest.mark.unit
def test_other_messages_declare_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    kernel = FakePort([(7, 10)], created={10: 1})
    swept(monkeypatch, kernel, lambda: kernel.waits == 2)
    assert kernel.opened == []


@windows
@pytest.mark.unit
def test_start_declares_the_calling_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """``FakePort`` has no priority call: one would raise."""
    kernel = FakePort()
    swept(monkeypatch, kernel, lambda: kernel.waits == 1)
    assert kernel.opted == [OWNER]


@windows
@pytest.mark.unit
@pytest.mark.parametrize("kernel", [
    pytest.param(lambda: FakePort(made=False), id="not made"),
    pytest.param(lambda: FakePort(associated=False), id="not associated"),
    pytest.param(lambda: FakeKernel([], {}), id="call missing"),
])
def test_a_job_without_a_port_is_still_swept(monkeypatch: pytest.MonkeyPatch, kernel) -> None:
    kernel = kernel()
    kernel.listed, kernel.created = [10], {10: 1, 11: 1}
    monkeypatch.setattr(cores, "SWEEP_SECONDS", 0.05)
    monkeypatch.setattr(cores, "_kernel", lambda: kernel)

    def declared(pid: int) -> bool:
        deadline = time.monotonic() + 30
        while pid not in kernel.opted and time.monotonic() < deadline:
            time.sleep(0.01)
        return pid in kernel.opted

    sweeper = cores.Sweeper(JOB)
    sweeper.start()
    try:
        assert sweeper._port is None
        assert declared(10)
        kernel.listed = [10, 11]
        assert declared(11)
    finally:
        sweeper.stop()
    assert kernel.opted == [OWNER, 10, 11]
    assert getattr(kernel, "waits", 0) == 0


WAITING_TREE = """
import os, pathlib, subprocess, sys, time
own, go = pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
if sys.argv[1] == "parent":
    subprocess.Popen([sys.executable, __file__, "grandchild", *sys.argv[2:]], creationflags=0x08000000).wait()
else:
    own.with_suffix(".new").write_text(str(os.getpid()), encoding="ascii")
    own.with_suffix(".new").replace(own)
    deadline = time.monotonic() + 60
    while not go.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
"""
"""A grandchild that writes its process ID and stays until told to go."""


@windows
@pytest.mark.integration
@pytest.mark.parametrize("nested", [False, True])
def test_a_notice_declares_a_process_before_the_next_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                           nested: bool) -> None:
    """Only a notice can put the grandchild among the seen: the sole sweep ends before its parent runs. With
    ``nested`` it sits in a second Job inside, and the outer Job's sweeper is asked."""
    from atc_testkit import children, workers
    monkeypatch.setattr(cores, "SWEEP_SECONDS", 60)
    first, sweep = threading.Event(), cores.Sweeper.sweep

    def counted(self, kernel) -> None:
        sweep(self, kernel)
        first.set()

    monkeypatch.setattr(cores.Sweeper, "sweep", counted)
    script, own, go = tmp_path / "tree.py", tmp_path / "pid", tmp_path / "go"
    script.write_text(WAITING_TREE, encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(script), "parent", str(own), str(go)], stdin=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW | 0x4)  # CREATE_SUSPENDED
    jobs = [workers.StageJob(process)]
    try:
        sweeper = jobs[0].sweeper
        assert first.wait(30)
        if nested:
            jobs.append(workers.StageJob(process))
        children._resume(process)
        deadline = time.monotonic() + 20
        while not own.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        grandchild = int(own.read_text(encoding="ascii"))
        while grandchild not in {pid for pid, _ in sweeper._seen.copy()} and time.monotonic() < deadline:
            time.sleep(0.05)
        assert grandchild in {pid for pid, _ in sweeper._seen.copy()}
        go.touch()
        assert process.wait(timeout=60) == 0
    finally:
        for job in reversed(jobs):
            job.terminate()
            job.close()


@windows
@pytest.mark.integration
def test_stop_ends_the_wait_for_notices(monkeypatch: pytest.MonkeyPatch) -> None:
    from atc_testkit import children, workers
    monkeypatch.setattr(cores, "SWEEP_SECONDS", 60)
    waiting, notice = threading.Event(), cores.Sweeper._notice

    def announced(self, *call) -> bool:
        waiting.set()
        return notice(self, *call)

    monkeypatch.setattr(cores.Sweeper, "_notice", announced)
    process = subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW | 0x4)
    job = workers.StageJob(process)
    try:
        thread = job.sweeper._thread
        assert waiting.wait(30)
        started = time.monotonic()
        job.sweeper.stop()
        assert time.monotonic() - started < 10 and not thread.is_alive()
        children._resume(process)
    finally:
        job.terminate()
        job.close()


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
def test_a_job_is_removed_from_the_pacer_before_it_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    from atc_testkit import pace, workers
    calls = []
    pacer = SimpleNamespace(add=lambda job: calls.append(("add", job)) or "held",
                            remove=lambda held: calls.append(("remove", held)))
    monkeypatch.setattr(pace, "_CURRENT", pacer)
    monkeypatch.setattr(workers, "_kill_on_close_job", lambda _handle: 1234)
    monkeypatch.setattr(workers, "_process_handle", lambda _process: 1)
    monkeypatch.setattr(workers, "_job_peak", lambda _handle: None)
    monkeypatch.setattr(workers.cores, "Sweeper", lambda _handle: SimpleNamespace(start=lambda: None, stop=lambda: None))
    monkeypatch.setattr(ctypes.windll.kernel32, "CloseHandle", lambda handle: calls.append(("close", handle)))
    job = workers.StageJob(object())
    job.close()
    job.close()
    assert calls == [("add", 1234), ("remove", "held"), ("close", 1234)]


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


# The processors of a low pace

def machine(*kinds: tuple[int, int, int], group: int = 0) -> list[cores.Processor]:
    """Processors in order; each of ``kinds`` is how many cores, of how many processors each, of which class."""
    found: list[cores.Processor] = []
    for count, threads, efficiency in kinds:
        for _ in range(count):
            core = len(found)
            found += [cores.Processor(group, core + thread, core, efficiency) for thread in range(threads)]
    return found


@pytest.mark.unit
@pytest.mark.parametrize(("processors", "expected"), [
    (machine((2, 2, 1), (4, 1, 0)), cores.Masks(0b1111_1111, 0b1111_0000)),
    (machine((2, 1, 2), (2, 1, 1), (2, 1, 0)), cores.Masks(0b11_1111, 0b11_1100)),  # every slower kind
    (machine((8, 2, 0)), cores.Masks(0xFFFF, 0xFC00)),  # the last third of equal cores, rounded up, whole cores
    (machine((4, 1, 0)), cores.Masks(0b1111, 0b1100)),
    (machine((3, 2, 0)), None),
    (machine((4, 1, 0)) + machine((4, 1, 0), group=1), None),
    ([], None),
], ids=["efficiency cores", "three kinds", "equal cores", "four cores", "three cores", "two groups", "not read"])
def test_the_low_mask(processors: list[cores.Processor], expected: cores.Masks | None) -> None:
    assert cores.split(processors) == expected


AFFINITY = """
import ctypes, sys
from ctypes import wintypes
from atc_testkit import cores
kernel = ctypes.WinDLL("kernel32")
kernel.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
assert kernel.SetProcessAffinityMask(-1, int(sys.argv[1]))
print(cores.own_mask(), cores.masks(), cores.movable())
"""


@pytest.fixture
def masks() -> cores.Masks:
    found = cores.masks()
    if found is None or cores.own_mask() != found.full:
        pytest.skip("this machine or this process has no processors to move work to")
    return found


@windows
@pytest.mark.integration
def test_a_confined_process_reads_the_same_masks_and_moves_nothing(masks: cores.Masks) -> None:
    done = subprocess.run([sys.executable, "-c", AFFINITY, str(masks.low)], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    assert done.stdout.strip() == f"{masks.low} {masks} False", done.stderr


def affinity(pid: int) -> int:
    """The processors the process ``pid`` may use; 0 once it has ended."""
    from ctypes import wintypes
    kernel = cores._kernel()
    kernel.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(ctypes.c_size_t)] * 2]
    handle = kernel.OpenProcess(cores.QUERY_LIMITED, False, pid)
    own, system = ctypes.c_size_t(), ctypes.c_size_t()
    try:
        return own.value if handle and kernel.GetProcessAffinityMask(handle, ctypes.byref(own), ctypes.byref(system)) else 0
    finally:
        kernel.CloseHandle(handle)


NESTING = """
import subprocess, sys, time
from atc_testkit import children, workers
if sys.argv[1:]:
    print("INNER", flush=True)
    time.sleep(120)
process = subprocess.Popen([sys.executable, __file__, "inner"], stdout=sys.stdout, creationflags=0x08000004)
job = workers.StageJob(process)
assert job.handle is not None
children._resume(process)
time.sleep(120)
"""


@windows
@pytest.mark.integration
def test_a_running_and_a_nested_process_move_and_return(tmp_path: Path, masks: cores.Masks) -> None:
    """The tree holds a Job of its own; every member moves at once, also with the sweeper at work."""
    from atc_testkit import children, workers
    script = tmp_path / "nesting.py"
    script.write_text(NESTING, encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               text=True, creationflags=subprocess.CREATE_NO_WINDOW | 0x4)  # CREATE_SUSPENDED
    job = workers.StageJob(process)
    try:
        children._resume(process)
        assert process.stdout.readline() == "INNER\n" and job.sweeper is not None
        members = cores.members(cores._kernel(), job.handle)
        assert len(members) >= 2 and {affinity(pid) for pid in members} == {masks.full}
        for mask in (masks.low, masks.full):
            assert cores.confine(job.handle, mask)
            assert {affinity(pid) for pid in members} == {mask}
    finally:
        job.terminate()
        job.close()
        process.wait()
        process.stdout.close()


HOLDING = """
import subprocess, sys, time
from atc_testkit import cores, workers
process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], creationflags=0x08000000)
job = workers.StageJob(process)
assert cores.confine(job.handle, int(sys.argv[1]))
print(process.pid, flush=True)
time.sleep(120)
"""


@windows
@pytest.mark.integration
def test_a_job_still_ends_its_tree_after_its_affinity_was_set(masks: cores.Masks) -> None:
    holder = subprocess.Popen([sys.executable, "-c", HOLDING, str(masks.low)], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
    held = int(holder.stdout.readline())
    assert affinity(held) == masks.low
    holder.kill()
    holder.wait()
    holder.stdout.close()
    deadline = time.monotonic() + 20
    while affinity(held) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert affinity(held) == 0


@windows
@pytest.mark.unit
def test_a_priority_flag_is_given_only_by_a_normal_process(monkeypatch: pytest.MonkeyPatch) -> None:
    for own, expected in ((cores.NORMAL, BELOW_NORMAL), (IDLE, 0), (ABOVE_NORMAL, 0), (BELOW_NORMAL, 0)):
        monkeypatch.setattr(cores, "_kernel", lambda own=own: SimpleNamespace(
            GetPriorityClass=type("Call", (), {"__call__": lambda self, process: own})()))
        assert cores.below_normal() == expected
