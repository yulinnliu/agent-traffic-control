"""docs/TESTKIT.md § Pre-push gate."""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

import git_history
import host_setup
from atc_testkit import elapsed, evidence, gate, inputs, pace, selection, stages, workers
from atc_testkit.git import SelectionError
from atc_testkit.project import Project, StaticCheck

ZERO = "0" * 40
ARGV = ["python", "scripts/integration_verify.py"]


def git(root: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=root, env=env,
                          capture_output=True, text=True, check=True).stdout.strip()


def select(paths: Sequence[str], _deltas) -> selection.Selection:
    chosen = selection.Selection(("tests", "more"))
    for path in paths:
        if path == "broken.py":
            raise ValueError("selection broke")
        if path.endswith(".py"):
            chosen.add(path, {"tests"}, "python")
        else:
            chosen.add(path, (), "not a test input")
    return chosen


class Recorder:
    def __init__(self, **codes: int):
        self.codes, self.calls = codes, []

    def __call__(self, command, *, cwd, env, log, private=False):
        self.calls.append((list(command), Path(log).name, env, private))
        for name, code in self.codes.items():
            if name in " ".join(map(str, command)) or name == Path(log).stem:
                return code
        return 0

    @property
    def logs(self) -> list[str]:
        return [call[1] for call in self.calls]


@pytest.fixture()
def repo(tmp_path: Path, atc_tmp: Path, monkeypatch: pytest.MonkeyPatch,
         tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path / "repo"
    git_history.copied(tmp_path_factory, "gate-repo", root, built_repo)
    # a pool of its own: the stage-time records of another test's run of an identical commit stay out of this one's
    monkeypatch.setenv(workers.POOL_DIRECTORY, str(tmp_path / "pool"))
    return root


def built_repo(root: Path) -> None:
    git(root, "init", "-q", "-b", "main")
    (root / "base.md").write_text("x\n", encoding="utf-8")
    (root / ".gitignore").write_text(".tmp/\n", encoding="utf-8")
    (root / "scripts").mkdir()
    (root / "scripts/integration-verify.json").write_text(json.dumps(ARGV), encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "base")


def commit(root: Path, name: str) -> str:
    (root / name).write_text("y\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", name)
    return git(root, "rev-parse", "HEAD")


def project(root: Path, **options) -> Project:
    return Project(root=root, argv_file=root / "scripts/integration-verify.json", select=select,
                   missing_remote=options.pop("missing_remote", "full"), runner=("runner",), **options)


def push_line(root: Path, base: str, sha: str) -> str:
    return f"refs/heads/topic {sha} refs/heads/topic {base}\n"


def test_paths_prints_the_selection_and_runs_nothing(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    recorder = Recorder()
    assert gate.main(project(repo), ["--paths", "a.py"], run=recorder) == 0
    assert "targeted: tests" in capsys.readouterr().out and recorder.calls == []


def test_a_mode_is_required(repo: Path) -> None:
    with pytest.raises(SystemExit):
        gate.main(project(repo), [])


def test_a_selection_failure_aborts_the_push_with_exit_two(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert gate.main(project(repo), ["--paths", "broken.py"]) == 2
    assert "test selection failed" in capsys.readouterr().err


def test_a_push_of_another_commit_than_the_checkout_is_refused(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    git(repo, "checkout", "-q", base)
    recorder = Recorder()
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], recorder) == 2
    assert "check out the commit being pushed" in capsys.readouterr().err and recorder.calls == []


def test_a_dirty_checkout_is_refused(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    (repo / "a.py").write_text("changed\n", encoding="utf-8")
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], Recorder()) == 2


def test_no_test_input_runs_nothing(repo: Path, capsys: pytest.CaptureFixture[str], atc_tmp: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.md")
    recorder = Recorder()
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], recorder) == 0
    assert recorder.calls == [] and "skip: no test inputs" in capsys.readouterr().out


def stale_logs(repo: Path) -> tuple[Path, Path]:
    logs = repo / ".tmp"
    logs.mkdir(exist_ok=True)
    (logs / "other.txt").write_text("kept", encoding="utf-8")
    (logs / "prepush-serial.log").write_text("an earlier run", encoding="utf-8")
    return logs / "prepush-serial.log", logs / "other.txt"


