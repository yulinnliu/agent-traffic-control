"""Registering work, waiting for its start and holding it (docs/WORKFLOW.md § Sharing the host), with live processes."""
from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from atc_testkit import card, cores, host, locations, pace, servers, stages, workers
from host_setup import GIB, WAITS, Claimant, end_registered, inside, need, pooled, registered, serving, stopped_clock, window_now
import pace_setup

pytestmark = pytest.mark.integration
SETTLE = 20.0


@pytest.fixture
def pool(tmp_path: Path) -> Path:
    return tmp_path / "run"


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Three tokens and room for two small processors, whatever the machine has."""
    monkeypatch.setattr(stages, "most_host_workers", lambda: 4)
    monkeypatch.setattr(workers, "POLL_SECONDS", 0.05)
    path = tmp_path / "config.toml"
    path.write_text(f"test_worker_pool = 3\n{WAITS}", encoding="utf-8")
    return path


@pytest.fixture
def said() -> list[str]:
    return []


def claimed(pool: Path, config: Path, said: list[str], wanted: host.Need, **options):
    return host.claim(wanted, {workers.POOL_DIRECTORY: str(pool), **options.pop("environ", {})}, say=said.append,
                      config=config, **options)


def rows(pool: Path) -> list[dict]:
    return [json.loads(path.read_bytes()[:workers.ROW_BYTES]) for path in (pool / workers.ROWS).glob("*.json")]


def records(pool: Path) -> list[dict]:
    path = pool / host.RECORD_FILE
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


CARD = need(gpu_memory=GIB)


def test_a_second_one_waits_and_starts_when_the_first_ends(pool: Path, config: Path) -> None:
    first = Claimant(pool, config, CARD)
    first.until("HELD")
    second = Claimant(pool, config, replace(CARD, project="gamma", task="GAMMA-0007"))
    wait = second.until("WAIT")
    assert wait.startswith("WAIT host: graphics card, in use; running: alpha ALPHA-0012 run, about ")
    assert wait.endswith("m left; place 1 of 1")
    ended = first.end()
    assert second.until("START").endswith(" (graphics); graphics card not read")
    assert float(second.until("HELD").split()[1]) >= ended
    second.end()
    second.process.wait(SETTLE)
    assert rows(pool) == []
    behind = {record["project"]: record for record in records(pool)}
    assert behind["alpha"]["behind"] == [] and behind["alpha"]["waited_for"] == {}
    assert behind["gamma"]["behind"] == ["alpha ALPHA-0012 run"] and set(behind["gamma"]["waited_for"]) == {"graphics"}


def test_a_killed_holder_frees_its_row_and_its_tokens(pool: Path, config: Path, said: list[str]) -> None:
    config.write_text(WAITS, encoding="utf-8")
    size = host.settings({}, config).pool
    heavy = need(processors=3)
    first = Claimant(pool, config, heavy)
    first.until("HELD")
    [row] = rows(pool)
    assert row["tokens"] == [1, 2, 3] and row["granted_at"] and row["waiting_since"] is None and row["reserved"] == 0
    assert workers.Pool(pool, 3).free() == 0 and size == 3
    first.process.kill()
    first.process.wait()
    with claimed(pool, config, said, heavy) as claim:
        assert claim.registered
        assert [row["pid"] for row in rows(pool)] == [os.getpid()]
        assert workers.Pool(pool, 3).free() == 0
    assert workers.Pool(pool, 3).free() == 3 and rows(pool) == []


def test_two_that_fit_only_singly_never_both_run(tmp_path: Path, pool: Path, config: Path) -> None:
    holder = Claimant(pool, config, CARD)
    holder.until("HELD")
    waiters = [Claimant(pool, config, replace(CARD, task=f"ALPHA-000{index}")) for index in range(3)]
    for waiter in waiters:
        waiter.until("WAIT")
    spans: list[tuple[float, float]] = []

    def follow(waiter: Claimant) -> None:
        started = float(waiter.until("HELD").split()[1])
        time.sleep(0.3)
        spans.append((started, waiter.end()))
    threads = [threading.Thread(target=follow, args=(waiter,)) for waiter in waiters]
    for thread in threads:
        thread.start()
    holder.end()
    for thread in threads:
        thread.join(SETTLE)
    spans.sort()
    assert len(spans) == 3
    assert all(before[1] <= after[0] for before, after in zip(spans, spans[1:])), spans


def test_no_pass_decides_while_another_does(pool: Path, config: Path, said: list[str],
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """The byte is held through the first two passes, and work that would fit starts only after it is given back."""
    monkeypatch.setattr(host, "DECISION_SECONDS", 0.001)
    held = workers.Pool(pool, 3)
    assert held.try_take(host.DECISION)
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            held.give([host.DECISION])
    with claimed(pool, config, said, need(), sleep=sleep):
        assert len(slept) == 2


def test_a_wait_gives_the_turnstile_back(pool: Path, config: Path, said: list[str]) -> None:
    shared, seen = workers.Pool(pool, 3), []
    with registered(pool, need(processors=3), tokens=[]):
        def sleep(seconds: float) -> None:
            seen.append(shared.try_take(0))
            shared.give([0])
            raise KeyboardInterrupt
        with pytest.raises(KeyboardInterrupt), claimed(pool, config, said, need(processors=3), sleep=sleep):
            pass
    assert seen == [True]
    assert said[0].startswith("WAIT host: processors, needs 3, registered work holds 3 of 3; running: ")


def test_heavy_work_lacks_the_tokens_a_test_run_holds_and_leaves_the_others(pool: Path, config: Path,
                                                                           said: list[str]) -> None:
    other = workers.Budget(workers.Pool(pool, 3), label="atc test GAMMA-0007")
    grant = other.acquire("tests", 1, 1)
    # this process holds the token, so the claim is made as if it were another one
    free: list[int] = []

    def sleep(seconds: float) -> None:
        free.append(workers.Pool(pool, 3).free())
        other.release(grant)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(host, "enclosing", lambda directory: None)
        with claimed(pool, config, said, need(processors=3), sleep=sleep):
            assert workers.Pool(pool, 3).free() == 0
    assert free == [2]
    assert said[0] == ("WAIT host: processors, needs 3, 2 free; running: atc test GAMMA-0007, 1 workers; place 1 of 1")
    assert said[1].endswith(" (processors)")


@pytest.mark.parametrize("wanted", [need(processors=2), pooled()], ids=["small", "pooled"])
def test_small_work_and_a_pooled_verification_take_no_token(pool: Path, config: Path, said: list[str],
                                                            wanted: host.Need) -> None:
    with claimed(pool, config, said, wanted):
        [row] = rows(pool)
        assert row["tokens"] == [] and workers.Pool(pool, 3).free() == 3


def test_fewer_tokens_than_it_needs_are_all_given_back(pool: Path, config: Path, said: list[str]) -> None:
    """The reading saw three free tokens and another process took one since."""
    shared, wanted = workers.Pool(pool, 3), need(processors=3)
    assert shared.try_take(2)
    row = workers._OwnRow(pool / workers.ROWS, "x")
    wait = host._Wait(wanted, row, shared, host.settings({}, config), said.append, 0.0, time.monotonic)
    assert not wait._take_tokens() and wait.taken == [] and shared.free() == 2
    shared.give([2])
    assert wait._take_tokens() and wait.taken == [1, 2, 3]
    shared.give(wait.taken)
    row.remove()


def test_with_the_pool_off_work_queues_and_takes_no_token(pool: Path, config: Path) -> None:
    config.write_text(f"test_worker_pool = 0\n{WAITS}", encoding="utf-8")
    heavy = need(processors=max(3, workers.default_pool_size(os.cpu_count() or 1)))
    first = Claimant(pool, config, heavy)
    first.until("HELD")
    [row] = rows(pool)
    assert row["tokens"] == [] and workers.Pool(pool, 3).free() == 3
    second = Claimant(pool, config, heavy)
    assert second.until("WAIT").startswith("WAIT host: processors, needs ")
    first.end()
    second.until("HELD")
    second.end()


# What the work uses

ALLOCATE = "import sys, time; held = bytearray(200 * 1024 * 1024); print('READY', flush=True); time.sleep(60)"


@pytest.mark.skipif(os.name != "nt" and not sys.platform.startswith("linux"), reason="measured on Windows and Linux")
def test_the_memory_of_the_whole_tree_is_sampled(pool: Path, config: Path, said: list[str],
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "SAMPLE_SECONDS", 0.05)
    parent = "import subprocess, sys; subprocess.run([sys.executable, '-c', sys.argv[1]])"
    with claimed(pool, config, said, need(memory=GIB)) as held:
        options = {} if os.name == "nt" else {"start_new_session": True}
        process = subprocess.Popen([sys.executable, "-c", parent, ALLOCATE], stdout=subprocess.PIPE, text=True,
                                   **options)
        job = workers.StageJob(process)
        try:
            assert process.stdout.readline().strip() == "READY"
            assert rows(pool)[0]["used"] is None
            held.watch(host.Tree(job.handle, process.pid))
            deadline = time.monotonic() + SETTLE
            while (rows(pool)[0]["used"] or 0) < 200 * 1024 ** 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert 200 * 1024 ** 2 <= rows(pool)[0]["used"] < GIB
            held.unwatch()
        finally:
            if os.name != "nt":
                os.killpg(process.pid, 9)
            job.terminate()
            process.kill()
            process.wait()
            job.close()
            process.stdout.close()
        held.finish(0)
    assert 200 * 1024 ** 2 <= held.peak < GIB
    [record] = records(pool)
    assert record["peak"] == held.peak and record["exit"] == 0 and record["stopped"] is None


def test_the_peak_is_the_largest_sample_and_the_row_has_the_latest(pool: Path, config: Path, said: list[str],
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    samples, seen = iter([2 * GIB, 3 * GIB, GIB, None]), []
    monkeypatch.setattr(host, "SAMPLE_SECONDS", 0.0)
    measured = threading.Event()

    def used(tree: host.Tree) -> int | None:
        seen.append(rows(pool)[0]["used"])
        value = next(samples, None)
        if len(seen) == 5:
            measured.set()
        return value
    monkeypatch.setattr(host, "used_memory", used)
    with claimed(pool, config, said, need(memory=4 * GIB), clock=stopped_clock) as held:
        held.watch(host.Tree(None, 0))
        assert measured.wait(SETTLE)
        held.unwatch()
        held.finish(0)
        assert seen[:5] == [None, 2 * GIB, 3 * GIB, GIB, None]
        assert held.summary() == "exit 0 after 0s (expected 10), memory peak 3.0 of 4.0 GiB"


def test_the_last_sample_of_an_ended_command_keeps_what_was_measured(pool: Path, config: Path, said: list[str],
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Null would count the claim as not taken at all until it is released."""
    ended, measured = threading.Event(), threading.Event()

    def used(tree: host.Tree) -> int | None:
        if ended.is_set():
            return None
        measured.set()
        return 2 * GIB
    monkeypatch.setattr(host, "used_memory", used)
    monkeypatch.setattr(host, "SAMPLE_SECONDS", SETTLE)
    with claimed(pool, config, said, need(memory=4 * GIB)) as held:
        held.watch(host.Tree(None, 0))
        assert measured.wait(SETTLE)
        ended.set()
        held.unwatch()
        assert rows(pool)[0]["used"] == 2 * GIB and held.peak == 2 * GIB


