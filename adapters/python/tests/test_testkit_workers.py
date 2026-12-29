"""The host worker budget (docs/TESTKIT.md § Host worker budget): memory sizing, the pool, waits and crash reclaim."""
from __future__ import annotations

import ctypes
from dataclasses import replace
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from atc_testkit import children, host, locations, pace, stages, testrun, workers
from atc_testkit.evidence import Stage
import host_setup
import pace_setup

GIB = workers.GIB
SETTLE = 20.0  # seconds a child gets to reach a state on a loaded host
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0

HOLDER = """
import sys, time
from pathlib import Path
from atc_testkit import workers
pool = workers.Pool(Path(sys.argv[1]), int(sys.argv[2]))
budget = workers.Budget(pool, label=sys.argv[3])
grant = budget.acquire("parallel", int(sys.argv[4]), int(sys.argv[4]))
print("HELD", grant.count, flush=True)
time.sleep(float(sys.argv[5]))
budget.release(grant)
print("RELEASED", flush=True)
"""


def memory(monkeypatch: pytest.MonkeyPatch, available: int | None) -> None:
    monkeypatch.setattr(workers, "available_memory", lambda: available)


def start_holder(tmp_path: Path, pool: Path, size: int, count: int, seconds: float,
                 label: str = "holder") -> subprocess.Popen:
    script = tmp_path / "holder.py"
    script.write_text(HOLDER, encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(script), str(pool), str(size), label, str(count), str(seconds)],
                               stdout=subprocess.PIPE, text=True)
    line = process.stdout.readline()
    assert line.startswith("HELD"), line
    return process


def own_row(budget: workers.Budget) -> dict:
    """The run's ledger row as its file holds it, read through the descriptor that holds its lock: on POSIX, closing
    any other descriptor of the file drops that lock, and the next run prunes the row."""
    os.lseek(budget.row.fd, 0, os.SEEK_SET)
    return json.loads(os.read(budget.row.fd, workers.ROW_BYTES))


@pytest.fixture()
def pool_dir(tmp_path: Path) -> Path:
    return tmp_path / "run"


# Sizing

@pytest.mark.unit
def test_memory_cap_counts_whole_workers_after_the_reserve() -> None:
    assert workers.memory_cap(None, GIB) is None
    assert workers.memory_cap(7 * GIB, GIB) == 6
    assert workers.memory_cap(int(5.4 * GIB), GIB) == 4
    assert workers.memory_cap(GIB // 2, GIB) == 1


@pytest.mark.unit
@pytest.mark.parametrize(("cpus", "size"), [(24, 18), (8, 6), (2, 2), (1, 1)])
def test_the_pool_is_three_quarters_of_the_logical_cpus(cpus: int, size: int) -> None:
    assert workers.default_pool_size(cpus) == size


@pytest.mark.unit
def test_memory_cuts_the_default_outside_the_pool_and_says_why(monkeypatch: pytest.MonkeyPatch,
                                                               tmp_path: Path) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 24)
    memory(monkeypatch, int(2.4 * GIB))
    resolved = stages.resolve_workers(None, {"CI": "true"}, tmp_path / "absent.toml")
    assert resolved == stages.Workers(5, "default", 24, "memory ceiling: 2.4 GiB available, 256 MiB/worker default")
    assert resolved.line() == "workers: 5 (default 24, memory ceiling: 2.4 GiB available, 256 MiB/worker default)"
    memory(monkeypatch, 64 * GIB)
    assert stages.resolve_workers(None, {"CI": "true"}, tmp_path / "absent.toml") == stages.Workers(24, "default")


@pytest.mark.unit
def test_the_default_in_the_pool_wants_the_pool_and_memory_waits_for_the_grant(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pool_dir: Path) -> None:
    """An early low reading never shrinks the count or its floor (the verifier that ran on one worker)."""
    monkeypatch.setattr(os, "cpu_count", lambda: 24)
    memory(monkeypatch, int(2.1 * GIB))
    resolved = stages.resolve_workers(None, {workers.POOL_DIRECTORY: str(pool_dir)}, tmp_path / "absent.toml")
    assert resolved == stages.Workers(18, "default") and resolved.floor() == workers.FLOOR
    budget = workers.Budget(workers.Pool(pool_dir, 18), label="late")
    grant = budget.acquire("parallel", resolved.count, resolved.floor())
    assert grant.count == 4 and grant.memory == "memory ceiling: 2.1 GiB available, 256 MiB/worker default"
    assert resolved.granted(grant).line() == \
        "workers: 4 of 18 (default 18; memory ceiling: 2.1 GiB available, 256 MiB/worker default)"
    budget.release(grant)


@pytest.mark.unit
@pytest.mark.parametrize("environ", [{}, {"CI": "true"}])
def test_a_flag_is_cut_by_memory_and_never_by_cpus(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                   environ: dict) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    memory(monkeypatch, 64 * GIB)
    assert stages.resolve_workers(8, environ, tmp_path / "absent.toml") == stages.Workers(8, "flag")
    memory(monkeypatch, int(2.5 * GIB))
    resolved = stages.resolve_workers(8, environ, tmp_path / "absent.toml")
    assert resolved.line() == "workers: 6 (flag 8, memory ceiling: 2.5 GiB available, 256 MiB/worker default)"
    memory(monkeypatch, None)
    assert stages.resolve_workers(8, environ, tmp_path / "absent.toml") == stages.Workers(8, "flag")


@pytest.mark.unit
def test_a_nested_run_takes_one_worker_and_a_flag_still_counts(monkeypatch: pytest.MonkeyPatch,
                                                               tmp_path: Path) -> None:
    nested = {workers.HELD: "123-abc"}
    assert stages.resolve_workers(None, nested, tmp_path / "absent.toml").line() == \
        "workers: 1 (nested in a budgeted run)"
    assert stages.resolve_workers(3, nested, tmp_path / "absent.toml") == stages.Workers(3, "flag")


@pytest.mark.unit
def test_a_project_declares_its_worker_memory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 24)
    memory(monkeypatch, 5 * GIB)
    (tmp_path / "pyproject.toml").write_text("[tool.atc-testkit]\nworker_memory_mib = 512\n", encoding="utf-8")
    resolved = stages.resolve_workers(None, {"CI": "true"}, tmp_path / "absent.toml", root=tmp_path)
    assert resolved.count == 8 and resolved.clamp.endswith("512 MiB/worker pyproject")
    (tmp_path / "pyproject.toml").write_text("[tool.atc-testkit]\nworker_memory_mib = 0\n", encoding="utf-8")
    with pytest.raises(locations.Refusal) as refused:
        stages.resolve_workers(None, {"CI": "true"}, tmp_path / "absent.toml", root=tmp_path)
    assert refused.value.token == stages.CONFIG_INVALID and "worker_memory_mib" in refused.value.detail


# Opening a budget

@pytest.mark.unit
def test_ci_a_nested_run_and_a_pool_of_zero_stay_outside_the_pool(tmp_path: Path, pool_dir: Path) -> None:
    absent = tmp_path / "absent.toml"
    named = {workers.POOL_DIRECTORY: str(pool_dir)}
    assert not stages.open_budget("x", {**named, "CI": "1"}, absent).active
    assert not stages.open_budget("x", {**named, workers.HELD: "1-a"}, absent).active
    off = tmp_path / "off.toml"
    off.write_text("test_worker_pool = 0\n", encoding="utf-8")
    assert not stages.open_budget("x", named, off).active
    assert not pool_dir.exists()
    assert stages.open_budget("x", named, absent).active