@pytest.fixture()
def linked_logs(repo: Path, tmp_path: Path):
    """``.tmp`` as a link to a directory that holds a log of another owner."""
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "prepush-serial.log").write_text("not this checkout's", encoding="utf-8")
    link = repo / ".tmp"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)
    yield target
    os.rmdir(link) if os.name == "nt" else link.unlink()


@pytest.mark.parametrize("name", ["a.py", "a.md"])
def test_a_linked_log_directory_stops_the_run_and_stays_untouched(repo: Path, linked_logs: Path, name: str,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, name)
    recorder = Recorder()
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], recorder) == 9
    assert capsys.readouterr().err.splitlines()[0].startswith("LOG_DIRECTORY_UNSUITABLE ")
    assert recorder.calls == [] and [path.name for path in linked_logs.iterdir()] == ["prepush-serial.log"]
    assert (linked_logs / "prepush-serial.log").read_text(encoding="utf-8") == "not this checkout's"


def test_a_file_as_the_log_directory_stops_the_run(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / ".tmp").write_text("x", encoding="utf-8")
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], Recorder()) == 9
    assert capsys.readouterr().err.startswith("LOG_DIRECTORY_UNSUITABLE ")


def test_printing_a_selection_never_reads_the_log_directory(repo: Path, linked_logs: Path) -> None:
    assert gate.main(project(repo), ["--paths", "a.py"]) == 0


def test_a_run_clears_the_logs_of_the_earlier_run(repo: Path) -> None:
    stale, other = stale_logs(repo)
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], Recorder(**{"prepush-parallel": 1})) == 1
    assert not stale.exists() and other.read_text(encoding="utf-8") == "kept"


def test_a_run_with_nothing_to_run_clears_them_too(repo: Path) -> None:
    stale, _other = stale_logs(repo)
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.md")
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], Recorder()) == 0
    assert not stale.exists()


def test_printing_a_selection_keeps_them(repo: Path) -> None:
    stale, _other = stale_logs(repo)
    assert gate.main(project(repo), ["--paths", "a.py"]) == 0
    assert stale.exists()


def test_a_log_that_cannot_go_is_named(repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    stale, _other = stale_logs(repo)

    def locked(_path):
        raise PermissionError("in use")
    monkeypatch.setattr(Path, "unlink", locked)
    gate._clear_logs(repo / ".tmp")
    assert str(stale) in capsys.readouterr().err


def test_no_test_input_leaves_the_root_unread(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.md")
    monkeypatch.setenv("ATC_TMP", "relative")
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], Recorder()) == 0


def test_stages_run_when_no_record_covers_the_push(repo: Path, capsys: pytest.CaptureFixture[str], atc_tmp: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    recorder = Recorder()
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], recorder) == 0
    assert "pre-push: tests RUN (evidence: NO_RECORD)" in capsys.readouterr().out
    assert recorder.logs == ["prepush-parallel.log", "prepush-serial.log", "prepush-interactive.log"]
    assert [call[3] for call in recorder.calls] == [True, True, False]
    assert recorder.calls[0][0][0] == "runner" and recorder.calls[0][0][-1] == "tests"
    assert [path for path in (atc_tmp / "systmp").iterdir()] == [], "the passing run's working directory is removed"


@pytest.mark.integration
def test_the_worker_flag_sets_the_parallel_stage(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    recorder = Recorder()
    assert gate.main(project(repo), ["--run", "--workers", "3"], [push_line(repo, base, sha)], recorder) == 0
    command = recorder.calls[0][0]
    assert command[command.index("-n") + 1] == "3" and re.search(r"workers: 3( of \d+)? \(flag\)",
                                                                              capsys.readouterr().out)


@pytest.mark.integration
@pytest.mark.parametrize(("value", "accepted"), [("4", True), ("8", True), ("9", False)])
def test_the_worker_flag_goes_to_eight_on_a_two_cpu_host(repo: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str], value: str,
                                                         accepted: bool) -> None:
    """On CI, outside the host pool, a flag runs whole; locally the pool caps it (test_testkit_workers)."""
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    monkeypatch.setenv("CI", "1")
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    recorder = Recorder()
    arguments = ["--run", "--workers", value]
    if accepted:
        assert gate.main(project(repo), arguments, [push_line(repo, base, sha)], recorder) == 0
        assert f"workers: {value} (flag)" in capsys.readouterr().out
    else:
        with pytest.raises(SystemExit) as stopped:
            gate.main(project(repo), arguments, [])
        assert stopped.value.code == 2 and "takes an integer from 1 to 8," in capsys.readouterr().err