def test_work_that_is_not_registered_is_measured_too(monkeypatch: pytest.MonkeyPatch) -> None:
    samples, measured = iter([GIB, 3 * GIB]), threading.Event()

    def used(tree: host.Tree) -> int | None:
        value = next(samples, None)
        if value is None:
            measured.set()
        return value
    monkeypatch.setattr(host, "used_memory", used)
    monkeypatch.setattr(host, "SAMPLE_SECONDS", 0.0)
    held = host.Claim(need())
    held.watch(host.Tree(None, 0))
    assert measured.wait(SETTLE)
    held.unwatch()
    assert held.peak == 3 * GIB


def test_an_error_in_the_work_ends_the_sampling_and_is_recorded(pool: Path, config: Path, said: list[str],
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "used_memory", lambda tree: GIB)
    threads = []
    with pytest.raises(RuntimeError), claimed(pool, config, said, need()) as held:
        held.watch(host.Tree(None, 0))
        threads.append(held._thread)
        raise RuntimeError("the caller failed")
    assert not threads[0].is_alive() and rows(pool) == []
    [record] = records(pool)
    assert (record["stopped"], record["exit"]) == ("RuntimeError", None) and record["seconds"] >= 0


def test_the_record_counts_the_wait_and_the_work_apart(pool: Path, config: Path, said: list[str]) -> None:
    """It waits 30 s, in which other work starts beside what it waits for, and runs 7 s."""
    seconds, later = [0.0], registered(pool, need(project="gamma", task="GAMMA-0007"))
    with registered(pool, CARD) as first:
        def sleep(_seconds: float) -> None:
            if not seconds[0]:
                later.__enter__()
            elif seconds[0] == 15.0:
                first.kill()
                first.wait()
            seconds[0] = min(30.0, seconds[0] + 15.0)
            time.sleep(0.05)
        try:
            with claimed(pool, config, said, CARD, clock=lambda: seconds[0], sleep=sleep) as held:
                assert len(rows(pool)) == 2
                seconds[0] = 37.0
                held.finish(0)
        finally:
            later.__exit__(None, None, None)
    [record] = records(pool)
    assert (record["waited_seconds"], record["seconds"], held.waited) == (30, 7.0, 30.0)
    assert record["behind"] == ["alpha ALPHA-0012 run"]