NESTING_HOLDER = """
import os, subprocess, sys
from pathlib import Path
from atc_testkit import workers
pool = workers.Pool(Path(sys.argv[1]), 2)
grant = workers.Budget(pool, label="holder").acquire("parallel", 2, 2)
child = ("import sys\\nfrom pathlib import Path\\nfrom atc_testkit import stages, workers\\n"
         "environ = {workers.POOL_DIRECTORY: sys.argv[1]}\\n"
         "print('CHILD', stages.nested(environ), stages.open_budget('verifier x', environ, Path(sys.argv[2])).active,"
         " stages.resolve_workers(None, environ, Path(sys.argv[2])).line(), flush=True)\\n")
clean = {name: value for name, value in os.environ.items() if name != workers.HELD}
done = subprocess.run([sys.executable, "-c", child, sys.argv[1], sys.argv[2]], env=clean, capture_output=True,
                      text=True, timeout=60)
print(done.stdout.strip() or done.stderr.strip(), flush=True)
"""


@pytest.mark.integration
def test_a_run_whose_ancestor_holds_tokens_is_nested_whatever_its_environment(tmp_path: Path,
                                                                                pool_dir: Path) -> None:
    """A verifier a test calls with its own environment, inside a stage that holds every token, waited on its
    ancestor's tokens forever. It finds the holder among its ancestors and runs outside the pool with one worker."""
    script = tmp_path / "nesting.py"
    script.write_text(NESTING_HOLDER, encoding="utf-8")
    done = subprocess.run([sys.executable, str(script), str(pool_dir), str(tmp_path / "absent.toml")],
                          capture_output=True, text=True, timeout=120)
    assert done.stdout.strip() == "CHILD True False workers: 1 (nested in a budgeted run)", done.stdout + done.stderr


@pytest.mark.integration
def test_a_holder_that_is_not_an_ancestor_leaves_a_run_in_the_pool(tmp_path: Path, pool_dir: Path) -> None:
    holder = start_holder(tmp_path, pool_dir, 2, 1, 60)
    try:
        assert not stages.nested({workers.POOL_DIRECTORY: str(pool_dir)})
        assert stages.open_budget("x", {workers.POOL_DIRECTORY: str(pool_dir)}, tmp_path / "absent.toml").active
    finally:
        holder.kill()
        holder.wait()


@pytest.mark.integration
def test_ancestors_name_the_parent_first() -> None:
    # A virtual environment's python.exe on Windows starts the base interpreter as its child: this process is the
    # parent or the grandparent.
    script = "import os\nfrom atc_testkit import children\nprint(os.getppid(), *children.ancestors())\n"
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True)
    parent, *chain = map(int, done.stdout.split())
    assert chain[0] == parent and os.getpid() in chain[:2]


@pytest.mark.unit
@pytest.mark.skipif(os.name != "nt", reason="a POSIX parent ID names the live parent")
@pytest.mark.parametrize(("created", "chain"), [
    ({10: 300, 20: 200, 30: 100}, [20, 30]),
    ({10: 300, 20: 200, 30: 250}, [20]),  # 30 ended and its ID went to a process created after 20
    ({10: 300, 20: 400, 30: 100}, []),  # 20 likewise, so 30 is no ancestor either
    ({10: 300, 20: 300, 30: 100}, [20, 30]),
    ({10: 300, 20: None, 30: 100}, []),  # 20 cannot be opened: no proof it is the parent
])
def test_the_ancestor_walk_stops_at_a_parent_id_a_later_process_reused(monkeypatch: pytest.MonkeyPatch,
                                                                       created: dict, chain: list[int]) -> None:
    monkeypatch.setattr(children, "_windows_parents", lambda: {10: 20, 20: 30, 30: 0})
    monkeypatch.setattr(children, "_windows_created", created.get)
    assert children.ancestors(10) == chain


@pytest.mark.unit
@pytest.mark.parametrize("text", ["test_worker_pool = -1\n", "test_worker_pool = 'all'\n",
                                  "test_worker_max_wait = 0\n", "test_worker_max_wait = 90000\n"])
def test_a_bad_pool_key_is_refused(tmp_path: Path, pool_dir: Path, text: str) -> None:
    host = tmp_path / "config.toml"
    host.write_text(text, encoding="utf-8")
    with pytest.raises(locations.Refusal) as refused:
        stages.open_budget("x", {workers.POOL_DIRECTORY: str(pool_dir)}, host)
    assert refused.value.token == stages.CONFIG_INVALID and refused.value.code == 9


@pytest.mark.unit
def test_the_wait_limit_is_the_callers_then_the_runs_then_the_host_files(tmp_path: Path, pool_dir: Path) -> None:
    host = tmp_path / "config.toml"
    host.write_text("test_worker_max_wait = 600\n", encoding="utf-8")
    named = {workers.POOL_DIRECTORY: str(pool_dir)}
    assert stages.open_budget("x", named, tmp_path / "absent.toml").max_wait == workers.MAX_WAIT_SECONDS
    assert stages.open_budget("x", named, host).max_wait == 600
    assert stages.open_budget("x", named, host, max_wait=900).max_wait == 900
    assert stages.open_budget("x", {**named, workers.MAX_WAIT: "1800"}, host, max_wait=900).max_wait == 1800


@pytest.mark.unit
def test_a_pool_directory_that_is_a_file_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "run"
    target.write_text("", encoding="utf-8")
    with pytest.raises(locations.Refusal) as refused:
        workers.Pool(target, 4)
    assert refused.value.token == workers.POOL_UNSUITABLE and refused.value.code == 9


# The pool across processes

@pytest.mark.integration
def test_two_runs_share_the_pool(tmp_path: Path, pool_dir: Path) -> None:
    holder = start_holder(tmp_path, pool_dir, 4, 3, 30)
    try:
        budget = workers.Budget(workers.Pool(pool_dir, 4), label="second")
        grant = budget.acquire("parallel", 3, 1)
        assert grant.count == 1 and grant.active == 1
        granted = stages.Workers(3, "default").granted(grant)
        assert granted.line() == "workers: 1 of 4 (default 3; host budget: 1 of 4 free, 1 run active)"
        budget.release(grant)
    finally:
        holder.kill()
        holder.wait()


@pytest.mark.integration
def test_a_killed_holder_gives_its_tokens_back(tmp_path: Path, pool_dir: Path) -> None:
    holder = start_holder(tmp_path, pool_dir, 4, 4, 60)
    pool = workers.Pool(pool_dir, 4)
    assert pool.free() == 0 and len(pool.status().runs) == 1
    holder.kill()
    holder.wait()
    budget = workers.Budget(pool, label="after", max_wait=SETTLE)
    grant = budget.acquire("parallel", 4, 4)
    assert grant.count == 4
    assert pool.status(budget.row.path).runs == ()
    assert [path.name for path in (pool_dir / workers.ROWS).glob("*.json")] == [budget.row.path.name]
    budget.release(grant)


@pytest.mark.integration
def test_a_run_killed_on_the_token_it_kept_gives_that_back_too(tmp_path: Path, pool_dir: Path) -> None:
    script = tmp_path / "keeper.py"
    script.write_text("import sys, time\nfrom pathlib import Path\nfrom atc_testkit import workers\n"
                      "budget = workers.Budget(workers.Pool(Path(sys.argv[1]), 4), label='keeper')\n"
                      "budget.release(budget.acquire('parallel', 4, 4), keep=1)\n"
                      "print('KEPT', flush=True)\ntime.sleep(120)\n", encoding="utf-8")
    keeper = subprocess.Popen([sys.executable, str(script), str(pool_dir)], stdout=subprocess.PIPE, text=True)
    pool = workers.Pool(pool_dir, 4)
    try:
        assert keeper.stdout.readline().startswith("KEPT")
        assert pool.free() == 3 and [(row.label, row.tokens) for row in pool.status().runs] == [("keeper", 1)]
    finally:
        keeper.kill()
        keeper.wait()
    budget = workers.Budget(pool, label="after", max_wait=SETTLE)  # a killed launcher's child ends a moment later
    budget.release(budget.acquire("parallel", 4, 4))
    assert budget.pool.status(budget.row.path).runs == ()


