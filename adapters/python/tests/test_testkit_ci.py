"""docs/TESTKIT.md § CI runner and the CI invocations of § Stages."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from atc_testkit import ci, python_toolchain, stages, stall
import host_setup

CONFTEST = 'pytest_plugins = ("atc_testkit.plugin",)\n'
# A worker counted at 1 MiB: only a host with about 1 GiB free or less cuts the workers of a runner a test starts.
PYPROJECT = ('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n[tool.atc-testkit]\nci_init = "setup_hook:prepare"\n'
             'worker_memory_mib = 1\n')
SETUP = 'def prepare():\n    print("PROJECT_INIT", flush=True)\n'
FAILING = """import pytest

@pytest.mark.unit
def test_fails():
    try:
        raise KeyError("root cause")
    except KeyError as error:
        raise ValueError("outer") from error
"""
PASSING = "import pytest\n\n@pytest.mark.unit\ndef test_ok():\n    pass\n"
SLOW = "import pytest\n\n@pytest.mark.unit\n@pytest.mark.slow\ndef test_slow():\n    print('SLOW_RAN')\n"
PROJECT_RUNNER = """import sys
from atc_testkit import ci

def context(item, call):
    return {"field": item.name}

def hints(reporter):
    return ["CI_HINT project hint"]

raise SystemExit(ci.main(context=context, hints=hints, init=lambda: print("OWN_INIT", flush=True)))
"""


@pytest.fixture(autouse=True)
def _restore_thread_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ci.main`` sets the BLAS default in ``os.environ``; each in-process call's value is removed after the test."""
    for name in ("OPENBLAS_NUM_THREADS", "GOTO_NUM_THREADS", "OMP_NUM_THREADS"):
        monkeypatch.setenv(name, "1")
        monkeypatch.delenv(name)


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "tests").mkdir(parents=True)
    (root / "conftest.py").write_text(CONFTEST, encoding="utf-8")
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (root / "setup_hook.py").write_text(SETUP, encoding="utf-8")
    return root


def runner(root: Path, *args: str, module: str = "atc_testkit.ci") -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    env.update(CI="1", PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-m", "atc_testkit.ci", "-p", "no:cacheprovider", *args] if not args or not args[0].startswith("--s")
                          else [sys.executable, "-m", module, *args],
                          cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)


def test_a_failing_test_prints_context_causes_and_the_report(project: Path) -> None:
    (project / "tests/test_a.py").write_text(FAILING, encoding="utf-8")
    run = runner(project, "-n", "0")
    assert run.returncode == 1
    assert 'CI_FAILURE_CONTEXT {"context": {}, "phase": "call", "test": "tests/test_a.py::test_fails"}' in run.stderr
    causes = [line for line in run.stderr.splitlines() if line.startswith("CI_FAILURE_CAUSE")]
    assert "root cause" in causes[0] and "outer" in causes[1]
    assert "CI_FAILURE_REPORT tests/test_a.py::test_fails call" in run.stderr
    assert 'CI_PENDING_THREADS []' in run.stderr


def test_a_report_a_worker_sent_gets_the_same_lines(project: Path) -> None:
    (project / "tests/test_a.py").write_text(FAILING, encoding="utf-8")
    run = runner(project, "-n", "1")
    assert run.returncode == 1 and "CI_FAILURE_CONTEXT" in run.stderr and "CI_FAILURE_CAUSE" in run.stderr


def test_only_the_last_characters_of_a_report_are_kept(capsys: pytest.CaptureFixture[str]) -> None:
    class Report:
        when = "call"
        longrepr = "plain"
        longreprtext = "a" * 5000 + "END"
    ci.print_failure("t", Report, {})
    assert capsys.readouterr().err.count("a") < ci.REPORT_LIMIT + 10


def test_non_daemon_threads_are_listed_at_shutdown() -> None:
    import threading
    release = threading.Event()
    thread = threading.Thread(target=release.wait, name="left-running")
    thread.start()
    try:
        assert any(entry["name"] == "left-running" for entry in ci.pending_threads())
    finally:
        release.set()
        thread.join()


def test_the_named_initialization_runs_before_pytest(project: Path) -> None:
    (project / "tests/test_a.py").write_text(PASSING, encoding="utf-8")
    run = runner(project, "-n", "0")
    assert run.returncode == 0 and "PROJECT_INIT" in run.stdout
    assert run.stdout.index("PROJECT_INIT") < run.stdout.index("passed")