@pytest.mark.skipif(os.name != "nt", reason="reads a Job")
def test_a_job_without_a_process_is_not_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = [[], [os.getpid()]]
    monkeypatch.setattr(cores, "members", lambda kernel, job: listed.pop(0))
    assert host.used_memory(host.Tree(1, 0)) is None
    assert host.used_memory(host.Tree(1, 0)) > 0


def test_memory_that_cannot_be_read_is_not_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object) -> int:
        raise OSError("refused")
    monkeypatch.setattr(cores, "working_sets", broken)
    monkeypatch.setattr(host, "_group_memory", broken)
    assert host.used_memory(host.Tree(1, os.getpid())) is None


@pytest.mark.skipif(os.name != "nt", reason="the figures of Windows")
def test_the_machines_memory_is_the_total_not_what_is_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workers, "performance", lambda: workers.Performance(64 * GIB, 9 * GIB, GIB))
    assert workers.total_memory() == 64 * GIB
    monkeypatch.setattr(workers, "performance", lambda: None)
    assert workers.total_memory() is None


def test_the_machines_memory_on_linux_is_its_memtotal_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read on every system from a copy of the file."""
    meminfo = tmp_path / "meminfo"
    monkeypatch.setattr(workers, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(workers, "Path", {"/proc/meminfo": meminfo}.__getitem__)
    assert workers.total_memory() is None
    meminfo.write_text("MemAvailable:    9000 kB\nMemTotal:       64000 kB\nMemFree:        8000 kB\n", encoding="ascii")
    assert workers.total_memory() == 64000 * 1024


def test_a_tree_without_a_job_is_not_measured() -> None:
    if os.name == "nt":
        assert host.used_memory(host.Tree(None, os.getpid())) is None
    claim = host.Claim(need(), code=3, seconds=61.0)
    assert claim.summary() == "exit 3 after 1m (expected 10), memory not measured"


def test_the_memory_of_a_process_group_is_read_from_proc(tmp_path: Path) -> None:
    def process(pid: int, group: int, pages: int) -> None:
        (tmp_path / str(pid)).mkdir()
        fields = ["S", "1", str(group), *["0"] * 18, str(pages), "0"]
        (tmp_path / str(pid) / "stat").write_text(f"{pid} (a b) c) {' '.join(fields)}", encoding="utf-8")
    process(10, 10, 3)
    process(11, 10, 4)
    process(12, 12, 50)
    process(14, 14, 0)  # it ended and is not collected yet
    (tmp_path / "13").mkdir()  # it ended
    (tmp_path / "self").mkdir()  # the reader once more
    (tmp_path / "self" / "stat").write_text((tmp_path / "10" / "stat").read_text(encoding="utf-8"), encoding="utf-8")
    assert host._group_memory(10, tmp_path, 4096) == 7 * 4096
    assert host._group_memory(99, tmp_path, 4096) is None and host._group_memory(14, tmp_path, 4096) is None


# A server that stays up outside the work

class FakeServer:
    """In place of ``servers.Server``: ``begins`` gives, for each ``begin``, whether it finds and can read the server."""

    def __init__(self, begins: list[object], grows=lambda: 0) -> None:
        self.begins, self.grows, self.measured, self.seen = begins, grows, False, []

    def __call__(self, port: int) -> FakeServer:
        self.port = port
        return self

    def begin(self) -> None:
        self.seen.append("begin")
        found = self.begins.pop(0)
        if found is None:
            raise locations.Refusal(servers.NOT_FOUND, f"nothing listens on port {self.port} of this host", 1)
        self.measured = bool(found)

    def growth(self, tree: host.Tree) -> int | None:
        return self.grows() if self.measured else None


NAMED = need(server=8500, memory=9 * GIB)


def test_a_servers_baseline_is_read_at_the_start_after_the_wait(pool: Path, config: Path, said: list[str],
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([True, True])
    monkeypatch.setattr(servers, "Server", server)

    def say(line: str) -> None:
        server.seen.append(line.partition(":")[0])
        if line.startswith("WAIT"):
            said.append(line)
            first.kill()
    with registered(pool, NAMED) as first, \
            host.claim(NAMED, {workers.POOL_DIRECTORY: str(pool)}, say=say, config=config) as held:
        assert [row["server"] for row in rows(pool)] == [8500] and held.waited > 0
    assert server.seen == ["begin", "WAIT host", "begin", "START host"]
    assert said[0].startswith("WAIT host: server on port 8500, in use; running: alpha ALPHA-0012 run, ")
    assert set(records(pool)[-1]["waited_for"]) == {"server"} and records(pool)[-1]["server"] == 8500


def sampled(pool: Path, config: Path, said: list[str], monkeypatch: pytest.MonkeyPatch, server: FakeServer,
            tree: list[int | None], **options) -> tuple[host.Claim, list[int | None]]:
    """The claim of work whose tree uses ``tree``, one value a sample, and its row's ``used`` after the last one."""
    left, sampled_all = list(tree), threading.Event()

    def used(_tree: host.Tree) -> int | None:
        value = left.pop(0)
        if len(left) == 1:
            sampled_all.set()
            held._done.wait(SETTLE)  # the next one is the last
        return value
    monkeypatch.setattr(servers, "Server", server)
    monkeypatch.setattr(host, "used_memory", used)
    monkeypatch.setattr(host, "SAMPLE_SECONDS", 0.0)
    with claimed(pool, config, said, NAMED, clock=stopped_clock, **options) as held:
        held.watch(host.Tree(None, 0))
        assert sampled_all.wait(SETTLE)
        held.unwatch()
        held.finish(0)
        return held, [row["used"] for row in rows(pool)]