@pytest.mark.integration
def test_a_row_nobody_holds_is_stale_whatever_its_pid(pool_dir: Path) -> None:
    pool = workers.Pool(pool_dir, 2)
    stale = pool_dir / workers.ROWS / f"{os.getpid()}-deadbeef.json"
    stale.write_text(json.dumps({"pid": os.getpid(), "label": "reused pid", "stage": "parallel", "tokens": [1, 2],
                                 "want": 2, "floor": 2, "granted_at": time.time(), "waiting_since": None,
                                 "reserved": 0}), encoding="utf-8")
    assert pool.status(prune=False).runs == () and stale.exists()
    assert pool.status().runs == () and not stale.exists()


@pytest.mark.integration
def test_a_run_waits_for_its_floor_and_reports_it(tmp_path: Path, pool_dir: Path,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    holder = start_holder(tmp_path, pool_dir, 2, 2, 2, label="first")
    try:
        wait_file = tmp_path / "wait.txt"
        budget = workers.Budget(workers.Pool(pool_dir, 2), label="second", max_wait=SETTLE + 2, wait_file=wait_file)
        grant = budget.acquire("parallel", 2, 2)
        assert grant.count == 2 and grant.waited > 0
        assert workers.wait_total(wait_file) == pytest.approx(budget.waited, abs=0.2)
        out = capsys.readouterr().out
        assert "WAIT host workers: parallel needs 2 (wants 2), 0 of 2 free; 1 run active, oldest first pid" in out
        assert "host budget: waited" in stages.Workers(2, "default").granted(grant).line()
        budget.release(grant)
    finally:
        holder.kill()
        holder.wait()


@pytest.mark.integration
def test_the_turnstile_holds_free_tokens_for_the_run_waiting_first(tmp_path: Path, pool_dir: Path) -> None:
    script = tmp_path / "turnstile.py"
    script.write_text("import os, sys, time\nfrom pathlib import Path\nfrom atc_testkit import workers\n"
                      "pool = workers.Pool(Path(sys.argv[1]), 4)\nassert pool.try_take(0)\n"
                      "print('TURNSTILE', flush=True)\ntime.sleep(2)\n", encoding="utf-8")
    head = subprocess.Popen([sys.executable, str(script), str(pool_dir)], stdout=subprocess.PIPE, text=True)
    assert head.stdout.readline().startswith("TURNSTILE")
    try:
        started = time.monotonic()
        budget = workers.Budget(workers.Pool(pool_dir, 4), label="later", max_wait=SETTLE)
        grant = budget.acquire("serial", 1, 1)
        assert grant.count == 1 and time.monotonic() - started >= 1
        budget.release(grant)
    finally:
        head.kill()
        head.wait()


@pytest.mark.integration
def test_a_wait_past_its_limit_names_what_it_waited_behind(tmp_path: Path, pool_dir: Path) -> None:
    holder = start_holder(tmp_path, pool_dir, 2, 2, 60, label="atc integrate demo")
    try:
        budget = workers.Budget(workers.Pool(pool_dir, 2), label="late", max_wait=1)
        with pytest.raises(workers.WaitTimeout) as refused:
            budget.acquire("parallel", 2, 2)
        assert refused.value.token == workers.WAIT_TIMEOUT and refused.value.code == 124
        assert "behind: atc integrate demo pid" in refused.value.detail
        assert refused.value.detail.endswith("\nhint: atc doctor")
    finally:
        holder.kill()
        holder.wait()


@pytest.mark.integration
def test_the_stages_take_tokens_per_stage_and_nest_their_children(tmp_path: Path, pool_dir: Path) -> None:
    budget = workers.Budget(workers.Pool(pool_dir, 6), label="stages")
    seen: list[tuple[str, int, str | None]] = []

    def fake(command, *, cwd, env, log, private=False) -> int:
        seen.append((log.name, budget.pool.free(), env.get(workers.HELD)))
        return 0

    stage_list = [Stage("parallel", "a"), Stage("serial", "b"), Stage("interactive", "c")]
    outcome = stages.run_stages(["runner"], [], cwd=tmp_path, stage_list=stage_list, env_for=lambda stage: {},
                                options_for=lambda stage: (), log_for=lambda stage: tmp_path / stage.name,
                                workers=stages.Workers(4, "default"), run=fake, budget=budget)
    assert outcome.token is None
    assert [(name, free) for name, free, _ in seen] == [("parallel", 2), ("serial", 5), ("interactive", 5)]
    assert {held for _, _, held in seen} == {budget.held_id()}
    assert budget.pool.free() == 6


STAGES = [Stage("parallel", "a"), Stage("serial", "b"), Stage("interactive", "c")]


def pooled_stages(tmp_path: Path, budget: workers.Budget, run, **options) -> stages.Outcome:
    """The three stages on ``budget``, the parallel one asking for 4 workers."""
    return stages.run_stages(["runner"], [], cwd=tmp_path, stage_list=STAGES, env_for=lambda stage: {},
                             options_for=lambda stage: (), log_for=lambda stage: tmp_path / stage.name,
                             workers=stages.Workers(4, "default"), run=run, budget=budget, **options)


@pytest.mark.integration
def test_a_run_waits_once_though_another_takes_every_token_its_parallel_stage_gives_back(tmp_path: Path,
                                                                                         pool_dir: Path) -> None:
    """The later stages run on the token the run kept while a run queued behind it holds all the others."""
    budget = workers.Budget(workers.Pool(pool_dir, 4), label="stages", max_wait=SETTLE)
    script = tmp_path / "next.py"
    script.write_text("import sys, time\nfrom pathlib import Path\nfrom atc_testkit import workers\n"
                      "budget = workers.Budget(workers.Pool(Path(sys.argv[1]), 4), label='next', max_wait=20)\n"
                      "print('HELD', budget.acquire('parallel', 4, 3).count, flush=True)\ntime.sleep(120)\n",
                      encoding="utf-8")
    queued: list[subprocess.Popen] = []
    seen: list[tuple[str, int, dict]] = []

    def fake(command, *, cwd, env, log, private=False) -> int:
        if log.name == "parallel":
            queued.append(subprocess.Popen([sys.executable, str(script), str(pool_dir)], stdout=subprocess.PIPE,
                                           text=True))
            assert queued[0].stdout.readline().startswith("WAIT host workers: parallel needs 3 ")
        elif log.name == "serial":
            assert queued[0].stdout.readline().startswith("HELD 3")
        seen.append((log.name, budget.pool.free(), own_row(budget)))
        return 0

    try:
        assert pooled_stages(tmp_path, budget, fake).token is None
        assert [(name, free, row["stage"], len(row["tokens"])) for name, free, row in seen] == [
            ("parallel", 0, "parallel", 4), ("serial", 0, "serial", 1), ("interactive", 0, "interactive", 1)]
        assert budget.waited == 0 and budget.pool.free() == 1
    finally:
        for process in queued:
            process.kill()
            process.wait()


@pytest.mark.integration
def test_the_row_of_a_run_on_its_kept_token_shows_that_token_and_its_stage(tmp_path: Path, pool_dir: Path) -> None:
    budget = workers.Budget(workers.Pool(pool_dir, 6), label="stages", per_worker=GIB)
    rows: dict[str, dict] = {}

    def fake(command, *, cwd, env, log, private=False) -> int:
        rows[log.name] = own_row(budget)
        time.sleep(0.05)
        return 0

    assert pooled_stages(tmp_path, budget, fake).token is None
    parallel, serial = rows["parallel"], rows["serial"]
    assert (len(parallel["tokens"]), parallel["reserved"]) == (4, 4 * GIB)
    assert parallel["limit"].startswith("workers: 4 of 6")
    assert (len(serial["tokens"]), serial["want"], serial["reserved"], serial["limit"]) == (1, 1, GIB, "")
    assert serial["log"] == str(tmp_path / "serial")
    # the kept token counts as newly granted: the memory of the stage it starts is not in use yet
    assert parallel["granted_at"] < serial["granted_at"] < rows["interactive"]["granted_at"]


@pytest.mark.integration
@pytest.mark.parametrize(("reused", "free"), [
    ({"serial", "interactive"}, [("run", "parallel", 2), ("REUSED", "serial", 6), ("REUSED", "interactive", 6)]),
    ({"serial"}, [("run", "parallel", 2), ("REUSED", "serial", 5), ("run", "interactive", 5)]),
    ({"interactive"}, [("run", "parallel", 2), ("run", "serial", 5), ("REUSED", "interactive", 6)]),
    ({"parallel"}, [("REUSED", "parallel", 6), ("run", "serial", 5), ("run", "interactive", 5)]),
])
def test_a_run_keeps_a_token_only_for_a_later_stage_it_runs(tmp_path: Path, pool_dir: Path, reused: set[str],
                                                            free: list[tuple[str, str, int]]) -> None:
    budget = workers.Budget(workers.Pool(pool_dir, 6), label="stages")
    seen: list[tuple[str, str, int]] = []
    asked: list[str] = []

    class Clock:
        def stage(self, name, seconds, count, result, **options) -> None:
            if result == "REUSED":
                seen.append((result, name, budget.pool.free()))

    def fake(command, *, cwd, env, log, private=False) -> int:
        assert asked == ["parallel", "serial", "interactive"]
        seen.append(("run", log.name, budget.pool.free()))
        return 0

    def paths_for(stage: Stage) -> list[str] | None:
        asked.append(stage.name)
        return None if stage.name in reused else []

    assert pooled_stages(tmp_path, budget, fake, clock=Clock(), paths_for=paths_for).token is None
    assert seen == free and budget.pool.free() == 6


@pytest.mark.integration
@pytest.mark.parametrize("last", ["parallel", "serial"])
@pytest.mark.parametrize("ending", [1, stages.stall.Stalled, KeyboardInterrupt])
def test_a_stage_that_fails_stalls_or_is_interrupted_leaves_no_token(tmp_path: Path, pool_dir: Path, last: str,
                                                                     ending) -> None:
    budget = workers.Budget(workers.Pool(pool_dir, 6), label="stages")

    def fake(command, *, cwd, env, log, private=False) -> int:
        if log.name != last:
            return 0
        if ending == 1:
            return 1
        raise ending.__new__(ending)

    if ending is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            pooled_stages(tmp_path, budget, fake)
    else:
        outcome = pooled_stages(tmp_path, budget, fake)
        assert outcome.stage.name == last and outcome.token in (stages.TESTS_FAILED, stages.STALL)
    assert budget.pool.free() == 6 and budget.pool.status().runs == ()


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="the stage Job is Windows only")
def test_a_stage_tree_ends_with_the_process_holding_its_tokens(tmp_path: Path, pool_dir: Path) -> None:
    script = tmp_path / "stage.py"
    script.write_text(
        "import sys, time\nfrom pathlib import Path\nfrom atc_testkit import desktop, workers\n"
        "budget = workers.Budget(workers.Pool(Path(sys.argv[1]), 2), label='stage')\n"
        "grant = budget.acquire('parallel', 1, 1)\n"
        "process, _ = desktop.start([sys.executable, '-c', 'import time; time.sleep(120)'], cwd='.', env=dict(__import__('os').environ), private=False)\n"
        "job = workers.StageJob(process)\nprint('CHILD', process.pid, flush=True)\ntime.sleep(120)\n",
        encoding="utf-8")
    holder = subprocess.Popen([sys.executable, str(script), str(pool_dir)], stdout=subprocess.PIPE, text=True)
    child = _handle(int(holder.stdout.readline().split()[1]))
    try:
        holder.kill()
        holder.wait()
        assert _ends_within(child, SETTLE)
    finally:
        ctypes.windll.kernel32.CloseHandle(child)