def test_a_project_adds_context_hints_and_its_own_initialization(project: Path) -> None:
    (project / "tests/test_a.py").write_text(FAILING, encoding="utf-8")
    (project / "own_runner.py").write_text(PROJECT_RUNNER, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    run = subprocess.run([sys.executable, "own_runner.py", "-n", "0"], cwd=project, env={**env, "CI": "1", "PYTHONIOENCODING": "utf-8"},
                         capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    assert run.returncode == 1 and '"field": "test_fails"' in run.stderr
    assert "CI_HINT project hint" in run.stdout and "OWN_INIT" in run.stdout and "PROJECT_INIT" not in run.stdout


def test_a_failing_context_function_keeps_the_result(project: Path) -> None:
    (project / "tests/test_a.py").write_text(FAILING, encoding="utf-8")
    text = PROJECT_RUNNER.replace('return {"field": item.name}', 'raise RuntimeError("x")')
    (project / "own_runner.py").write_text(text, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    run = subprocess.run([sys.executable, "own_runner.py", "-n", "0"], cwd=project, env={**env, "CI": "1", "PYTHONIOENCODING": "utf-8"},
                         capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    assert run.returncode == 1 and '"diagnostic_error": "RuntimeError"' in run.stderr


def test_the_stages_run_through_the_runner_with_its_worker_count(project: Path) -> None:
    (project / "tests/test_a.py").write_text(PASSING, encoding="utf-8")
    # the runner under another name, without the host's free memory, which cuts a flag too
    (project / "sized.py").write_text("from atc_testkit import ci, workers\nworkers.available_memory = lambda: None\n"
                                      "raise SystemExit(ci.main())\n", encoding="utf-8")
    run = runner(project, "--stages", "--workers", "2", module="sized")
    assert run.returncode == 0, run.stdout + run.stderr
    text = (project / ".tmp/ci-parallel.log").read_text(encoding="utf-8")
    assert "-n 2 --dist loadgroup" in text and "workers: 2 (flag)" in run.stdout
    assert (project / ".tmp/ci-serial.log").is_file() and (project / ".tmp/ci-interactive.log").is_file()


@pytest.mark.unit
@pytest.mark.parametrize("workers", [["--workers", "0"], ["--workers", "two"], ["--workers"],
                                     ["--workers", "100000"], ["--workers", "9" * 5000],
                                     ["--workers", "\u0661\u0666"]])
def test_a_bad_worker_flag_stops_before_any_stage(project: Path, monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str], workers: list[str]) -> None:
    monkeypatch.chdir(project)
    started = []
    monkeypatch.setattr(stages, "run_stages", lambda *args, **options: started.append(args))
    assert ci.main(["--stages", *workers]) == 2
    assert capsys.readouterr().err.startswith("USAGE --workers") and started == []


@pytest.mark.unit
@pytest.mark.parametrize(("flag", "code"), [("4", 0), ("8", 0), ("9", 2)])
def test_the_worker_flag_goes_to_eight_on_a_two_cpu_host(project: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str], flag: str,
                                                         code: int) -> None:
    monkeypatch.chdir(project)
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    started = []
    monkeypatch.setattr(stages, "run_stages", lambda *args, **options: started.append(options) or SimpleNamespace(token=None, code=0))
    assert ci.main(["--stages", "--workers", flag]) == code
    if code:
        error = capsys.readouterr().err
        assert error.startswith("USAGE --workers takes an integer from 1 to 8,") and started == []
    else:
        assert started[0]["workers"] == stages.Workers(int(flag), "flag")


@pytest.mark.unit
def test_a_bad_host_file_stops_the_stages_before_any_stage(project: Path, tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(project)
    monkeypatch.delenv("CI", raising=False)
    host = tmp_path / "config.toml"
    host.write_text("test_workers = 'many'\n", encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: host)
    started = []
    monkeypatch.setattr(stages, "run_stages", lambda *args, **options: started.append(args))
    assert ci.main(["--stages"]) == 9
    assert capsys.readouterr().err.startswith("ATC_CONFIG_INVALID ") and started == []


@pytest.mark.integration
def test_a_file_as_the_log_directory_stops_the_stages(project: Path) -> None:
    (project / "tests/test_a.py").write_text(PASSING, encoding="utf-8")
    (project / ".tmp").write_text("x", encoding="utf-8")
    run = runner(project, "--stages")
    assert run.returncode == 9 and run.stderr.startswith("LOG_DIRECTORY_UNSUITABLE ")
    assert (project / ".tmp").read_text(encoding="utf-8") == "x"


@pytest.mark.integration
def test_a_linked_log_directory_stops_the_stages_and_its_target_keeps_its_files(project: Path, tmp_path: Path) -> None:
    (project / "tests/test_a.py").write_text(PASSING, encoding="utf-8")
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "ci-parallel.log").write_text("not this checkout's", encoding="utf-8")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(project / ".tmp"), str(target)], check=True, capture_output=True)
    else:
        (project / ".tmp").symlink_to(target, target_is_directory=True)
    run = runner(project, "--stages")
    assert run.returncode == 9 and run.stderr.startswith("LOG_DIRECTORY_UNSUITABLE ")
    assert (target / "ci-parallel.log").read_text(encoding="utf-8") == "not this checkout's"


def test_stages_that_collect_nothing_are_refused(project: Path) -> None:
    (project / "tests/test_a.py").write_text(SLOW, encoding="utf-8")
    run = runner(project, "--stages")
    assert run.returncode == python_toolchain.NO_TESTS_EXIT and "NO_TESTS_COLLECTED" in run.stderr