@pytest.mark.integration
@pytest.mark.parametrize("value", ["0", "100000", "9" * 5000, "\u0661\u0666"])
def test_a_bad_worker_flag_is_a_usage_error(repo: Path, value: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        gate.main(project(repo), ["--run", "--workers", value], [])
    assert stopped.value.code == 2


@pytest.mark.integration
def test_a_bad_host_file_stops_the_run_before_any_check(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    host = tmp_path / "config.toml"
    host.write_text("test_workers = 0\n", encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: host)
    monkeypatch.delenv("CI", raising=False)
    base = git(repo, "rev-parse", "HEAD")
    recorder = Recorder()
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, commit(repo, "a.py"))], recorder) == 9
    assert capsys.readouterr().err.startswith("ATC_CONFIG_INVALID ") and recorder.calls == []


def test_each_stage_environment_is_isolated(repo: Path, atc_tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HAMI_X", "1")
    monkeypatch.setenv("BINANCE_API_KEY", "1")
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    recorder = Recorder()
    assert gate.main(project(repo, data_roots=("QUANT_DATA_ROOT",), ignore=("tests/x.py",)), ["--run"],
                     [push_line(repo, base, sha)], recorder) == 0
    env = recorder.calls[0][2]
    assert "HAMI_X" not in env and "BINANCE_API_KEY" not in env and "HAMI_X" not in os.environ
    assert Path(env["TEMP"]).parent == atc_tmp / "systmp" and env["ATC_TMP"] == str(atc_tmp)
    assert Path(env["HOME"]).is_relative_to(env["TEMP"])
    assert env["QUANT_DATA_ROOT"] != recorder.calls[1][2]["QUANT_DATA_ROOT"]
    command = recorder.calls[0][0]
    assert "--ignore=tests/x.py" in command
    assert Path(command[command.index("--basetemp") + 1]).is_relative_to(env["TEMP"])


def test_a_failing_stage_keeps_its_exit_code_names_the_log_and_keeps_the_directory(
        repo: Path, capsys: pytest.CaptureFixture[str], atc_tmp: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    code = gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], Recorder(**{"prepush-serial": 3}))
    err = capsys.readouterr().err
    assert code == 3 and "TESTS_FAILED in the serial stage" in err and "prepush-serial.log" in err
    assert "working directory kept" in err and list((atc_tmp / "systmp").iterdir())


