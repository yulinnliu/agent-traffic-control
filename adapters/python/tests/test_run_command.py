"""`atc run` (docs/WORKFLOW.md § Sharing the host): its refusals, its lines, its exit code and the end of its tree."""
from __future__ import annotations

from functools import partial
import json
import os
from pathlib import Path
import socket
import sys
import time

import pytest

from atc_testkit import children, host, stages, workers
import cli_conventions
import run_command
from host_setup import GIB, WAITS, clock_the_waits_move, need, registered, serving, stopped_clock
from test_tooling import make_workspace, run_git

pytestmark = pytest.mark.integration
TASK = "DEMO-0001"
SETTLE = 30.0
SCRIPTS = str(Path(run_command.__file__).parent)


@pytest.fixture
def root(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    root, project = make_workspace(tmp_path, tmp_path_factory, committed=True)
    with (project / "AGENTS.md").open("a", encoding="utf-8") as handle:
        handle.write("\n## Task records\n\n- Task prefix: DEMO\n")
    run_git(project, "commit", "-q", "-am", "declare the prefix")
    return root


@pytest.fixture
def pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "run"
    monkeypatch.setenv(workers.POOL_DIRECTORY, str(directory))
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(stages, "most_host_workers", lambda: 4)
    monkeypatch.setattr(workers, "POLL_SECONDS", 0.05)
    config = tmp_path / "waits.toml"
    config.write_text(WAITS, encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: config)
    return directory


def run(root: Path, *options: str, command: tuple[str, ...] = ("-c", "pass"), memory: str = "1",
        minutes: str = "10", task: str = TASK) -> int:
    return run_command.main([task, "--memory", memory, "--minutes", minutes, *options, "--", sys.executable, *command],
                            root=root)


def record(pool: Path) -> dict:
    [line] = (pool / host.RECORD_FILE).read_text(encoding="utf-8").splitlines()
    return json.loads(line)


@pytest.mark.parametrize("code", [0, 1, 3, 124])
def test_the_commands_code_and_output_pass_through(root: Path, pool: Path, capfd: pytest.CaptureFixture[str],
                                                   code: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "claim", partial(host.claim, clock=stopped_clock))
    assert run(root, command=("-c", f"import sys; print('its output'); sys.exit({code})")) == code
    out, err = capfd.readouterr()
    assert out.strip() == "its output"
    start, end = err.splitlines()
    assert start == "START host: waited 0s"
    assert end.startswith(f"END host: exit {code} after ") and " (expected 10), memory " in end
    found = record(pool)
    assert (found["project"], found["task"], found["kind"], found["exit"]) == ("demo", TASK, "run", code)
    assert (found["memory"], found["processors"], found["gpu_memory"], found["minutes"]) == (GIB, 1, 0, 10)
    assert found["server"] is None
    assert found["stopped"] is None and found["seconds"] >= 0 and found["behind"] == []


def test_the_command_runs_here_with_the_callers_environment(root: Path, pool: Path, tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch,
                                                            capfd: pytest.CaptureFixture[str]) -> None:
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    monkeypatch.setenv("CALLER_SAYS", "yes")
    assert run(root, command=("-c", "import os; print(os.getcwd(), os.environ['CALLER_SAYS'])")) == 0
    assert capfd.readouterr().out.strip() == f"{os.path.realpath(here)} yes"


def test_a_code_above_31_bits_and_a_signal_pass_as_the_system_gives_them() -> None:
    assert run_command.passed_on(5) == 5
    if os.name == "nt":
        assert run_command.passed_on(0xC0000005) == 0xC0000005 - (1 << 32)
    else:
        assert run_command.passed_on(-9) == 137


@pytest.mark.parametrize(("options", "text"), [
    (["--memory", "0"], "expects a size in GiB above 0"), (["--memory", "1.25"], "expects a size in GiB above 0"),
    (["--memory", "x"], "expects a size in GiB above 0"), (["--memory", "0.0"], "expects a size in GiB above 0"),
    (["--minutes", "0"], "expects a whole number from 1"), (["--minutes", "1.5"], "expects a whole number from 1"),
    (["--processors", "0"], "expects a whole number from 1"), (["--processors", "4"], "more than the host's 3 test workers"),
    (["--memory", "65"], "--memory 65.0 is more than the machine's 64.0 GiB"),
    (["--gpu-memory", "17"], "--gpu-memory 17.0 is more than the 16.0 GiB of host_graphics_memory_gib"),
    (["--server", "0"], "expects a TCP port"), (["--server", "65536"], "expects a TCP port"),
    (["--server", "x"], "expects a TCP port"), (["--finish-by", "24:00"], "expects a local time of day"), (["--finish-by", "9:00"], "expects a local time of day"),
])
def test_a_value_that_no_wait_can_give_is_a_usage_error(root: Path, pool: Path, tmp_path: Path, options: list[str],
                                                        text: str, monkeypatch: pytest.MonkeyPatch,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / "config.toml"
    config.write_text(f"host_graphics_memory_gib = 16\n{WAITS}", encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: config)
    monkeypatch.setattr(workers, "total_memory", lambda: 64 * GIB)
    with pytest.raises(SystemExit) as stopped:
        run(root, *options)
    assert stopped.value.code == 2 and text in capsys.readouterr().err
    assert not (pool / workers.ROWS).exists()


def test_the_largest_values_are_taken(root: Path, pool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config.toml"
    config.write_text(f"host_graphics_memory_gib = 16\n{WAITS}", encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: config)
    monkeypatch.setattr(workers, "total_memory", lambda: 64 * GIB)
    assert run(root, "--processors", "3", "--gpu-memory", "16", memory="64") == 0
    found = record(pool)
    assert (found["memory"], found["processors"], found["gpu_memory"]) == (64 * GIB, 3, 16 * GIB)


def test_a_machine_whose_memory_is_unknown_refuses_no_claim(root: Path, pool: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workers, "total_memory", lambda: None)
    assert run(root, memory="999999") == 0


def test_the_commands_own_separator_is_passed_to_it(root: Path, pool: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert run(root, command=("-c", "import sys; print(sys.argv[1:])", "a", "--", "--memory", "x")) == 0
    assert capfd.readouterr().out.strip() == "['a', '--', '--memory', 'x']"


def test_the_program_is_the_one_on_the_callers_path_by_its_full_path(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    tool = tmp_path / "bin" / "onlyhere.exe"
    tool.parent.mkdir()
    tool.write_text("x", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    found = run_command.program("onlyhere.exe", {"PATH": "bin"})
    assert os.path.isabs(found) and os.path.samefile(found, tool)


@pytest.mark.parametrize("argv", [[TASK, "--memory", "1", "--minutes", "1"], [TASK, "--memory", "1", "--minutes", "1", "--"],
                                  [TASK, "--memory", "1", "--", "x"], [TASK, "--minutes", "1", "--", "x"]])
def test_a_command_memory_and_minutes_are_required(root: Path, argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        run_command.main(argv, root=root)
    assert stopped.value.code == 2 and "required" in capsys.readouterr().err


@pytest.mark.parametrize(("task", "token"), [("demo-1", "TASK_INVALID"), ("NOPE-0001", "UNKNOWN_TASK")])
def test_an_id_no_repository_owns_is_an_error(root: Path, pool: Path, task: str, token: str,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    assert run(root, task=task) == 2
    assert capsys.readouterr().err.startswith(f"ERROR {token} ")


def test_a_command_not_on_path_is_an_error(root: Path, pool: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_command.main([TASK, "--memory", "1", "--minutes", "1", "--", "draw"], root=root) == 2
    assert capsys.readouterr().err.splitlines() == [
        "ERROR COMMAND_NOT_FOUND draw is no program on PATH",
        'hint: name a program on PATH; a shell\'s own command needs its shell: pwsh -Command "..."']
    assert not (pool / host.RECORD_FILE).exists()


def test_a_program_the_system_cannot_start_is_an_error_and_ends_its_claim(
        root: Path, pool: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    broken = tmp_path / "broken.exe"
    broken.write_text("no program", encoding="utf-8")
    broken.chmod(0o755)
    assert run_command.main([TASK, "--memory", "1", "--minutes", "1", "--", str(broken)], root=root) == 2
    err = capsys.readouterr().err
    assert f"ERROR COMMAND_NOT_FOUND {broken} cannot be started: " in err and "END host" not in err
    assert record(pool)["stopped"] == "COMMAND_NOT_FOUND" and record(pool)["exit"] is None


def test_a_deadline_it_cannot_meet_stops_it(root: Path, pool: Path, monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    now = time.mktime((2030, 5, 1, 8, 55, 0, 0, 0, -1))
    monkeypatch.setattr(run_command.time, "time", lambda: now)
    assert run(root, "--finish-by", "09:00") == 1
    assert capsys.readouterr().err.splitlines() == [
        "STOP HOST_TOO_LATE: it needs 10 minutes and must end by 09:00; now it is 08:55",
        "hint: run it with a later --finish-by, or without one"]


def test_a_port_on_which_nothing_listens_stops_it(root: Path, pool: Path, capfd: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as bound:
        bound.bind(("127.0.0.1", 0))
        port = bound.getsockname()[1]
        assert run(root, "--server", str(port), command=("-c", "print('ran')")) == 1
    out, err = capfd.readouterr()
    assert out == "" and err.splitlines() == [
        f"STOP HOST_SERVER_NOT_FOUND: nothing listens on port {port} of this host",
        "hint: start the server first; leave --server out when the command starts it"]


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="the systems whose memory is read")
def test_a_named_server_is_in_the_lines_and_the_record(root: Path, pool: Path, capfd: pytest.CaptureFixture[str],
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "claim", partial(host.claim, clock=stopped_clock))
    with serving() as (port, _ask):
        assert run(root, "--server", str(port), command=("-c", "import time; time.sleep(1)")) == 0
    start, end = capfd.readouterr().err.splitlines()
    assert start == "START host: waited 0s" and end.endswith(f" of 1.0 GiB, the server on port {port} included")
    assert record(pool)["server"] == port and record(pool)["peak"] > 0


def test_the_widest_ports_are_taken() -> None:
    assert (cli_conventions.port("1"), cli_conventions.port("65535")) == (1, 65535)


@pytest.mark.parametrize(("clock", "now", "expected"), [
    ((9, 0), (1, 8, 55), (1, 9, 0)), ((9, 0), (1, 9, 0), (2, 9, 0)), ((0, 10), (31, 23, 50), (32, 0, 10))])
def test_a_clock_time_is_the_next_one(clock: tuple[int, int], now: tuple[int, int, int],
                                      expected: tuple[int, int, int]) -> None:
    def at(day: int, hour: int, minute: int) -> float:
        return time.mktime((2030, 5, day, hour, minute, 0, 0, 0, -1))
    assert run_command.next_time(clock, at(*now)) == at(*expected)


def test_a_wait_past_its_limit_stops_it(root: Path, pool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                        capsys: pytest.CaptureFixture[str]) -> None:
    defaults = host.settings
    monkeypatch.setattr(host, "settings", lambda *args: host.replace(defaults(*args), run_wait=0.2))
    monkeypatch.setattr(host, "claim", partial(host.claim, **clock_the_waits_move()))
    with registered(pool, need(gpu_memory=GIB)):
        assert run(root, "--gpu-memory", "1", command=("-c", "print('ran')")) == 1
    out, err = capsys.readouterr()
    wait, stop, hint = err.splitlines()
    assert wait.startswith("WAIT host: graphics card, in use; running: alpha ALPHA-0012 run, about ")
    assert stop.startswith("STOP HOST_WAIT_TIMEOUT: waited 0s for its start: graphics card, in use; running: alpha ")
    assert hint == "hint: run it again later; what runs and waits: atc host; to take the whole host: atc host --pace full" \
        and "ran" not in out


def test_inside_atc_run_it_is_refused(root: Path, pool: Path, monkeypatch: pytest.MonkeyPatch,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(host, "enclosing", lambda directory: host.Work("r", 4711, need(), 0.0))
    assert run(root) == 1
    assert capsys.readouterr().err.splitlines() == [
        f"STOP HOST_NESTED: atc run {TASK} is inside atc run of alpha ALPHA-0012, pid 4711",
        "hint: run it on its own; it waits for the host by itself"]


def test_an_unusable_pool_directory_is_refused_with_9(root: Path, pool: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pool.write_text("a file", encoding="utf-8")
    assert run(root) == 9
    assert "WORKER_POOL_UN" in capsys.readouterr().err.splitlines()[0]


# Its processes

TREE = """
import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(float(sys.argv[2]))
"""


def gone(pid: int) -> bool:
    deadline = time.monotonic() + SETTLE
    while time.monotonic() < deadline:
        if pid not in {process.pid for process in children.list_processes()}:
            return True
        time.sleep(0.1)
    return False


def test_what_the_command_leaves_running_ends_with_it(root: Path, pool: Path, tmp_path: Path) -> None:
    named = tmp_path / "pid"
    assert run(root, command=("-c", TREE, str(named), "0")) == 0
    assert gone(int(named.read_text()))


@pytest.mark.skipif(os.name != "nt", reason="elsewhere the process group is ended")
def test_a_command_without_a_job_is_ended_by_itself() -> None:
    process = children.start([sys.executable, "-c", "import time; time.sleep(120)"])
    job = workers.StageJob.__new__(workers.StageJob)
    job.handle = job.sweeper = job.held = None
    process.wait = lambda timeout=SETTLE, wait=process.wait: wait(timeout)
    run_command.end_tree(process, job)
    assert process.returncode is not None


def test_the_sampling_ends_before_the_tree_it_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    claim, ended = host.Claim(need()), []
    end = run_command.end_tree

    def end_tree(process: object, job: workers.StageJob) -> None:
        ended.append(claim._thread)
        end(process, job)
    monkeypatch.setattr(run_command, "end_tree", end_tree)
    assert run_command.run_command([sys.executable, "-c", "pass"], dict(os.environ), claim) == 0
    assert ended == [None] and claim.code == 0


INTERRUPTED = """
import _thread, sys, threading, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import run_command
from atc_testkit import card, host, stages, workers
workers.POLL_SECONDS = 0.05
card.present = lambda: False
if sys.argv[4] != "ends":
    run_command.END_SECONDS = 0.5
stages.host_config = lambda: Path(sys.argv[3])
def interrupt():
    while not Path(sys.argv[3]).exists():
        time.sleep(0.05)
    _thread.interrupt_main()
if sys.argv[4] == "wait":
    said = run_command.say
    def say(line):
        said(line)
        _thread.interrupt_main()
    run_command.say = say
else:
    threading.Thread(target=interrupt, daemon=True).start()
sys.exit(run_command.main(sys.argv[5:], root=Path(sys.argv[2])))
"""


@pytest.mark.parametrize("where", ["wait", "command"])
def test_an_interrupt_ends_the_wait_or_the_command_and_leaves_no_process(root: Path, pool: Path, tmp_path: Path,
                                                                         where: str) -> None:
    named = tmp_path / "pid"
    argv = [sys.executable, "-c", INTERRUPTED, SCRIPTS, str(root), str(named), where, TASK, "--memory", "1", "--minutes",
            "10", "--gpu-memory", "1", "--", sys.executable, "-c", TREE, str(named), "100"]
    if where == "wait":
        with registered(pool, need(gpu_memory=GIB)):
            done = children.run(argv, capture_output=True, text=True, timeout=60)
    else:
        done = children.run(argv, capture_output=True, text=True, timeout=60)
    lines = done.stderr.splitlines()
    assert done.returncode == 130, done.stderr
    assert "hint: run it again" == lines[-1]
    found = record(pool)
    assert found["stopped"] == "INTERRUPTED"
    if where == "wait":
        assert lines[0].startswith("WAIT host: ") and lines[-2] == "STOP INTERRUPTED: the command did not start"
        assert not named.exists() and found["seconds"] is None
    else:
        # behind what the command itself wrote: elsewhere than on Windows the interrupt reaches it too
        assert lines[-3].startswith("END host: exit ") and lines[-2] == "STOP INTERRUPTED: the command was ended"
        assert gone(int(named.read_text())) and found["seconds"] >= 0
    # the holder of the wait case may outlive its killed launcher for a moment, so only this command's row counts
    left = [json.loads(path.read_bytes()[:workers.ROW_BYTES])["project"] for path in (pool / workers.ROWS).glob("*.json")]
    assert "demo" not in left


ENDS = """
import signal, sys, time
from pathlib import Path
signal.signal(signal.SIGINT, signal.SIG_IGN)
Path(sys.argv[1]).write_text("")
time.sleep(4)
sys.exit(7)
"""


def test_an_interrupted_command_gets_time_to_end_by_itself(root: Path, pool: Path, tmp_path: Path) -> None:
    """The interrupt comes as soon as the command runs; it takes four more seconds and ends with its own code."""
    named = tmp_path / "runs"
    argv = [sys.executable, "-c", INTERRUPTED, SCRIPTS, str(root), str(named), "ends", TASK, "--memory", "1", "--minutes",
            "10", "--", sys.executable, "-c", ENDS, str(named)]
    done = children.run(argv, capture_output=True, text=True, timeout=60)
    assert done.returncode == 130, done.stderr
    assert done.stderr.splitlines()[1].startswith("END host: exit 7 after ")
    assert record(pool)["exit"] == 7 and record(pool)["stopped"] == "INTERRUPTED"


def test_the_types_give_bytes_a_number_and_a_time() -> None:
    assert cli_conventions.gib("4.5") == int(4.5 * GIB) and cli_conventions.whole_number("12") == 12
    assert cli_conventions.clock_time("23:59") == (23, 59)


PRIORITY = """
import ctypes, os, sys
from ctypes import wintypes
kernel = ctypes.WinDLL("kernel32")
kernel.GetCurrentProcess.restype = wintypes.HANDLE
kernel.GetPriorityClass.argtypes = [wintypes.HANDLE]
kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
if len(sys.argv) == 1:
    print(kernel.GetPriorityClass(kernel.GetCurrentProcess()), flush=True)
    sys.exit()
kernel.SetPriorityClass(kernel.GetCurrentProcess(), int(sys.argv[1]))
sys.path.insert(0, sys.argv[2])
import run_command
from atc_testkit import host
claim = host.Claim(host.Need(host.RUN, "alpha", "ALPHA-0012", 0, 1, False, 0, 1))
sys.exit(run_command.run_command([sys.executable, sys.argv[3]], dict(os.environ), claim))
"""


@pytest.mark.skipif(os.name != "nt", reason="Windows priority classes")
@pytest.mark.parametrize(("own", "expected"), [(0x20, 0x4000), (0x8000, 0x20)], ids=["normal", "above normal"])
def test_the_command_of_atc_run_is_below_normal(tmp_path: Path, own: int, expected: int) -> None:
    """Only from ``Normal``; a child of an ``AboveNormal`` process that is given no priority gets ``Normal``. An
    ``Idle`` one would get no processor beside busy test workers."""
    script = tmp_path / "priority.py"
    script.write_text(PRIORITY, encoding="utf-8")
    done = children.run([sys.executable, str(script), str(own), SCRIPTS, str(script)], capture_output=True, text=True,
                        timeout=60)
    assert (done.returncode, done.stdout.split()) == (0, [str(expected)]), done.stderr