def test_the_slow_invocation_runs_slow_tests_and_passes_when_it_collects_none(project: Path) -> None:
    (project / "tests/test_a.py").write_text(SLOW, encoding="utf-8")
    assert "SLOW_RAN" in runner(project, "--slow", "-s").stdout
    (project / "tests/test_a.py").write_text(PASSING, encoding="utf-8")
    assert runner(project, "--slow").returncode == 0


def test_the_slow_invocation_starts_no_private_desktop(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(project)
    monkeypatch.setenv("ATC_TEST_STALL_SECONDS", "600")
    expected = ["-q", "-m", "slow", "-n", "0", "-o", "faulthandler_timeout=300"]
    monkeypatch.setattr(ci, "run_pytest", lambda args, **_options: (args, 0)[1] if args == expected else 9)
    assert ci.main(["--slow"]) == 0


@pytest.mark.unit
def test_the_slow_invocation_turns_the_desktop_guard_off_unless_set(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atc_testkit import desktop_guard
    monkeypatch.chdir(project)
    monkeypatch.setenv(stall.VARIABLE, "600")  # the run's export is restored with it
    seen = []
    monkeypatch.setattr(ci, "run_pytest", lambda args, **_options: seen.append(os.environ.get(desktop_guard.GUARD_VARIABLE)) or 0)
    monkeypatch.delenv(desktop_guard.GUARD_VARIABLE, raising=False)
    assert ci.main(["--slow"]) == 0 and desktop_guard.GUARD_VARIABLE not in os.environ
    monkeypatch.setenv(desktop_guard.GUARD_VARIABLE, "1")
    assert ci.main(["--slow"]) == 0 and seen == ["0", "1"]


@pytest.mark.unit
@pytest.mark.parametrize("form", [["--slow"], []])
def test_the_in_process_forms_run_pytest_with_single_thread_openblas(project: Path, monkeypatch: pytest.MonkeyPatch,
                                                                     form: list[str]) -> None:
    monkeypatch.chdir(project)
    monkeypatch.setenv(stall.VARIABLE, "600")
    seen = []
    monkeypatch.setattr(ci, "run_pytest", lambda args, **_options: seen.append(os.environ.get("OPENBLAS_NUM_THREADS")) or 0)
    assert ci.main(form) == 0
    monkeypatch.setenv("OMP_NUM_THREADS", "3")
    monkeypatch.delenv("OPENBLAS_NUM_THREADS")
    assert ci.main(form) == 0 and seen == ["1", None]


@pytest.mark.unit
def test_every_stage_of_the_stages_form_gets_single_thread_openblas(project: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(project)
    monkeypatch.setenv("CI", "1")
    monkeypatch.setenv(stall.VARIABLE, "600")
    seen = []

    def run_stages(*_args, stage_list, env_for, **_options):
        seen.extend(env_for(stage).get("OPENBLAS_NUM_THREADS") for stage in stage_list)
        return stages.Outcome()
    monkeypatch.setattr(stages, "run_stages", run_stages)
    assert ci.main(["--stages"]) == 0
    assert seen == ["1"] * len(stages.STAGE_ORDER)


@pytest.mark.unit
def test_the_slow_invocation_takes_the_host_limit_and_exports_it(project: Path, tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(project)
    config = tmp_path / "config.toml"
    config.write_text("test_stall_seconds = 120\n", encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: config)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv(stall.VARIABLE, "600")
    monkeypatch.delenv(stall.VARIABLE)  # unset for the run, removed again after it
    seen = []
    monkeypatch.setattr(ci, "run_pytest", lambda args, **_options: seen.append(args) or 0)
    assert ci.main(["--slow"]) == 0
    assert "faulthandler_timeout=60" in seen[0] and os.environ[stall.VARIABLE] == "120"


@pytest.mark.unit
def test_the_slow_invocation_refuses_a_bad_limit_before_pytest(project: Path, monkeypatch: pytest.MonkeyPatch,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(project)
    monkeypatch.setenv(stall.VARIABLE, "59")
    seen = []
    monkeypatch.setattr(ci, "run_pytest", lambda args, **_options: seen.append(args) or 0)
    assert ci.main(["--slow"]) == stall.INVALID_EXIT == 9
    assert capsys.readouterr().err.startswith(f"{stall.INVALID} {stall.VARIABLE}='59'") and seen == []


@pytest.mark.unit
def test_a_quiet_window_cuts_the_stages_on_a_host(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(project)
    monkeypatch.delenv("CI", raising=False)
    host_setup.quiet_host(tmp_path, monkeypatch)
    counts = []

    def acquired(*args, workers, budget, **options) -> SimpleNamespace:
        grant = budget.acquire("parallel", workers.count, workers.floor())
        counts.append((grant.count, workers.granted(grant).line()))
        budget.release(grant)
        return SimpleNamespace(token=None, code=0)

    monkeypatch.setattr(stages, "run_stages", acquired)
    assert ci.main(["--stages"]) == ci.main(["--stages", "--workers", "3"]) == 0
    assert [count for count, _ in counts] == [1, 1]
    assert counts[0][1].startswith("workers: 1 of 4 (default 4; quiet window to ")
    assert counts[1][1].startswith("workers: 1 of 4 (flag 3; quiet window to ")