def test_a_push_that_collects_no_test_is_refused(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    code = gate.main(project(repo), ["--run"], [push_line(repo, base, sha)],
                     Recorder(**{"prepush-parallel": 5, "prepush-serial": 5, "prepush-interactive": 5}))
    assert code == 5 and "NO_TESTS_COLLECTED" in capsys.readouterr().err


def test_static_checks_follow_their_path_condition_and_a_failure_stops_the_push(
        repo: Path, capsys: pytest.CaptureFixture[str], atc_tmp: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    checks = (StaticCheck("doc", "DOC_FAILED", ("doc-tool",), applies=lambda paths: any(p.endswith(".md") for p in paths)),
              StaticCheck("lint", "LINT_FAILED", ("lint-tool",)))
    recorder = Recorder(**{"lint-tool": 4})
    code = gate.main(project(repo, checks=checks), ["--run"], [push_line(repo, base, sha)], recorder)
    assert code == 4 and recorder.logs == ["prepush-lint.log"]
    assert "LINT_FAILED" in capsys.readouterr().err


def test_static_checks_run_on_an_unknown_range(repo: Path) -> None:
    check = StaticCheck("doc", "DOC_FAILED", ("doc-tool",), applies=lambda paths: paths is None)
    recorder = Recorder()
    unknown = f"refs/heads/topic {git(repo, 'rev-parse', 'HEAD')} refs/heads/topic {'a' * 40}\n"
    assert gate.main(project(repo, checks=(check,)), ["--run"], [unknown], recorder) == 0
    assert recorder.logs[0] == "prepush-doc.log" and "prepush-parallel.log" in recorder.logs


def write_record(repo: Path, commit_sha: str, stages_list, *, selector=None, selected=(), expected_main=None) -> None:
    """The record of a verifier that ran ``selected`` (``()`` the full suite, ``None`` no tests) on ``commit_sha``."""
    ran = inputs.summary(inputs.entries(inputs.git_reader(repo), commit_sha), [], commit_sha)
    report = evidence.build_report(repo, None if selected is None else list(selected), stages_list, inputs=ran)
    if selector:
        report["selector"] = selector
    record = {"schema": evidence.RECORD_SCHEMA, "candidate_sha": commit_sha, "tree": git(repo, "rev-parse", commit_sha + "^{tree}"),
              "clean": True, "verify_argv": ARGV, "verified_at": "t", "platform": evidence.platform_record(), "report": report}
    if expected_main:
        record["expected_main"] = expected_main
    place = repo / ".git/atc/verification-evidence"
    place.mkdir(parents=True, exist_ok=True)
    (place / f"{commit_sha}.json").write_text(json.dumps(record), encoding="utf-8")


def test_a_record_that_covers_the_push_reuses_it(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    chosen = project(repo)
    write_record(repo, sha, chosen.stage_list())
    recorder = Recorder()
    assert gate.main(chosen, ["--run"], [push_line(repo, base, sha)], recorder) == 0
    assert "tests REUSED" in capsys.readouterr().out and recorder.calls == []


@pytest.mark.integration
def test_integrations_chained_from_the_remote_tip_cover_the_push_together(
        repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    first = commit(repo, "a.py")
    second = commit(repo, "b.md")
    chosen = project(repo)
    write_record(repo, first, chosen.stage_list(), selected=["tests"], expected_main=base)
    write_record(repo, second, chosen.stage_list(), selected=None, expected_main=first)
    recorder = Recorder()
    assert gate.main(chosen, ["--run"], [push_line(repo, base, second)], recorder) == 0
    assert f"chain of 2 integrations from {base})" in capsys.readouterr().out and recorder.calls == []


@pytest.mark.integration
@pytest.mark.parametrize("chain", [True, False], ids=["chain", "single"])
def test_ranges_that_cannot_be_read_give_no_base_and_the_push_still_decides(
        repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, chain: bool) -> None:
    base = git(repo, "rev-parse", "HEAD")
    first = commit(repo, "a.py")
    second = commit(repo, "b.md")
    chosen = project(repo)
    write_record(repo, first, chosen.stage_list(), selected=["tests"], expected_main=base)
    write_record(repo, second, chosen.stage_list(), selected=None if chain else (), expected_main=first)

    def unreadable(*_args, **_kwargs):
        raise SelectionError("ranges unreadable")
    monkeypatch.setattr(gate, "push_ranges", unreadable)
    recorder = Recorder()
    assert gate.main(chosen, ["--run"], [push_line(repo, base, second)], recorder) == 0
    out = capsys.readouterr().out
    if chain:
        assert "pre-push: tests RUN (evidence: SELECTION_NOT_COVERED)" in out and len(recorder.calls) == 3
    else:
        assert "tests REUSED" in out and "chain of" not in out and recorder.calls == []


@pytest.mark.integration
def test_a_chain_that_starts_off_the_remote_tip_covers_nothing(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    first = commit(repo, "a.py")
    second = commit(repo, "c.py")
    chosen = project(repo)
    write_record(repo, first, chosen.stage_list(), selected=["tests"], expected_main=ZERO)
    write_record(repo, second, chosen.stage_list(), selected=None, expected_main=first)
    recorder = Recorder()
    assert gate.main(chosen, ["--run"], [push_line(repo, base, second)], recorder) == 0
    assert "pre-push: tests RUN (evidence: SELECTION_NOT_COVERED)" in capsys.readouterr().out
    assert len(recorder.calls) == 3


@pytest.mark.parametrize("change", ["selector", "version", "stages"])
def test_a_record_of_another_selector_or_stage_list_covers_nothing(repo: Path, capsys: pytest.CaptureFixture[str], change: str) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    chosen = project(repo)
    selector = {"selector": {"name": "hami-testkit", "version": evidence.__version__},
                "version": {"name": evidence.SELECTOR_NAME, "version": "0.0.0"}, "stages": None}[change]
    stage_list = chosen.stage_list()[:2] if change == "stages" else chosen.stage_list()
    write_record(repo, sha, stage_list, selector=selector)
    recorder = Recorder()
    assert gate.main(chosen, ["--run"], [push_line(repo, base, sha)], recorder) == 0
    out = capsys.readouterr().out
    assert "tests RUN" in out and ("STAGES_MISMATCH" if change == "stages" else "SELECTOR_MISMATCH") in out
    assert len(recorder.calls) == 3


def test_an_unsuitable_root_stops_before_anything_runs(repo: Path, capsys: pytest.CaptureFixture[str],
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    monkeypatch.setenv("ATC_TMP", "relative")
    recorder = Recorder()
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], recorder) == 9
    assert "ATC_TMP_UNSUITABLE" in capsys.readouterr().err and recorder.calls == []


def test_pushed_commits_are_unique_and_skip_deletions() -> None:
    assert gate.pushed_commits([f"a {'1' * 40} b {ZERO}", f"a {'1' * 40} b {ZERO}", f"a {ZERO} b {'2' * 40}", ""]) == ["1" * 40]


def publish(root: Path, sha: str) -> None:
    git(root, "update-ref", "refs/remotes/origin/main", sha)


@pytest.mark.integration
def test_a_tag_on_a_published_commit_needs_no_checkout_and_runs_nothing(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    released = commit(repo, "a.py")
    publish(repo, released)
    git(repo, "tag", "-a", "-m", "release", "v1", released)
    commit(repo, "b.py")
    (repo / "b.py").write_text("dirty\n", encoding="utf-8")
    recorder = Recorder()
    line = f"refs/tags/v1 {git(repo, 'rev-parse', 'v1')} refs/tags/v1 {ZERO}\n"
    assert gate.main(project(repo), ["--run"], [line], recorder) == 0
    assert "refs/tags/v1 skipped" in capsys.readouterr().out and recorder.calls == []


@pytest.mark.integration
def test_a_tag_on_an_unpublished_commit_keeps_the_checkout_rule(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    publish(repo, base)
    sha = commit(repo, "a.py")
    git(repo, "tag", "v1", sha)
    git(repo, "checkout", "-q", base)
    recorder = Recorder()
    assert gate.main(project(repo), ["--run"], [f"refs/tags/v1 {sha} refs/tags/v1 {ZERO}\n"], recorder) == 2
    assert "check out the commit being pushed" in capsys.readouterr().err and recorder.calls == []


@pytest.mark.integration
def test_a_published_tag_beside_a_branch_leaves_the_branch_rule(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    publish(repo, base)
    git(repo, "tag", "v1", base)
    sha = commit(repo, "a.py")
    git(repo, "checkout", "-q", base)
    lines = [f"refs/tags/v1 {base} refs/tags/v1 {ZERO}\n", push_line(repo, base, sha)]
    assert gate.main(project(repo), ["--run"], lines, Recorder()) == 2
    assert "check out the commit being pushed" in capsys.readouterr().err


@pytest.mark.integration
def test_a_branch_push_to_a_published_commit_keeps_the_checkout_rule(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    publish(repo, sha)
    git(repo, "checkout", "-q", base)
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, sha)], Recorder()) == 2


def gate_records(sha: str) -> list[dict]:
    """The stage-time records of the gate's run of ``sha`` (docs/TESTKIT.md § Stage times)."""
    return [r for r in elapsed.records(stages.pool_directory(os.environ)) if r["sha"] == sha
            and r["command"] == gate.CLOCK_COMMAND]


@pytest.mark.integration
def test_the_gate_records_its_checks_and_each_stage_with_the_task_atc_push_names(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(elapsed.TASK_VARIABLE, "ATC-0001,ATC-0002")
    monkeypatch.setenv(elapsed.PROJECT_VARIABLE, "demo")
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    checks = (StaticCheck("lint", "LINT_FAILED", ("lint-tool",)),)
    assert gate.main(project(repo, checks=checks), ["--run"], [push_line(repo, base, sha)], Recorder()) == 0
    added = gate_records(sha)
    assert [(r["task"], r["stage"], r["result"]) for r in added] == [
        ("ATC-0001,ATC-0002", "checks", "PASS"), ("ATC-0001,ATC-0002", "parallel", "PASS"),
        ("ATC-0001,ATC-0002", "serial", "PASS"), ("ATC-0001,ATC-0002", "interactive", "PASS")]
    assert {(r["project"], r["selection"], r["selection_reason"]) for r in added} == {
        ("demo", elapsed.RELATED, "1 changed paths")}


@pytest.mark.integration
def test_a_failing_check_is_recorded_and_runs_no_stage(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    checks = (StaticCheck("lint", "LINT_FAILED", ("lint-tool",)), StaticCheck("doc", "DOC_FAILED", ("doc-tool",)))
    assert gate.main(project(repo, checks=checks), ["--run"], [push_line(repo, base, sha)],
                     Recorder(**{"lint-tool": 4})) == 4
    assert [(r["stage"], r["result"]) for r in gate_records(sha)] == [("checks", "FAIL")]


@pytest.mark.integration
def test_a_failing_lint_check_names_its_hooks(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")

    class Linted(Recorder):
        def __call__(self, command, *, cwd, env, log, private=False):
            Path(log).parent.mkdir(parents=True, exist_ok=True)
            Path(log).write_text("no tabs....Passed\nno FORBIDDEN word....Failed\n- hook id: forbidden\n\nbad.txt:1:x\n",
                                 encoding="utf-8")
            return super().__call__(command, cwd=cwd, env=env, log=log, private=private)
    checks = (StaticCheck("lint", "LINT_FAILED", ("lint-tool",)),)
    assert gate.main(project(repo, checks=checks), ["--run"], [push_line(repo, base, sha)],
                     Linted(**{"lint-tool": 1})) == 1
    err = capsys.readouterr().err
    assert "FAILED no FORBIDDEN word (forbidden)\n  bad.txt:1:x\n" in err and "Passed" not in err


@pytest.mark.integration
def test_a_push_its_evidence_covers_is_recorded_as_reused(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    chosen = project(repo)
    write_record(repo, sha, chosen.stage_list())
    assert gate.main(chosen, ["--run"], [push_line(repo, base, sha)], Recorder()) == 0
    assert [(r["stage"], r["result"], r["seconds"]) for r in gate_records(sha)] == [("reused", "REUSED", 0.0)]


@pytest.mark.integration
def test_a_quiet_window_does_not_cut_the_gate(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    host_setup.quiet_host(tmp_path, monkeypatch)
    monkeypatch.delenv("CI", raising=False)
    base = git(repo, "rev-parse", "HEAD")
    sha = commit(repo, "a.py")
    assert gate.main(project(repo), ["--run", "--workers", "3"], [push_line(repo, base, sha)], Recorder()) == 0
    out = capsys.readouterr().out
    assert "workers: 3 of 4 (flag" in out and "quiet window" not in out


@pytest.mark.integration
def test_a_bad_host_file_gives_no_pacer_and_no_refusal(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    host_file = tmp_path / "config.toml"
    host_file.write_text("host_quiet = 3\n", encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: host_file)
    monkeypatch.delenv("CI", raising=False)
    base = git(repo, "rev-parse", "HEAD")
    assert gate.main(project(repo), ["--run"], [push_line(repo, base, commit(repo, "a.py"))], Recorder()) == 0
    said = [line for line in capsys.readouterr().err.splitlines() if line.startswith("WARNING ")]
    assert len(said) == 1 and said[0].startswith("WARNING host settings not used, this run does not give way: ")


@pytest.mark.integration
@pytest.mark.parametrize("bad", [True, False], ids=["a bad host file", "low"])
def test_a_mode_that_runs_nothing_has_no_pacer(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                               capsys: pytest.CaptureFixture[str], bad: bool) -> None:
    host_file = tmp_path / "config.toml"
    host_file.write_text("host_quiet = 3\n" if bad else f'host_quiet = ["{host_setup.window_now()}"]\n', encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: host_file)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(pace, "Pacer", lambda *_args, **_options: pytest.fail("a pacer was made"))
    assert gate.main(project(repo), ["--paths", "a.py"], run=Recorder()) == 0
    captured = capsys.readouterr()
    assert captured.out == "pre-push selection: targeted: tests\n  a.py: python\n" and captured.err == ""