def _handle(pid: int) -> int:
    """A handle to the live process ``pid``: it names that process only, where a PID a loaded host hands to a new
    process within seconds."""
    handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    assert handle, f"process {pid} is not running"
    return handle


def _ends_within(handle: int, seconds: float) -> bool:
    return ctypes.windll.kernel32.WaitForSingleObject(handle, int(seconds * 1000)) == WAIT_OBJECT_0


# the scratch run (testrun.run)

@pytest.mark.unit
def test_test_run_asks_the_default_or_its_n_cut_by_memory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 24)
    pooled = {workers.POOL_DIRECTORY: str(tmp_path / "run")}
    assert testrun._worker_request(["tests"], tmp_path, pooled) == (stages.Workers(18, "default"),
                                                                   ["tests", "-n", "auto"])
    assert testrun._worker_request(["tests"], tmp_path, pooled, xdist=False) == (None, ["tests"])
    assert testrun._worker_request(["-n", "0"], tmp_path, pooled) == (None, ["-n", "0"])
    memory(monkeypatch, int(1.75 * GIB))
    cut, arguments = testrun._worker_request(["-n", "8", "x"], tmp_path, pooled)
    assert (cut.count, cut.floor(), arguments) == (3, 3, ["-n", "3", "x"])
    assert testrun._worker_request(["--numprocesses=2"], tmp_path, pooled) == (stages.Workers(2, "flag"),
                                                                              ["--numprocesses=2"])
    default, arguments = testrun._worker_request(["-nauto"], tmp_path, pooled)
    assert (default.count, default.floor()) == (18, 2)
    granted, line = testrun.granted_arguments(arguments, workers.Grant(2, (1, 2), 0, 2, 18, 1, True), 18, default)
    assert granted == ["-n", "2", "--dist", "loadgroup"]
    for own in (["--dist", "loadfile"], ["--dist=load"]):
        kept = testrun.granted_arguments([*own, "-n", "4"], workers.Grant(4), 4, stages.Workers(4, "flag"))[0]
        assert kept == [*own, "-n", "4"]
    assert line == "workers: 2 of 18 (default 18; host budget: 2 of 18 free, 1 run active)"
    assert testrun.granted_arguments(["-n", "0"], workers.Grant(1), 1, None) == (["-n", "0"], "")
    one = workers.Grant(1, (1, 1), 0, 1, 18, 1, True)
    assert testrun.granted_arguments(["-n", "auto", "tests"], one, 18, default)[0] == ["-n", "0", "tests"]
    assert testrun.granted_arguments(["-n", "4", "tests"], one, 4, default)[0] == ["-n", "1", "tests"]


TURNSTILE = ("import sys, time\nfrom pathlib import Path\nfrom atc_testkit import workers\n"
             "assert workers.Pool(Path(sys.argv[1]), 1).try_take(0)\nprint('TURNSTILE', flush=True)\ntime.sleep(120)\n")


def hold_turnstile(tmp_path: Path, pool: Path) -> subprocess.Popen:
    """A process that holds the pool's turnstile, so every other run waits."""
    script = tmp_path / "turnstile.py"
    script.write_text(TURNSTILE, encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(script), str(pool)], stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline().startswith("TURNSTILE")
    return process