def test_what_the_server_grew_by_counts_to_the_last_sample(pool: Path, config: Path, said: list[str],
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    grown = iter([2 * GIB, 7 * GIB, 6 * GIB])
    held, used = sampled(pool, config, said, monkeypatch, FakeServer([True, True], lambda: next(grown)),
                         [GIB, GIB, None])
    assert held.peak == 8 * GIB and used == [6 * GIB]  # the command has ended, the server still holds its part
    assert held.summary() == ("exit 0 after 0s (expected 10), memory peak 8.0 of 9.0 GiB, the server on port 8500 "
                              "included")
    assert said == ["START host: waited 0s"] and records(pool)[0]["peak"] == 8 * GIB


@pytest.mark.parametrize(("grown", "tree"), [(lambda: None, [GIB, GIB, GIB]), (lambda: GIB, [None, None, None])],
                         ids=["the server", "the tree"])
def test_without_one_of_the_two_nothing_is_measured(pool: Path, config: Path, said: list[str], grown, tree: list,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    held, used = sampled(pool, config, said, monkeypatch, FakeServer([True, True], grown), tree)
    assert held.peak is None and used == [None]
    assert held.summary() == "exit 0 after 0s (expected 10), memory not measured"


@pytest.mark.parametrize("environ", [{}, {"CI": "true"}])
def test_the_start_says_that_a_server_cannot_be_measured(pool: Path, config: Path, said: list[str], environ: dict,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(servers, "Server", FakeServer([False, False]))
    with claimed(pool, config, said, NAMED, environ=environ, clock=stopped_clock):
        pass
    assert said == ["START host: waited 0s; the server on port 8500 cannot be measured"]


def test_a_server_that_does_not_run_is_refused_before_the_wait(pool: Path, config: Path, said: list[str],
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(servers, "Server", FakeServer([None]))
    with pytest.raises(locations.Refusal) as refused, claimed(pool, config, said, NAMED):
        raise AssertionError("it started")
    assert refused.value.token == "HOST_SERVER_NOT_FOUND" and said == [] and not pool.exists()


def test_a_server_gone_at_the_start_gives_back_what_was_taken(pool: Path, config: Path, said: list[str],
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(servers, "Server", FakeServer([True, None]))
    with pytest.raises(locations.Refusal), claimed(pool, config, said, replace(NAMED, processors=3)):
        raise AssertionError("it started")
    shared = workers.Pool(pool, 3)
    assert said == [] and rows(pool) == [] and shared.free() == 3 and shared.try_take(0)
    [record] = records(pool)
    assert (record["stopped"], record["seconds"], record["peak"]) == ("HOST_SERVER_NOT_FOUND", None, None)


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="the systems whose memory is read")
def test_a_live_server_makes_the_claim_look_taken(pool: Path, config: Path, said: list[str],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "SAMPLE_SECONDS", 0.05)
    with serving() as (port, ask), claimed(pool, config, said, need(server=port)) as held:
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                   **({} if os.name == "nt" else {"start_new_session": True}))
        job = workers.StageJob(process)
        try:
            held.watch(host.Tree(job.handle, process.pid))
            ask("take 300")
            deadline = time.monotonic() + SETTLE
            while (rows(pool)[0]["used"] or 0) < 300 * 1024 ** 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert 300 * 1024 ** 2 <= rows(pool)[0]["used"] < 600 * 1024 ** 2
        finally:
            held.unwatch()
            process.kill()
            process.wait()
            job.close()


# Inside other work

INNER = """
import json, sys
from pathlib import Path
from atc_testkit import host, locations, workers
said = []
need = host.Need(**json.loads(sys.argv[3]))
try:
    with host.claim(need, {workers.POOL_DIRECTORY: sys.argv[1]}, say=said.append, config=Path(sys.argv[2])) as held:
        rows = len(list((Path(sys.argv[1]) / workers.ROWS).glob("*.json")))
        print(json.dumps([rows, said, held.waited]))
except locations.Refusal as refusal:
    print(json.dumps([refusal.token, refusal.code, refusal.detail]))
"""
BEHIND_A_SCRIPT = "import subprocess, sys; sys.exit(subprocess.run([sys.executable, *sys.argv[1:]]).returncode)"


def inner(wanted: host.Need, pool: Path, config: Path) -> list[str]:
    text = json.dumps({name: getattr(wanted, name) for name in wanted.__dataclass_fields__})
    return ["-c", INNER, str(pool), str(config), text]


@pytest.mark.parametrize("wanted", [need(gpu_memory=GIB), pooled()], ids=["run", "verification"])
@pytest.mark.parametrize("scripted", [False, True], ids=["direct", "behind a script"])
def test_work_inside_a_verification_starts_and_registers_nothing(pool: Path, config: Path, wanted: host.Need,
                                                                 scripted: bool) -> None:
    command = [sys.executable, *(["-c", BEHIND_A_SCRIPT] if scripted else []), *inner(wanted, pool, config)]
    code, out, err = inside(pool, pooled(gpu_memory=GIB), *command)
    assert code == 0, err
    assert json.loads(out) == [1, ["START host: waited 0s"] if wanted.kind == host.RUN else [], 0.0]
    assert records(pool) == []


@pytest.mark.parametrize(("wanted", "label"), [(need(task="GAMMA-0007"), "atc run GAMMA-0007")])
@pytest.mark.parametrize("scripted", [False, True], ids=["direct", "behind a script"])
def test_work_inside_atc_run_is_refused(pool: Path, config: Path, wanted: host.Need, label: str,
                                        scripted: bool) -> None:
    command = [sys.executable, *(["-c", BEHIND_A_SCRIPT] if scripted else []), *inner(wanted, pool, config)]
    code, out, err = inside(pool, need(), *command)
    assert code == 0, err
    token, exit_code, detail = json.loads(out)
    assert (token, exit_code) == ("HOST_NESTED", 1)
    assert detail.startswith(f"{label} is inside atc run of alpha ALPHA-0012, pid ")
    assert records(pool) == []


def test_a_verification_inside_atc_run_is_named_as_its_caller_says(pool: Path, config: Path, said: list[str],
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    around = host.Work("r", 4711, need(), 0.0)
    monkeypatch.setattr(host, "enclosing", lambda directory: around)
    with pytest.raises(locations.Refusal) as refused, claimed(pool, config, said, pooled(), label="atc integrate X-1"):
        pass
    assert refused.value.detail == "atc integrate X-1 is inside atc run of alpha ALPHA-0012, pid 4711"


@pytest.mark.parametrize("environ", [{"CI": "true"}, {workers.HELD: "1"}], ids=["CI", "a test run's child"])
def test_with_ci_or_in_a_test_run_nothing_is_registered(pool: Path, config: Path, said: list[str],
                                                        environ: dict[str, str]) -> None:
    with registered(pool, CARD), claimed(pool, config, said, CARD, environ=environ) as held:
        assert len(rows(pool)) == 1 and held.waited == 0
    assert said == ["START host: waited 0s"] and records(pool) == []


def test_work_inside_a_run_that_holds_tokens_registers_nothing(pool: Path, config: Path, said: list[str]) -> None:
    budget = workers.Budget(workers.Pool(pool, 3), label="tests")
    grant = budget.acquire("tests", 1, 1)
    with registered(pool, CARD), claimed(pool, config, said, CARD):
        assert len(rows(pool)) == 2
    budget.release(grant)


@pytest.mark.parametrize("environ", [{"CI": "true"}, {workers.HELD: "1"}], ids=["CI", "a test run's child"])
def test_with_ci_or_in_a_test_run_no_ancestor_is_asked_for(pool: Path, config: Path, said: list[str],
                                                           environ: dict[str, str],
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "enclosing", lambda directory: host.Work("r", 4711, need(), 0.0))
    with claimed(pool, config, said, need(), environ=environ):
        assert not pool.exists()


def test_a_row_that_cannot_be_made_is_the_pools_refusal(pool: Path, config: Path, said: list[str],
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_args: object) -> None:
        raise OSError("no space")
    monkeypatch.setattr(workers, "_OwnRow", full)
    with pytest.raises(locations.Refusal) as refused, claimed(pool, config, said, need()):
        pass
    assert (refused.value.token, refused.value.code) == ("WORKER_POOL_UNAVAILABLE", 9)


# The end of a wait

@pytest.mark.parametrize(("wanted", "key", "token"), [
    (CARD, "host_run_max_wait_minutes", "HOST_WAIT_TIMEOUT"),
    (pooled(gpu_memory=GIB), "host_verification_max_wait_minutes", "VERIFIER_TURN_TIMEOUT")])
def test_a_wait_ends_at_its_own_limit(pool: Path, config: Path, said: list[str], wanted: host.Need, key: str,
                                      token: str) -> None:
    config.write_text(f"test_worker_pool = 3\n{key} = 2\n", encoding="utf-8")
    seconds = [0.0]

    def sleep(_seconds: float) -> None:
        seconds[0] += 59.0
    with registered(pool, CARD), pytest.raises(locations.Refusal) as refused, claimed(
            pool, config, said, wanted, clock=lambda: seconds[0], sleep=sleep):
        pass
    assert refused.value.token == token and seconds[0] == 177.0
    assert refused.value.detail.startswith("waited 2m for its start: graphics card, in use; running: alpha ALPHA-0012 run")
    [record] = records(pool)
    assert record["stopped"] == token and record["waited_seconds"] == 177 and record["waited_for"] == {"graphics": 177}
    assert record["seconds"] is record["peak"] is record["exit"] is None
    assert record["behind"] == ["alpha ALPHA-0012 run"]
    assert rows(pool) == [] or [row["pid"] for row in rows(pool)] != [os.getpid()]


def test_the_wait_line_comes_again_when_the_reason_changes_or_after_ten_minutes(
        pool: Path, config: Path, said: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    config.write_text("test_worker_pool = 3\n", encoding="utf-8")
    seconds, free = [0.0], [9 * GIB]
    monkeypatch.setattr(workers, "available_memory", lambda: free[0])
    wanted = need(memory=11 * GIB, gpu_memory=GIB)
    heard: list[int] = []

    def sleep(_seconds: float) -> None:
        heard.append(len(said))
        seconds[0] += 299.0
        free[0] = {1: 8 * GIB, 2: 20 * GIB}.get(len(heard), free[0])
        if len(heard) == 6:
            raise KeyboardInterrupt
    with registered(pool, need(memory=0, gpu_memory=GIB)), pytest.raises(KeyboardInterrupt), claimed(
            pool, config, said, wanted, clock=lambda: seconds[0], sleep=sleep):
        pass
    # memory and the card, the same with another number, the card alone, 299 s and 598 s after that, 897 s after that
    assert heard == [1, 1, 2, 2, 2, 3]
    assert said[0].startswith("WAIT host: memory, needs 11.0 GiB and 3.0 kept back, 9.0 free and graphics card, in use; ")
    assert said[1].startswith("WAIT host: graphics card, in use; ")
    [record] = records(pool)
    assert record["stopped"] == "INTERRUPTED" and record["waited_for"] == {"memory": 598, "graphics": 1495}


def test_work_that_can_no_longer_end_in_time_stops(pool: Path, config: Path, said: list[str],
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    wall = [time.time()]
    monkeypatch.setattr(time, "time", lambda: wall[0])  # what `finish_by` is compared with; only `sleep` moves it
    now = wall[0]

    def sleep(_seconds: float) -> None:
        wall[0] += 3
    with pytest.raises(locations.Refusal) as refused, claimed(pool, config, said, need(finish_by=now + 599)):
        pass
    assert refused.value.token == "HOST_TOO_LATE" and refused.value.code == 1
    assert refused.value.detail.startswith(f"it needs 10 minutes and must end by {host.clock_time(now + 599)}; now it is ")
    assert records(pool) == [] and said == []
    wanted = replace(CARD, finish_by=now + 602)
    with registered(pool, CARD), pytest.raises(locations.Refusal) as refused, claimed(
            pool, config, said, wanted, clock=stopped_clock, sleep=sleep):
        pass
    assert refused.value.token == "HOST_TOO_LATE" and said[0].startswith("WAIT host: ")
    assert records(pool)[0]["stopped"] == "HOST_TOO_LATE"
    with claimed(pool, config, said, need(finish_by=wall[0] + 660), clock=stopped_clock):
        assert said[-1] == "START host: waited 0s"


def test_tokens_lost_between_the_reading_and_the_start_are_no_reason_to_print(
        pool: Path, config: Path, said: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    answers, slept = iter([False, True]), []
    monkeypatch.setattr(host._Wait, "_take_tokens", lambda wait: next(answers))
    with claimed(pool, config, said, need(processors=3), sleep=slept.append, clock=stopped_clock):
        pass
    assert len(slept) == 1 and said == ["START host: waited 0s"]


@pytest.mark.parametrize("wanted", [CARD, pooled(gpu_memory=GIB)], ids=["run", "verification"])
def test_waits_keep_the_wall_clock_at_low(pool: Path, config: Path, said: list[str], wanted: host.Need,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    pacer = pace_setup.following(monkeypatch, pool)
    pacer.add(7)
    monkeypatch.setattr(pacer, "clock", lambda: pytest.fail("a wait was timed by the paced clock"))
    defaults = host.settings
    monkeypatch.setattr(host, "settings", lambda *args: replace(defaults(*args), run_wait=0.3, verification_wait=0.3))
    with registered(pool, CARD), pytest.raises(locations.Refusal) as refused, claimed(pool, config, said, wanted):
        pass
    assert refused.value.token == (host.WAIT_TIMEOUT if wanted.kind == host.RUN else host.TURN_TIMEOUT)


# The graphics card others use

@pytest.fixture
def shown(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, int]]:
    """What the card shows from now on; a test changes it. A reading is due at every pass."""
    now = [(90.0, 6 * GIB)]
    monkeypatch.setattr(card, "present", lambda: True)
    monkeypatch.setattr(card, "read", lambda: now[0])
    monkeypatch.setattr(card, "READ", 0.0)
    return now


def test_a_drawing_waits_for_the_card_and_its_row_says_its_state(pool: Path, config: Path, said: list[str],
                                                                 shown: list[tuple[float, int]]) -> None:
    states: list[str | None] = []

    def sleep(_seconds: float) -> None:
        [row] = [row for row in rows(pool) if row["pid"] == os.getpid()]
        states.append(row["card"])
        if len(states) == card.RISE + 2:
            shown[0] = (0.0, 6 * GIB)
    with claimed(pool, config, said, CARD, sleep=sleep, clock=lambda: 0.0):
        pass
    assert states[:card.RISE] == [card.UNREAD] * (card.RISE - 1) + [card.TAKEN] and set(states[card.RISE:]) == {card.TAKEN}
    assert said == [f"WAIT host: {text}; running: nothing registered; place 1 of 1" for text in (
        "graphics card, reading its use for 0s", "graphics card, another program uses it")] + [
        "START host: waited 0s (card)"]


def test_every_waiter_judges_a_drawing_by_its_row(pool: Path, config: Path, said: list[str]) -> None:
    """A verification takes no place from a drawing before it whose card is taken; a row that is no drawing, or that
    an older copy wrote, has no state."""
    held = {"granted_at": None, "waiting_since": time.time() - 3600}
    drawing = need(gpu_memory=GIB, processors=3)
    with registered(pool, drawing, card=card.TAKEN, **held), claimed(pool, config, said, need(processors=3)):
        assert [row["project"] for row in rows(pool) if row["granted_at"]] == ["alpha"]
        mine, = [row for row in rows(pool) if row["pid"] == os.getpid()]
        assert "card" not in mine
        assert {work.card for work in host.read(workers.Pool(pool, 3), turnstile=False).waiting} == {card.TAKEN}
    assert said == ["START host: waited 0s"]
    with registered(pool, drawing, **held):
        assert [work.card for work in host.read(workers.Pool(pool, 3), turnstile=True).waiting] == [None]


def test_a_waiting_drawing_reads_the_card_only_after_the_registered_one_ended(
        pool: Path, config: Path, said: list[str], shown: list[tuple[float, int]]) -> None:
    """Beside registered graphics work the claims decide; what the card shows then is not another program's use."""
    states: list[str | None] = []
    with registered(pool, CARD) as first:
        def sleep(_seconds: float) -> None:
            [row] = [row for row in rows(pool) if row["pid"] == os.getpid()]
            states.append(row["card"])
            if len(states) == 3:
                end_registered(first)
                shown[0] = (0.0, 6 * GIB)
        with claimed(pool, config, said, CARD, sleep=sleep):
            pass
    # the pass that sees the end, the reading that is dropped, and the readings before the state is known
    assert states == [None] * 3 + [card.UNREAD] * (2 + card.RISE - 1)


def test_the_start_line_names_tight_card_memory(pool: Path, config: Path, said: list[str],
                                                shown: list[tuple[float, int]], monkeypatch: pytest.MonkeyPatch) -> None:
    tight = "; card memory tight: claims 1.0 GiB, 0.5 free"

    def started() -> str:
        said.clear()
        with claimed(pool, config, said, CARD, clock=lambda: 0.0):
            pass
        return said[-1]
    shown[0] = (10.0, GIB // 2)
    assert started() == f"START host: waited 0s (card){tight}"
    shown[0] = (10.0, GIB)
    assert started() == "START host: waited 0s (card)"
    monkeypatch.setattr(card, "read", lambda: None)
    assert started() == "START host: waited 0s (card); graphics card not read"
    for replaced in (lambda: None, lambda: (90.0, GIB // 2)):
        monkeypatch.setattr(card, "read", replaced)
        pace.put_hand(pool, pace.FULL, time.time() + 3600)
        assert started() == "START host: waited 0s"
    monkeypatch.setattr(card, "present", lambda: False)
    assert started() == "START host: waited 0s"


# Work at a low pace

def test_a_claim_is_judged_by_the_pace(pool: Path, config: Path, said: list[str],
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """Alone on the host without the memory it claims: it waits at ``low`` and starts at the first pass at ``full``."""
    pacer = pace_setup.following(monkeypatch, pool)
    monkeypatch.setattr(workers, "available_memory", lambda: 2 * GIB)
    passes: list[str] = []

    def sleep(_seconds: float) -> None:
        passes.append(pacer.pace.pace)
        if len(passes) == 3:
            pacer.pace = pace.Pace(pace.FULL)
    with claimed(pool, config, said, need(memory=4 * GIB), sleep=sleep, clock=lambda: 0.0):
        pass
    assert passes == [pace.LOW] * 3
    wait, start = said
    assert wait.startswith("WAIT host: memory, needs 4.0 GiB ")
    assert start.startswith("START host: waited 0s (memory); memory tight: claims 4.0 GiB")


def test_slowed_time_is_named_from_a_minute_on(pool: Path, config: Path, said: list[str],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    pacer = pace_setup.following(monkeypatch, pool)
    for slowed, shown in ((59.0, ""), (720.0, "; slowed for 12m")):
        with claimed(pool, config, said, need(), clock=stopped_clock) as held:
            pacer._slowed += slowed
            pacer._paced += 180.0
            held.finish(0)
        assert held.summary() == f"exit 0 after 0s (expected 10{shown}), memory not measured"
        assert records(pool)[-1]["slowed_seconds"] == slowed and 180 <= held.paced < 190
    late = host.Claim(need(finish_by=time.time() - 125))
    late.finish(0)
    assert late.summary().endswith(f", 2m past its --finish-by {host.clock_time(late.need.finish_by)}")
    early = host.Claim(need(finish_by=time.time() + 60))
    early.finish(0)
    assert "--finish-by" not in early.summary()


# What the start line adds

def test_the_start_line_says_that_memory_is_tight(pool: Path, config: Path, said: list[str],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workers, "available_memory", lambda: int(8.2 * GIB))
    with claimed(pool, config, said, need(memory=11 * GIB), clock=stopped_clock):
        pass
    with claimed(pool, config, said, need(memory=8 * GIB), clock=stopped_clock):
        pass
    assert said == ["START host: waited 0s; memory tight: claims 11.0 GiB, 8.2 free", "START host: waited 0s"]


def test_the_start_line_names_the_window_long_work_runs_into(pool: Path, config: Path, said: list[str]) -> None:
    start, end = (host.clock_time(time.time() + minutes * 60) for minutes in (120, 180))
    config.write_text(f'test_worker_pool = 3\nhost_quiet = ["{start}-{end}"]\n{WAITS}', encoding="utf-8")
    for wanted in (need(gpu_memory=GIB, minutes=1400), need(gpu_memory=GIB, minutes=30), need(minutes=1400),
                   need(processors=3, minutes=1400)):
        with claimed(pool, config, said, wanted, clock=stopped_clock):
            pass
    plain = "START host: waited 0s"
    assert said == [f"{plain}; graphics card not read; runs into the quiet window at {start}",
                    f"{plain}; graphics card not read", plain,
                    f"{plain}; runs into the quiet window at {start}"]


def test_the_wait_line_names_the_window(pool: Path, config: Path, said: list[str]) -> None:
    def sleep(_seconds: float) -> None:
        raise KeyboardInterrupt
    window = window_now()
    soon = "-".join(host.clock_time(time.time() + minutes * 60) for minutes in (20, 60))
    for text in (window, soon):
        config.write_text(f'test_worker_pool = 3\nhost_quiet = ["{text}"]\n', encoding="utf-8")
        with pytest.raises(KeyboardInterrupt), claimed(pool, config, said, need(gpu_memory=GIB, minutes=30), sleep=sleep):
            pass
    assert said[0].startswith(f"WAIT host: quiet window to {window[6:]}; running: nothing registered; place 1 of 1")
    assert said[1].startswith(f"WAIT host: would run into the quiet window at {soon[:5]}; ")


def test_the_row_tells_test_runs_to_pause_for_a_kept_place(pool: Path, config: Path, said: list[str]) -> None:
    """Named first, heavy work that lacks one token asks for a pause, and its row says so until it starts."""
    other = workers.Budget(workers.Pool(pool, 3), label="tests")
    grant = other.acquire("tests", 1, 1)
    host.put_first(pool, "alpha", time.time())
    seen = []

    def sleep(_seconds: float) -> None:
        seen.append([row["blocks"] for row in rows(pool) if row.get("kind")])
        other.release(grant)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(host, "enclosing", lambda directory: None)
        with claimed(pool, config, said, need(processors=3), sleep=sleep):
            assert [row["blocks"] for row in rows(pool) if row.get("kind")] == [[]]
    assert seen == [[["tokens"]]]


# A row read in the middle of a write

def test_a_live_row_read_in_the_middle_of_a_write_is_read_again(pool: Path, config: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    with registered(pool, need(memory=5 * GIB)):
        true = workers._row_data
        answers = iter([ValueError("torn"), None])

        def torn(path: Path) -> dict | None:
            answer = next(answers, True)
            if isinstance(answer, Exception):
                raise answer
            return true(path) if answer else None
        monkeypatch.setattr(host, "ROW_SECONDS", 0.0)
        monkeypatch.setattr(workers, "_row_data", torn)
        reading = host.read(workers.Pool(pool, 3), turnstile=False)
        assert host.untaken(reading, time.time()) == 5 * GIB


def test_a_row_that_never_says_anything_is_left_out_after_its_reads(pool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reads = []
    monkeypatch.setattr(host, "ROW_SECONDS", 0.0)
    with registered(pool, need()):
        monkeypatch.setattr(workers, "_row_data", lambda path: reads.append(path))
        assert host.read(workers.Pool(pool, 3), turnstile=False).running == ()
    assert len(reads) == host.ROW_TRIES


def test_a_row_gone_between_two_reads_is_not_read_again(pool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reads = []

    def gone(path: Path) -> dict:
        reads.append(path)
        raise FileNotFoundError(path)
    with registered(pool, need()):
        monkeypatch.setattr(workers, "_row_data", gone)
        assert host.read(workers.Pool(pool, 3), turnstile=False).running == ()
    assert len(reads) == 1


# Reasons, on readings

SETTINGS = host.Settings(pool=18, tokens=True, cpus=24, reserve=3 * GIB, graphics=None, keep_seconds=1200.0,
                         verification_wait=7200.0, run_wait=28800.0, quiet=(), outside={})
NOW = time.mktime((2030, 5, 1, 12, 0, 0, 0, 0, -1))


def works(*needs: host.Need, minutes: float = 1, prefix: str = "r") -> tuple[host.Work, ...]:
    return tuple(host.Work(f"{prefix}{index}", 10, one, NOW - minutes * 60) for index, one in enumerate(needs))


@pytest.mark.parametrize(("wanted", "reading", "text"), [
    (need(processors=16), {"tokens_free": 4, "tests": (host.TestRun(1, "t", 0, NOW),)}, "processors, needs 16, 4 free"),
    (need(processors=6), {"turnstile_free": False}, "processors, a test run waits for workers before it"),
    (need(processors=16), {"running": works(need(processors=6))}, "processors, needs 16, registered work holds 6 of 18"),
    (need(processors=7), {"running": works(pooled())}, "processors, needs 7, registered work holds 12 of 18"),
    (pooled(), {"running": works(need(processors=16))}, "processors, needs 12, registered work holds 16 of 18"),
    (need(processors=2), {"running": works(*[need(processors=2)] * 3)}, "processors, small work uses 6 of 6"),
    (pooled(), {"running": works(pooled())}, "processors, another verification runs"),
    (need(memory=11 * GIB), {"available": int(11.6 * GIB), "running": works(need(memory=0))},
     "memory, needs 11.0 GiB and 3.0 kept back, 11.6 free"),
    (need(memory=GIB), {"available": 2 * GIB, "running": works(need(memory=5 * GIB))},
     "memory, needs 1.0 GiB and 3.0 kept back, 0.0 free"),
])
def test_each_reason_has_its_text(wanted: host.Need, reading: dict, text: str) -> None:
    [work] = works(wanted, prefix="w")
    seen = host.Host(**{"available": None, "tokens_free": 18, "turnstile_free": True, **reading}, waiting=(work,))
    found = host.reasons(work, seen, SETTINGS, host.startable(seen, SETTINGS, NOW), NOW)
    assert [said for _, said in found] == [text]


def test_a_reason_counts_what_starts_before_it_and_names_the_place_that_is_kept() -> None:
    kept, = works(need(memory=30 * GIB, minutes=60), minutes=30, prefix="kept")
    small, late = works(need(memory=GIB, minutes=5, finish_by=NOW + 3600), need(memory=GIB, minutes=5), prefix="w")
    seen = host.Host(int(20 * GIB), 18, True, works(need(memory=0)), (late, kept, small))
    verdicts = host.startable(seen, SETTINGS, NOW)
    assert verdicts[small.id].start
    [(_, first)] = host.reasons(kept, seen, SETTINGS, verdicts, NOW)
    assert first == "memory, needs 30.0 GiB and 3.0 kept back, 19.0 free"
    assert host.reasons(late, seen, SETTINGS, verdicts, NOW) == [
        ("order, the place of alpha ALPHA-0012 is kept",) * 2]


def test_a_reason_counts_the_room_set_aside_for_a_drawing_whose_card_is_unread() -> None:
    drawing, = works(need(memory=5 * GIB, minutes=5, gpu_memory=GIB), minutes=2, prefix="draw")
    drawing = replace(drawing, card=card.UNREAD)
    late, = works(need(memory=5 * GIB), prefix="late")
    seen = host.Host(12 * GIB, 18, True, works(need(memory=0)), (late, drawing))
    verdicts = host.startable(seen, SETTINGS, NOW)
    assert verdicts[drawing.id].takes and not verdicts[drawing.id].start
    [(_, text)] = host.reasons(late, seen, SETTINGS, verdicts, NOW)
    assert text == "memory, needs 5.0 GiB and 3.0 kept back, 7.0 free"


def test_the_kept_place_named_is_the_first_that_blocks_what_the_waiter_uses() -> None:
    """The first kept place lacks the graphics card alone; the two after it lack memory, as the waiter does."""
    card, first, second = (host.Work(name, 10, need(task=name, **values), NOW - minutes * 60) for name, values, minutes in (
        ("CARD-0001", {"gpu_memory": GIB}, 60), ("MEMO-0001", {"memory": 30 * GIB}, 50),
        ("MEMO-0002", {"memory": 30 * GIB}, 40)))
    late, = works(need(memory=GIB), prefix="late")
    seen = host.Host(20 * GIB, 18, True, works(need(memory=0, gpu_memory=GIB)), (late, second, first, card))
    verdicts = host.startable(seen, SETTINGS, NOW)
    assert host.reasons(late, seen, SETTINGS, verdicts, NOW) == [("order, the place of alpha MEMO-0001 is kept",) * 2]


def test_what_runs_is_listed_with_its_expected_end() -> None:
    running = works(need(), pooled(minutes=15), minutes=12.5)
    seen = host.Host(None, 0, True, running, (), (host.TestRun(1, "atc test GAMMA-0007", 0, NOW, workers=18),))
    assert host.running_text(seen, NOW) == ("alpha ALPHA-0012 run, past its 10m, beta BETA-0040 verification, about 3m "
                                            "left, atc test GAMMA-0007, 18 workers")
    assert host.running_text(host.Host(None, 0, True), NOW) == "nothing registered"