def small_tree(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    (tree / "tests").mkdir(parents=True)
    (tree / "tests" / "test_ok.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    (tree / "pyproject.toml").write_text('[project]\nname = "small"\nversion = "1"\n', encoding="utf-8")
    return tree


@pytest.mark.integration
def test_an_interrupt_while_queued_stops_the_run_with_130(tmp_path: Path, pool_dir: Path, atc_tmp: Path,
                                                          monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    head = hold_turnstile(tmp_path, pool_dir)
    try:
        def interrupted(self, total: float) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(workers.Budget, "_write_wait", interrupted)
        environ = {**os.environ, workers.POOL_DIRECTORY: str(pool_dir)}
        try:
            code = testrun.run(["--scratch", "q", "--task", "ATC-0044", "--tree", str(small_tree(tmp_path)), "--python", sys.executable,
                                "--", "tests"], environ)
        except KeyboardInterrupt:
            pytest.fail("the interrupt left the scratch run as a traceback")
        assert code == testrun.INTERRUPTED_EXIT == 130
        out = capsys.readouterr().out
        assert testrun.QUEUE_INTERRUPTED in out and "PASS" not in out
        pool = workers.Pool(pool_dir, stages.pool_size(stages.host_table(environ)))
        assert pool.free() == pool.size and all(not row.tokens for row in pool.status().runs)
    finally:
        head.kill()
        head.wait()


@pytest.mark.integration
def test_a_cli_run_past_its_wait_limit_exits_124_with_the_token(tmp_path: Path, pool_dir: Path,
                                                                atc_tmp: Path) -> None:
    head = hold_turnstile(tmp_path, pool_dir)
    try:
        home = tmp_path / "home"
        home.mkdir()
        environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
        environment.update({workers.POOL_DIRECTORY: str(pool_dir), workers.MAX_WAIT: "1", "HOME": str(home),
                            "USERPROFILE": str(home), "PYTHONIOENCODING": "utf-8"})
        wrapper = ("import sys\nfrom atc_testkit import testrun\nfrom atc_testkit.locations import Refusal\n"
                   "try:\n    sys.exit(testrun.run(sys.argv[1:]))\n"
                   "except Refusal as refusal:\n    print(f'{refusal.token} {refusal.detail}', file=sys.stderr)\n"
                   "    sys.exit(refusal.code)\n")
        run = subprocess.run([sys.executable, "-c", wrapper, "--scratch", "w", "--task", "ATC-0044",
                              "--tree", str(small_tree(tmp_path)), "--python", sys.executable, "--", "tests"],
                             env=environment, capture_output=True, text=True, encoding="utf-8",
                             stdin=subprocess.DEVNULL, timeout=SETTLE * 3)
        assert run.returncode == 124, run.stdout + run.stderr
        assert run.stderr.startswith(f"{workers.WAIT_TIMEOUT} "), run.stderr
        assert "hint: atc doctor" in run.stderr and "PASS" not in run.stdout
    finally:
        head.kill()
        head.wait()


@pytest.mark.integration
def test_a_flag_above_the_pool_runs_the_pool_size_and_names_it(tmp_path: Path, pool_dir: Path,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    budget = workers.Budget(workers.Pool(pool_dir, 2), label="flag")
    flag = stages.Workers(8, stages.SOURCE_FLAG)
    grant = budget.acquire("parallel", flag.count, flag.floor())
    assert grant.count == 2
    assert flag.granted(grant).line() == "workers: 2 of 2 (flag 8, host pool: 2)"
    cut = stages.Workers(6, stages.SOURCE_FLAG, 8, "memory ceiling: 7.0 GiB available")
    assert cut.granted(grant).line() == \
        "workers: 2 of 2 (flag 8, memory ceiling: 7.0 GiB available, host pool: 2)"
    assert testrun.granted_arguments(["-n", "8", "tests"], grant, 8, flag) == \
        (["-n", "2", "tests", "--dist", "loadgroup"], "workers: 2 of 2 (flag 8, host pool: 2)")
    budget.release(grant)
    seen: list[list[str]] = []

    def fake(command, *, cwd, env, log, private=False) -> int:
        seen.append(list(command))
        return 0

    outcome = stages.run_stages(["runner"], [], cwd=tmp_path, stage_list=[Stage("parallel", "a")],
                                env_for=lambda stage: {}, options_for=lambda stage: (),
                                log_for=lambda stage: tmp_path / stage.name, workers=flag, run=fake, budget=budget)
    assert outcome.token is None and seen and seen[0][seen[0].index("-n") + 1] == "2"
    assert "workers: 2 of 2 (flag 8, host pool: 2)" in capsys.readouterr().out
    assert stages.Workers(8, stages.SOURCE_FLAG).granted(workers.Grant(8)).line() == "workers: 8 (flag)"


# Calibration and visibility

@pytest.mark.unit
def test_a_project_record_beats_the_default_and_a_declaration_beats_the_record(tmp_path: Path,
                                                                                pool_dir: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "recorded-project"\n', encoding="utf-8")
    environ = {workers.POOL_DIRECTORY: str(pool_dir)}
    assert stages.worker_memory_source(root, environ) == (256 * workers.MIB, "default")
    for value in (100, 160, 120):
        workers.record_memory(pool_dir, "recorded-project", value * workers.MIB)
    assert stages.worker_memory_source(root, environ) == (200 * workers.MIB, "recorded")
    assert stages.worker_memory_source(root, {**environ, "CI": "true"}) == (256 * workers.MIB, "default")
    workers.record_memory(pool_dir, "recorded-project", 10 * workers.MIB)
    for _ in range(workers.RECORDED_RUNS):
        workers.record_memory(pool_dir, "recorded-project", 10 * workers.MIB)
    assert stages.worker_memory_source(root, environ) == (workers.RECORD_LEAST_MIB * workers.MIB, "recorded")
    (root / "pyproject.toml").write_text('[project]\nname = "recorded-project"\n[tool.atc-testkit]\n'
                                         'worker_memory_mib = 300\n', encoding="utf-8")
    assert stages.worker_memory_source(root, environ) == (300 * workers.MIB, "pyproject")


@pytest.mark.unit
@pytest.mark.parametrize(("tree", "recorded"), [(True, 150), (False, 600)])
def test_a_pooled_stage_records_its_peak_per_worker_from_four_workers(monkeypatch: pytest.MonkeyPatch,
                                                                     pool_dir: Path, tree: bool,
                                                                     recorded: int) -> None:
    peaks = iter([3 * 400 * workers.MIB, 4 * 150 * workers.MIB])
    monkeypatch.setattr(workers, "take_peak", lambda: next(peaks))
    monkeypatch.setattr(workers, "PEAK_IS_TREE", tree)
    budget = workers.Budget(workers.Pool(pool_dir, 6), label="calibrate", memory_key="calibrated")
    for count in (3, 4):
        budget.release(budget.acquire("parallel", count, count))
    assert json.loads((pool_dir / workers.MEMORY / "calibrated.json").read_text(encoding="utf-8")) == \
        {"per_worker": [recorded * workers.MIB]}


@pytest.mark.unit
def test_a_partial_release_records_the_stage_on_the_whole_grant_and_an_unrecorded_one_nothing(
        monkeypatch: pytest.MonkeyPatch, pool_dir: Path) -> None:
    monkeypatch.setattr(workers, "take_peak", lambda: 6 * 150 * workers.MIB)
    monkeypatch.setattr(workers, "PEAK_IS_TREE", True)
    budget = workers.Budget(workers.Pool(pool_dir, 6), label="calibrate", memory_key="calibrated")
    left = budget.release(budget.acquire("parallel", 6, 6), keep=5)
    assert left.count == len(left.tokens) == 5 and budget.pool.free() == 1
    assert budget.release(left, keep=5, record=False) == left
    assert budget.release(left, record=False).tokens == () and budget.pool.free() == 6
    assert json.loads((pool_dir / workers.MEMORY / "calibrated.json").read_text(encoding="utf-8")) == \
        {"per_worker": [150 * workers.MIB]}


@pytest.mark.unit
def test_a_processs_own_row_stays_alive_when_its_lock_does_not_conflict_with_itself(
        monkeypatch: pytest.MonkeyPatch, pool_dir: Path) -> None:
    budget = workers.Budget(workers.Pool(pool_dir, 2), label="own")
    grant = budget.acquire("parallel", 1, 1)
    probed: list[int] = []

    def posix_lock(fd: int, offset: int) -> bool:
        probed.append(offset)
        return True

    monkeypatch.setattr(workers, "_try_lock", posix_lock)
    monkeypatch.setattr(workers, "_unlock", lambda fd, offset: None)
    try:
        assert [row.label for row in budget.pool.rows()] == ["own"]
        assert budget.row.path.exists() and workers.ROW_LOCK_OFFSET not in probed
        monkeypatch.setattr(Path, "open", lambda path, *_args, **_options: pytest.fail(f"opened {path}"))
        assert [row.label for row in workers.holders(pool_dir)] == ["own"]
    finally:
        monkeypatch.undo()
        budget.release(grant)


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="the stage Job is Windows only")
def test_a_stage_job_keeps_the_trees_committed_peak() -> None:
    process = subprocess.Popen([sys.executable, "-c", "b = bytearray(200 * 2 ** 20)"])
    job = workers.StageJob(process)
    process.wait()
    job.close()
    assert workers.take_peak() >= 200 * workers.MIB
    assert workers.take_peak() is None


@pytest.mark.unit
def test_only_the_default_asks_one_worker_per_eight_collected_tests() -> None:
    default = stages.Workers(18, "default")
    assert default.capped(None) == default and default.capped(400) == default
    assert default.capped(31) == stages.Workers(4, "default", 18, "31 tests collected, 8 per worker")
    assert default.capped(3).count == workers.FLOOR
    assert stages.Workers(8, "flag").capped(3) == stages.Workers(8, "flag")
    for kept in (stages.Workers(12, stages.SOURCE_HOST), stages.Workers(1, stages.SOURCE_NESTED)):
        assert kept.capped(20) == kept


@pytest.mark.unit
def test_collected_items_reads_pytests_count(tmp_path: Path) -> None:
    def printing(text: str) -> list[str]:
        return [sys.executable, "-c", f"print({text!r})"]

    assert stages.collected_items(printing("a\n1851 tests collected in 1.44s"), tmp_path, os.environ) == 1851
    assert stages.collected_items(printing("12/40 tests collected (28 deselected) in 0.5s"), tmp_path,
                                  os.environ) == 12
    assert stages.collected_items(printing("no tests collected in 0.1s"), tmp_path, os.environ) == 0
    assert stages.collected_items(printing("ERROR"), tmp_path, os.environ) is None


@pytest.mark.unit
def test_the_workers_line_goes_into_the_logs_header_and_names_a_jobserver(monkeypatch: pytest.MonkeyPatch) -> None:
    header = stages.log_header(["pytest"], ".", "private", {stages.WORKERS_LINE: "workers: 4 of 18 (default 18)"})
    assert "\nworkers: 4 of 18 (default 18)\ntime slack: " in header
    assert "workers:" not in stages.log_header(["pytest"], ".", "private", {})
    monkeypatch.setenv("MAKEFLAGS", " -j8 --jobserver-auth=fifo:/tmp/j")
    assert stages.Workers(4, "flag").line() == "workers: 4 (flag; make jobserver present, not joined)"
    monkeypatch.setenv("MAKEFLAGS", "-k")
    assert stages.Workers(4, "flag").line() == "workers: 4 (flag)"


@pytest.mark.integration
def test_the_stages_collect_first_and_note_the_log_and_limit_on_the_row(tmp_path: Path, pool_dir: Path,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    budget = workers.Budget(workers.Pool(pool_dir, 6), label="stages")
    seen: list[tuple[list[str], dict, list]] = []

    def fake(command, *, cwd, env, log, private=False) -> int:
        rows = [(row.log, row.limit) for row in budget.pool.rows()]
        own = own_row(budget)
        seen.append((list(command), dict(env), [(own["log"], own["limit"]), *rows]))
        return 0

    outcome = stages.run_stages(["runner"], [], cwd=tmp_path, stage_list=[Stage("parallel", "a")],
                                env_for=lambda stage: {}, options_for=lambda stage: (),
                                log_for=lambda stage: tmp_path / stage.name, workers=stages.Workers(6, "default"),
                                run=fake, budget=budget, count=lambda command, cwd, env: 9)
    assert outcome.token is None
    command, env, rows = seen[0]
    assert command[command.index("-n") + 1] == "2"
    line = env[stages.WORKERS_LINE]
    assert line.startswith("workers: 2 of 6 (default 6, 9 tests collected, 8 per worker")
    assert rows[0] == (str(tmp_path / "parallel"), line) and line in capsys.readouterr().out


@pytest.mark.integration
@pytest.mark.parametrize("pooled", [False, True])
def test_only_a_pooled_default_stage_collects_first(tmp_path: Path, pool_dir: Path, pooled: bool) -> None:
    budget = workers.Budget(workers.Pool(pool_dir, 6) if pooled else None, label="stages")
    counted: list[list[str]] = []
    seen: list[list[str]] = []

    def count(command, cwd, env) -> int:
        counted.append(list(command))
        return 9

    def fake(command, *, cwd, env, log, private=False) -> int:
        seen.append(list(command))
        return 0

    for chosen in (stages.Workers(6, "default"), stages.Workers(6, stages.SOURCE_HOST)):
        outcome = stages.run_stages(["runner"], [], cwd=tmp_path, stage_list=[Stage("parallel", "a")],
                                    env_for=lambda stage: {}, options_for=lambda stage: (),
                                    log_for=lambda stage: tmp_path / stage.name, workers=chosen, run=fake,
                                    budget=budget, count=count)
        assert outcome.token is None
    assert len(counted) == (1 if pooled else 0)
    assert [command[command.index("-n") + 1] for command in seen] == (["2", "6"] if pooled else ["6", "6"])


# Registered work beside test runs (docs/WORKFLOW.md § Sharing the host)

OLD_ROOM = """
import json, sys, time
from pathlib import Path
now, ramping = time.time(), 0
for path in Path(sys.argv[1]).glob("*.json"):
    row = json.loads(path.open("rb").read(4096).decode().strip())
    if row["granted_at"] is not None and now - row["granted_at"] < 60:
        ramping += int(row["reserved"])
print(ramping)
"""


@pytest.mark.integration
def test_the_memory_ceiling_subtracts_a_claim_that_is_not_taken_yet(tmp_path: Path, pool_dir: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    memory(monkeypatch, 9 * GIB)
    with host_setup.registered(pool_dir, host_setup.pooled(memory=5 * GIB), used=GIB):
        reading = host.read(workers.Pool(pool_dir, 8), turnstile=False)
        budget = workers.Budget(workers.Pool(pool_dir, 8), label="beside", per_worker=GIB)
        grant = budget.acquire("parallel", 8, 2)
        assert grant.count == 4 and grant.memory.startswith("memory ceiling: 5.0 GiB available")
        budget.release(grant)
        part = workers.Budget(workers.Pool(pool_dir, 8), label="inside", per_worker=GIB, inside=reading.running[0].id)
        grant = part.acquire("parallel", 8, 2)
        assert grant.count == 8 and grant.memory == ""
        part.release(grant)
        # what a verification's row says to the test runner a project vendors, 0.22.0 included
        old = subprocess.run([sys.executable, "-c", OLD_ROOM, str(pool_dir / workers.ROWS)], capture_output=True,
                             text=True, check=True)
        assert old.stdout.strip() == "0"


INSIDE = """
import os, sys
from pathlib import Path
from atc_testkit import locations, stages, workers
environ = {workers.POOL_DIRECTORY: sys.argv[1]}
try:
    budget = stages.open_budget("atc test GAMMA-0007", environ, Path(sys.argv[2]), quiet=True)
    print(budget.active, budget.inside is not None, budget.quiet, stages.resolve_workers(None, environ,
          Path(sys.argv[2])).count > 1)
except locations.Refusal as refusal:
    print(refusal.token, refusal.code, refusal.detail)
"""


@pytest.mark.integration
@pytest.mark.parametrize("off", [False, True])
@pytest.mark.parametrize("processors", [1, 6])
def test_a_test_run_inside_atc_run_is_refused(tmp_path: Path, pool_dir: Path, off: bool, processors: int) -> None:
    config = tmp_path / "config.toml"
    config.write_text("test_worker_pool = 0\n" if off else "", encoding="utf-8")
    code, out, err = host_setup.inside(pool_dir, host_setup.need(processors=processors), sys.executable, "-c", INSIDE,
                                       str(pool_dir), str(config), tokens=list(range(1, processors)))
    assert code == 0, err
    assert out.startswith("HOST_NESTED 9 atc test GAMMA-0007 is inside atc run of alpha ALPHA-0012, pid ")
    assert out.strip().endswith("; run it on its own")


@pytest.mark.integration
def test_a_test_run_inside_a_verification_is_in_the_pool_and_no_window_cuts_it(tmp_path: Path, pool_dir: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(f'host_quiet = ["{host_setup.window_now()}"]\n', encoding="utf-8")
    code, out, err = host_setup.inside(pool_dir, host_setup.pooled(), sys.executable, "-c", INSIDE, str(pool_dir),
                                       str(config))
    assert code == 0 and out.strip() == f"True True None {workers.default_pool_size(os.cpu_count() or 1) > 1}", err


@pytest.mark.integration
def test_a_reading_names_the_verification_a_test_run_descends_from(tmp_path: Path, pool_dir: Path) -> None:
    script = ("import subprocess, sys\nsys.exit(subprocess.run([sys.executable, *sys.argv[1:]]).returncode)")
    holder = tmp_path / "holder.py"
    holder.write_text(HOLDER, encoding="utf-8")
    outside = start_holder(tmp_path, pool_dir, 18, 2, 60, label="outside")
    try:
        with host_setup.registered(pool_dir, host_setup.pooled(), sys.executable, "-c", script, str(holder),
                                   str(pool_dir), "18", "part", "2", "60"):
            deadline, found = time.monotonic() + SETTLE, {}
            while len(found) < 2 and time.monotonic() < deadline:
                time.sleep(0.1)
                reading = host.read(workers.Pool(pool_dir, 18), turnstile=False)
                found = {run.label: run.inside for run in reading.tests}
            assert found == {"outside": None, "part": reading.running[0].id}
    finally:
        outside.kill()
        outside.wait()


@pytest.mark.integration
def test_registered_work_that_was_killed_claims_nothing(pool_dir: Path) -> None:
    pool = workers.Pool(pool_dir, 18)
    with host_setup.registered(pool_dir, host_setup.need(memory=5 * GIB)) as process:
        assert host.untaken(host.read(pool, turnstile=False), time.time()) == 5 * GIB
        process.kill()
        process.wait()
        deadline = time.monotonic() + SETTLE  # a killed launcher's child ends a moment later
        while host.read(pool, turnstile=False, prune=False).running and time.monotonic() < deadline:
            time.sleep(0.05)
        assert host.read(pool, turnstile=False, prune=False).running == ()
        assert len(list((pool_dir / workers.ROWS).glob("*.json"))) == 1
        assert host.read(pool, turnstile=False).running == ()
        assert list((pool_dir / workers.ROWS).glob("*.json")) == []

def registered_waiter(pool: Path, claimed: host.Need, *blocks: str) -> workers._OwnRow:
    workers.Pool(pool, 18)
    row = workers._OwnRow(pool / workers.ROWS, f"{claimed.name()} {claimed.kind}")
    row.update(**{**host.entry(claimed), "waiting_since": time.time() - 1500, "blocks": list(blocks)})
    return row


@pytest.mark.integration
def test_a_run_pauses_for_a_kept_place_and_the_pause_counts_as_its_wait(
        pool_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    pool = workers.Pool(pool_dir, 4)
    waiter = registered_waiter(pool_dir, host_setup.need(), "memory")
    passes: list[int] = []

    def slept(seconds: float) -> None:
        passes.append(pool.free())
        assert pool.try_take(0), "a paused run holds the turnstile"
        pool.give([0])
        if len(passes) == 2:
            waiter.remove()
        real(0.05)

    real = time.sleep
    monkeypatch.setattr(workers.time, "sleep", slept)
    try:
        inside = workers.Budget(pool, label="part", inside="v")
        inside.release(inside.acquire("parallel", 4, 4))
        assert passes == []
        budget = workers.Budget(pool, label="tests")
        grant = budget.acquire("tests", 4, 2)
    finally:
        waiter.remove()
    assert passes == [4, 4] and grant.count == 4 and grant.waited > 0 and budget.waited == grant.waited
    assert ("WAIT host workers: tests needs 2 (wants 4); the place of alpha ALPHA-0012 is kept (memory)"
            in capsys.readouterr().out)


@pytest.mark.integration
def test_a_pause_past_the_wait_limit_names_the_work_it_waited_for(pool_dir: Path) -> None:
    waiter = registered_waiter(pool_dir, host_setup.need(), "tokens")
    try:
        with pytest.raises(workers.WaitTimeout) as refused:
            workers.Budget(workers.Pool(pool_dir, 4), label="tests", max_wait=0.5).acquire("tests", 4, 2)
        assert "behind: alpha ALPHA-0012 run pid " in refused.value.detail
        assert "waiting 25m for its start" in refused.value.detail
    finally:
        waiter.remove()


@pytest.mark.integration
def test_heavy_work_whose_place_is_kept_starts_before_a_run_that_waits_for_the_whole_pool(
        tmp_path: Path, pool_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """With 8 of 18 tokens free, the run holds the turnstile until the place is kept; then the heavy work takes six."""
    holder = start_holder(tmp_path, pool_dir, 18, 10, 120)
    pool = workers.Pool(pool_dir, 18)
    claimed = host_setup.need(processors=6)
    row = registered_waiter(pool_dir, claimed)
    settings = host.settings({}, tmp_path / "absent.toml")
    settings = replace(settings, pool=18, cpus=24)
    turnstiles: list[bool] = []
    real = time.sleep

    def another_process_polls(seconds: float) -> None:
        with host.deciding(pool) as decides:
            assert decides
            turnstile = pool.try_take(0)
            turnstiles.append(turnstile)
            if held:  # the place is no longer kept, so the run holds the turnstile again
                budget.max_wait = 0
                return
            verdict = host.startable(host.read(pool, turnstile=turnstile), settings, time.time())[row.id]
            if verdict.start:
                taken = [index for index in range(1, 19) if len(held) < 6 and pool.try_take(index)
                         and not held.append(index)]
                assert len(taken) == 6
                row.update(granted_at=time.time(), waiting_since=None, blocks=[], tokens=taken)
                holder.kill()
            else:
                row.update(blocks=sorted(verdict.pauses))
            if turnstile:
                pool.give([0])
        real(0.05)

    held: list[int] = []
    monkeypatch.setattr(workers.time, "sleep", another_process_polls)
    try:
        budget = workers.Budget(pool, label="tests", max_wait=SETTLE)
        with pytest.raises(workers.WaitTimeout):
            budget.acquire("tests", 18, 18)
        assert turnstiles == [False, True, False] and len(held) == 6
        assert "the place of alpha ALPHA-0012 is kept (tokens)" in capsys.readouterr().out
    finally:
        row.remove()
        pool.give(held)
        holder.kill()
        holder.wait()


@pytest.mark.unit
def test_a_pass_waits_for_the_one_that_decides(pool_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pool = workers.Pool(pool_dir, 4)
    monkeypatch.setattr(host, "DECISION_SECONDS", 0.001)
    with host.deciding(pool) as first, host.deciding(pool) as second:
        assert first and not second
        with pytest.raises(workers.WaitTimeout):
            workers.Budget(pool, label="tests", max_wait=0.01).acquire("tests", 1, 1)
    with host.deciding(pool) as third:
        assert third


@pytest.mark.unit
def test_a_quiet_window_cuts_the_request_and_its_floor(tmp_path: Path, pool_dir: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    config = host_setup.quiet_host(tmp_path, monkeypatch, workers=2, pool=8)
    named = {workers.POOL_DIRECTORY: str(pool_dir), workers.MAX_WAIT: "1"}
    until = host.clock_time(host.quiet_until(host.settings(named, config).quiet, time.time()))
    for asked, line in ((stages.Workers(8, "default"), f"workers: 2 of 8 (default 8; quiet window to {until})"),
                        (stages.Workers(6, "flag"), f"workers: 2 of 8 (flag 6; quiet window to {until})"),
                        (stages.Workers(12, "flag"), f"workers: 2 of 8 (flag 12; quiet window to {until})"),
                        (stages.Workers(1, "flag"), "workers: 1 of 8 (flag)")):
        budget = stages.open_budget("x", named, config, quiet=True)
        grant = budget.acquire("parallel", asked.count, asked.floor())
        assert asked.granted(grant).line() == line and grant.shared_line("parallel", asked.count) == ""
        budget.release(grant)
    host_setup.quiet_host(tmp_path, monkeypatch, workers=8, pool=8)  # a window that leaves the whole pool cuts nothing
    budget, asked = stages.open_budget("x", named, config, quiet=True), stages.Workers(12, "flag")
    grant = budget.acquire("parallel", asked.count, asked.floor())
    assert asked.granted(grant).line() == "workers: 8 of 8 (flag 12, host pool: 8)"
    budget.release(grant)
    host_setup.quiet_host(tmp_path, monkeypatch, workers=2, pool=8)
    uncut = stages.open_budget("x", named, config)
    grant = uncut.acquire("parallel", 8, 2)
    assert grant.count == 8 and grant.quiet == ""
    uncut.release(grant)


@pytest.mark.unit
def test_a_window_that_opens_during_the_wait_lowers_the_floor(pool_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pool = workers.Pool(pool_dir, 4)
    ends = iter([None, time.time() + 60])
    monkeypatch.setattr(host, "window_workers", lambda windows, now: next(ends) and 1)
    monkeypatch.setattr(host, "quiet_until", lambda windows, now: now + 60)
    monkeypatch.setattr(workers, "POLL_SECONDS", 0.05)
    taken = [index for index in (1, 2) if pool.try_take(index)]
    budget = workers.Budget(pool, label="tests", quiet=(host.Window(0, 1, workers=1),), max_wait=SETTLE)
    grant = budget.acquire("tests", 4, 4)
    assert grant.count == 1 and grant.waited > 0 and grant.quiet
    budget.release(grant)
    pool.give(taken)


@pytest.mark.integration
def test_with_the_pool_turned_off_a_run_is_neither_cut_nor_paused(tmp_path: Path, pool_dir: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    config = host_setup.quiet_host(tmp_path, monkeypatch, pool=0)
    workers.Pool(pool_dir, 4)
    waiter = registered_waiter(pool_dir, host_setup.need(memory=50 * GIB), "memory", "tokens")
    try:
        budget = stages.open_budget("x", {workers.POOL_DIRECTORY: str(pool_dir)}, config, quiet=True)
        assert not budget.active and budget.acquire("tests", 8, 8) == workers.Grant(8)
    finally:
        waiter.remove()


@pytest.mark.unit
def test_low_cuts_a_flag_and_the_gate(tmp_path: Path, pool_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config.toml"
    config.write_text("test_worker_pool = 8\n", encoding="utf-8")
    monkeypatch.setattr(stages, "most_host_workers", lambda: 8)
    named = {workers.POOL_DIRECTORY: str(pool_dir)}
    pacer = pace_setup.following(monkeypatch, pool_dir)
    for quiet in (True, False):  # a test run, and the gate, which no window cuts
        budget, asked = stages.open_budget("x", named, config, quiet=quiet), stages.Workers(6, "flag")
        grant = budget.acquire("parallel", asked.count, asked.floor())
        assert asked.granted(grant).line() == "workers: 3 of 8 (flag 6; pace low)"
        pacer.pace = pace.Pace(pace.FULL)
        assert grant.count == 3  # a grant is never changed later
        budget.release(grant)
        later = budget.acquire("parallel", asked.count, asked.floor())
        assert later.count == 6
        budget.release(later)
        pacer.pace = pace.Pace(pace.LOW)
    # of a window and the pace the smaller number counts
    now = host.settings({}, host_setup.quiet_host(tmp_path, monkeypatch, workers=2, pool=8)).quiet
    for windows, cause in ((now, "quiet window to "), ((replace(now[0], workers=5),), "pace low")):
        count, floor, said = workers.Budget(workers.Pool(pool_dir, 8), label="x", quiet=windows)._cut(8, 8)
        assert count == floor == min(windows[0].workers, 3) and said.startswith(cause)


@pytest.mark.unit
def test_waits_keep_the_wall_clock_at_low(pool_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pacer = pace_setup.following(monkeypatch, pool_dir)
    pacer.add(7)
    monkeypatch.setattr(pacer, "clock", lambda: pytest.fail("a wait was timed by the paced clock"))
    monkeypatch.setattr(workers, "POLL_SECONDS", 0.05)
    pool = workers.Pool(pool_dir, 1)
    assert pool.try_take(1)
    with pytest.raises(workers.WaitTimeout):
        workers.Budget(pool, label="tests", max_wait=0.3).acquire("tests", 1, 1)
    pool.give([1])


@pytest.mark.unit
def test_a_window_of_no_workers_waits_off_the_limit(pool_dir: Path, monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    """Ten minutes in a window that starts no test run, then one of two workers: the limit is a second."""
    noon, passed, free = time.mktime((2030, 5, 1, 12, 0, 0, 0, 0, -1)), [0.0], []
    pool = workers.Pool(pool_dir, 4)

    def sleep(seconds: float) -> None:
        passed[0] += seconds
        free.append(pool.free())
        assert pool.try_take(0)
        pool.give([0])
    monkeypatch.setattr(workers, "time", SimpleNamespace(time=lambda: noon + passed[0], monotonic=lambda: passed[0],
                                                         sleep=sleep))
    quiet = (host.Window(11 * 60, 12 * 60 + 10, workers=0), host.Window(12 * 60 + 10, 13 * 60, workers=2))
    gate = workers.Budget(pool, label="pre-push gate", max_wait=1)
    gate.release(gate.acquire("parallel", 4, 4))
    assert free == []
    grant = workers.Budget(pool, label="tests", max_wait=1, quiet=quiet).acquire("tests", 4, 4)
    assert (grant.count, grant.waited) == (2, 0.0) and grant.quiet == "quiet window to 13:00"
    assert 600 <= passed[0] < 600 + 2 * workers.POLL_SECONDS and set(free) == {4}
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("WAIT ")]
    assert set(lines) == {"WAIT host workers: tests waits for the quiet window to end at 12:10; no test run starts in it"}


@pytest.mark.unit
def test_a_window_of_no_workers_that_opens_during_a_wait_frees_the_turnstile_and_the_limit(
        pool_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run waits a minute for tokens, then ten in the window, then one more pass: the limit is two minutes."""
    noon, passed, turnstile = time.mktime((2030, 5, 1, 12, 0, 0, 0, 0, -1)), [0.0], {"before": [], "inside": []}
    holder = workers.Pool(pool_dir, 4)
    assert all(holder.try_take(index) for index in range(1, 5))

    def sleep(seconds: float) -> None:
        if passed[0] >= 660:
            holder.give([1, 2, 3, 4])
        else:
            free = holder.try_take(0)
            if free:
                holder.give([0])
            turnstile["before" if passed[0] < 60 else "inside"].append(free)
        passed[0] += seconds
    monkeypatch.setattr(workers, "time", SimpleNamespace(time=lambda: noon + passed[0], monotonic=lambda: passed[0],
                                                         sleep=sleep))
    budget = workers.Budget(workers.Pool(pool_dir, 4), label="tests", max_wait=120,
                            quiet=(host.Window(12 * 60 + 1, 12 * 60 + 11, workers=0),))
    grant = budget.acquire("tests", 4, 4)
    assert grant.count == 4 and 60 <= grant.waited < 120 and passed[0] > 660
    assert set(turnstile["before"]) == {False} and set(turnstile["inside"]) == {True}
