"""Evidence reuse refuses everything except the verified inputs, environment and selection."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

TESTKIT_SRC = Path(__file__).parents[1] / "atc-testkit/src"
sys.path.insert(0, str(TESTKIT_SRC))

import git_history
import git_integrate as gi
import integration_evidence
import atc_testkit
from atc_testkit import evidence as ev
from atc_testkit.git import SelectionError

ARGV_FILE = "scripts/integration-verify.json"
STAGES = (ev.Stage("parallel", "not slow and not serial"), ev.Stage("serial", "serial and not slow", ("tests/x.py",)))
A, B = "packages/a/tests", "packages/b/tests"


def run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if result.returncode:
        raise SelectionError(result.stderr.strip())
    return result.stdout.strip()


def commit(repo: Path, path: str, content: str) -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    run_git(repo, "add", "--", path)
    run_git(repo, "commit", "-q", "-m", f"edit {path}")
    return run_git(repo, "rev-parse", "HEAD")


def verifier_argv() -> list[str]:
    """A verifier that reports the test directories of the packages its range changed."""
    script = (
        "import os, subprocess, sys; "
        f"sys.path.insert(0, {str(TESTKIT_SRC)!r}); "
        "from pathlib import Path; "
        "from atc_testkit import evidence as ev, inputs; "
        "changed = subprocess.check_output(['git', 'diff', '--name-only', "
        "os.environ['ATC_EXPECTED_MAIN_SHA'] + '..' + os.environ['ATC_INTEGRATION_SHA']], text=True).split(); "
        "paths = sorted({'/'.join(p.split('/')[:2]) + '/tests' for p in changed if p.startswith('packages/')}); "
        "stages = (ev.Stage('parallel', 'not slow and not serial'), "
        "ev.Stage('serial', 'serial and not slow', ('tests/x.py',))); "
        "sha = os.environ['ATC_INTEGRATION_SHA']; "
        "tree = inputs.entries(inputs.git_reader(Path.cwd()), sha); "
        "excluded = [path for _mode, _blob, path in tree if path.startswith('docs/')]; "
        "ev.write_report(os.environ, Path.cwd(), paths or None, stages, classification='impact-selected', "
        "inputs=inputs.summary(tree, excluded, sha))"
    )
    return [sys.executable, "-c", script]


def isolate(base: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The Git identity and configuration and the temporary directory a repository here is built under."""
    for key in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(key)
    for key, value in {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    }.items():
        monkeypatch.setenv(key, value)
    scratch = base / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    return base / "repo"


TASK_IDS = {"first": "ATC-0001", "second": "ATC-0002"}


def task_record(task: str, branch: str) -> str:
    """The record a topic branch carries: its own copy, naming the branch, that `atc integrate ID` reads."""
    return yaml.safe_dump({
        "task_id": task, "repository": "example/repo", "base_sha": "0" * 40, "scope": "evidence",
        "governance_source": "example/governance", "governance_revision": "0" * 40, "branch": branch,
        "authority": {"edit": True, "commit": True, "push_topic": False, "integrate_main": False,
                      "push_main": False, "deploy": False},
    }, sort_keys=False, allow_unicode=True)


def git_env() -> dict[str, str]:
    """The environment the base repository is built in: the identity of `isolate`, no user or system configuration."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    return env


def built_repository(root: Path) -> None:
    """The base repository: one commit each of the lock, the Python version, a note, the verifier argv and AGENTS.md."""
    git_history.new_repository(root, [
        git_history.Commit({"uv.lock": "lock 1\n"}, "edit uv.lock"),
        git_history.Commit({".python-version": "3.13\n"}, "edit .python-version"),
        git_history.Commit({"docs/notes.md": "notes\n"}, "edit docs/notes.md"),
        git_history.Commit({ARGV_FILE: json.dumps(verifier_argv())}, f"edit {ARGV_FILE}"),
        git_history.Commit({"AGENTS.md": f"# AGENTS.md\n\n## Task records\n\n- Task prefix: ATC\n\n"
                                         f"## Integration verification\n\n- Verifier argv file: {ARGV_FILE}\n"},
                           "edit AGENTS.md"),
    ], env=git_env())


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = isolate(tmp_path, monkeypatch)
    git_history.copied(tmp_path_factory, "evidence-base", root, built_repository)
    return root


def topic(repo: Path, edits: dict[str, str], branch: str) -> str:
    run_git(repo, "switch", "-q", "-c", branch)
    task = TASK_IDS.get(branch, "ATC-0009")
    commit(repo, f".atc/tasks/{task}.yaml", task_record(task, branch))
    for path, content in edits.items():
        commit(repo, path, content)
    tip = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "switch", "-q", "main")
    return tip


def workspace_beside(repo: Path) -> Path:
    """A workspace.yaml beside ``repo`` registering it under its directory name; returns that workspace root."""
    (repo.parent / "workspace.yaml").write_text(
        f"version: 1\nworkspace_root: '{repo.parent}'\nprojects:\n  {repo.name}:\n    repo: {repo.name}\n"
        f"    worktrees: worktrees/{repo.name}\n    state: state/{repo.name}-data\n",
        encoding="utf-8",
    )
    return repo.parent


def integrate(repo: Path, branch: str, reviewed: str) -> None:
    """`atc integrate ID --sha SHA` of ``reviewed``, the tip of ``branch``, whose record names that branch."""
    assert gi.main([TASK_IDS[branch], "--sha", reviewed], root=workspace_beside(repo)) == 0


def decide(repo: Path, pushed: str, paths, stages=STAGES) -> ev.Decision:
    return ev.check(lambda *args: run_git(repo, *args), repo, pushed, paths, stages, repo / ARGV_FILE)


def record_path(repo: Path, sha: str) -> Path:
    return repo / ".git" / "atc" / "verification-evidence" / f"{sha}.json"


@pytest.fixture(scope="module")
def verified_template(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """A repository after one fast-forward integration whose verifier ran the tests of package a, built once."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        root = isolate(tmp_path_factory.mktemp("verified"), monkeypatch)
        git_history.copied(tmp_path_factory, "evidence-base", root, built_repository)
        tip = topic(root, {"packages/a/src/x.py": "x = 1\n"}, "first")
        integrate(root, "first", tip)
    return root, tip


@pytest.fixture
def verified(repo: Path, verified_template: tuple[Path, str]) -> str:
    """``repo`` replaced by a copy of the template at the same path; the record names commits, not paths."""
    template, tip = verified_template
    shutil.rmtree(repo, onexc=lambda function, path, _error: (os.chmod(path, stat.S_IWRITE), function(path)))
    shutil.copytree(template, repo, symlinks=True)
    return tip


def rewrite(repo: Path, sha: str, change) -> None:
    path = record_path(repo, sha)
    record = json.loads(path.read_text(encoding="utf-8"))
    change(record)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_integrated_commit_reuses_its_record(repo: Path, verified: str) -> None:
    decision = decide(repo, verified, [A])
    assert (decision.reuse, decision.reason, decision.path) == (True, None, record_path(repo, verified))
    line = ev.describe(decision)
    assert line.startswith(f"pre-push: tests REUSED (atc integrate evidence, candidate {verified}, verified 20")
    assert decide(repo, verified, [A + "/test_x.py"]).reuse
    assert decide(repo, verified, None).reuse


def test_recorded_python_version_is_not_compared(repo: Path, verified: str) -> None:
    rewrite(repo, verified, lambda record: record["report"].update(python="0.0.0"))
    assert decide(repo, verified, [A]).reuse


def test_merge_result_does_not_reuse_the_reviewed_tip_record(repo: Path) -> None:
    tip = topic(repo, {"packages/a/src/x.py": "x = 1\n"}, "first")
    # A published topic integrates as a merge.
    origin = repo.parent / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], capture_output=True, check=True)
    run_git(repo, "remote", "add", "origin", str(origin))
    run_git(repo, "push", "-q", "origin", "first")
    commit(repo, "packages/b/src/y.py", "y = 1\n")
    integrate(repo, "first", tip)
    merged = run_git(repo, "rev-parse", "main")
    assert merged != tip and decide(repo, merged, [A]).reuse
    assert decide(repo, tip, [A]).reason == "NO_RECORD"
    record_path(repo, tip).write_bytes(record_path(repo, merged).read_bytes())
    assert decide(repo, tip, [A]).reason == "INPUTS_MISMATCH"
    # The commit and tree a record names are for audit; its run's inputs decide.
    rewrite(repo, merged, lambda record: record.update(
        candidate_sha=tip, tree=run_git(repo, "rev-parse", f"{tip}^{{tree}}")))
    assert decide(repo, merged, [A]).reuse


@pytest.mark.integration
def test_an_amended_commit_with_the_same_tree_reuses_the_record_by_its_inputs(repo: Path, verified: str) -> None:
    run_git(repo, "commit", "-q", "--amend", "-m", "reworded")
    amended = run_git(repo, "rev-parse", "HEAD")
    assert amended != verified
    decision = decide(repo, amended, [A])
    assert (decision.reuse, decision.path) == (True, record_path(repo, verified))
    assert ev.describe(decision).endswith(f"reused_from ran_on {verified})")


@pytest.mark.integration
def test_a_change_outside_the_input_set_reuses_and_one_inside_does_not(repo: Path, verified: str) -> None:
    documented = commit(repo, "docs/notes.md", "notes 2\n")
    assert decide(repo, documented, [A]).path == record_path(repo, verified)
    assert decide(repo, documented, [A]).reuse
    changed = commit(repo, "packages/a/src/x.py", "x = 2\n")
    assert decide(repo, changed, [A]).reason == "NO_RECORD"


@pytest.mark.integration
def test_record_with_other_inputs_does_not_reuse(repo: Path, verified: str) -> None:
    rewrite(repo, verified, lambda record: record["report"]["inputs"].update(digest="0" * 64))
    assert decide(repo, verified, [A]).reason == "INPUTS_MISMATCH"
    rewrite(repo, verified, lambda record: record["report"]["inputs"].update(excluded=[]))
    assert decide(repo, verified, [A]).reason == "INPUTS_MISMATCH"


def recorded(repo: Path, sha: str) -> dict:
    return json.loads(record_path(repo, sha).read_text(encoding="utf-8"))


@pytest.fixture
def chained(repo: Path, verified: str) -> tuple[str, str, str]:
    """``(remote tip, first candidate, second candidate)``: two integrations on ``main`` since the remote's tip,
    the first verified on package a, the second on package b."""
    second = topic(repo, {"packages/b/src/y.py": "y = 1\n"}, "second")
    integrate(repo, "second", second)
    assert run_git(repo, "rev-parse", "main") == second and recorded(repo, second)["expected_main"] == verified
    return recorded(repo, verified)["expected_main"], verified, second


def decide_from(repo: Path, pushed: str, paths, bases) -> ev.Decision:
    return ev.check(lambda *args: run_git(repo, *args), repo, pushed, paths, STAGES, repo / ARGV_FILE, bases=bases)


@pytest.mark.integration
def test_two_unpushed_integrations_reuse_their_records_together(repo: Path, chained: tuple[str, str, str]) -> None:
    remote, first, second = chained
    # The push range remote..main spans both integrations; the last verifier ran package b only.
    decision = decide_from(repo, second, [A, B], [remote])
    assert (decision.reuse, decision.path) == (True, record_path(repo, second))
    assert [link["candidate_sha"] for link in decision.chain] == [first, second]
    assert ev.describe(decision).endswith(f"reused_from ran_on {second}, chain of 2 integrations from {remote})")
    assert decide_from(repo, second, [B], [remote]).chain == ()
    assert decide_from(repo, second, [A, B], ["f" * 40, remote]).reuse


@pytest.mark.integration
def test_a_record_alone_covers_only_its_own_integration(repo: Path, chained: tuple[str, str, str]) -> None:
    remote, first, second = chained
    for bases in ((), [first], ["f" * 40]):
        decision = decide_from(repo, second, [A, B], bases)
        assert (decision.reuse, decision.reason, decision.chain) == (False, "SELECTION_NOT_COVERED", ())
    assert ev.describe(decide(repo, second, [A, B])) == "pre-push: tests RUN (evidence: SELECTION_NOT_COVERED)"
    assert decide(repo, second, [B]).reuse


@pytest.mark.integration
def test_a_chain_covers_no_test_that_none_of_its_verifiers_ran(repo: Path, chained: tuple[str, str, str]) -> None:
    remote, _first, second = chained
    assert decide_from(repo, second, [A, B, "packages/c/tests"], [remote]).reason == "SELECTION_NOT_COVERED"
    assert decide_from(repo, second, [], [remote]).reason == "SELECTION_NOT_COVERED"


@pytest.mark.integration
@pytest.mark.parametrize("change", [
    lambda record: record.update(clean=False),
    lambda record: record["report"]["inputs"].update(digest="0" * 64),
    lambda record: record.update(platform={"system": "other", "machine": "other"}),
    lambda record: record.update(verify_argv=["other"]),
    lambda record: record["report"]["selector"].update(version="0.0.0"),
    lambda record: record["report"].update(stages=[]),
    lambda record: record["report"].update(time_slack=5),
    lambda record: record["report"].update(dependency_inputs={}),
    lambda record: record.update(candidate_sha="0" * 40),
    lambda record: record.update(schema="atc-verification-evidence/2"),
], ids=["not-clean", "inputs", "platform", "argv", "selector", "stages", "slack", "dependency", "candidate", "schema"])
def test_an_earlier_record_that_fails_a_row_breaks_the_chain(repo: Path, chained: tuple[str, str, str], change) -> None:
    remote, first, second = chained
    rewrite(repo, first, change)
    decision = decide_from(repo, second, [A, B], [remote])
    assert (decision.reuse, decision.reason) == (False, "SELECTION_NOT_COVERED")


@pytest.mark.integration
@pytest.mark.parametrize("damage", [
    lambda path: path.unlink(),
    lambda path: path.write_bytes(b"not json"),
    lambda path: path.write_bytes(b"[]"),
], ids=["missing", "not-json", "not-object"])
def test_an_earlier_record_that_cannot_be_read_breaks_the_chain(repo: Path, chained: tuple[str, str, str],
                                                               damage) -> None:
    remote, first, second = chained
    damage(record_path(repo, first))
    assert decide_from(repo, second, [A, B], [remote]).reason == "SELECTION_NOT_COVERED"


@pytest.mark.integration
@pytest.mark.parametrize("before", [None, 7, "../outside", "F" * 40, "loop"], ids=["absent", "number", "path", "upper", "loop"])
def test_a_link_that_names_no_earlier_commit_breaks_the_chain(repo: Path, chained: tuple[str, str, str],
                                                              before) -> None:
    remote, first, second = chained
    (record_path(repo, second).parent / "outside.json").write_bytes(record_path(repo, first).read_bytes())
    rewrite(repo, first, lambda record: record.update(expected_main=second if before == "loop" else before))
    assert decide_from(repo, second, [A, B], [remote]).reason == "SELECTION_NOT_COVERED"


@pytest.mark.integration
def test_a_record_found_by_its_inputs_starts_no_chain(repo: Path, chained: tuple[str, str, str]) -> None:
    remote, _first, second = chained
    run_git(repo, "commit", "-q", "--amend", "-m", "reworded")
    amended = run_git(repo, "rev-parse", "HEAD")
    decision = decide_from(repo, amended, [A, B], [remote])
    assert (decision.reuse, decision.reason, decision.path) == (False, "SELECTION_NOT_COVERED",
                                                                 record_path(repo, second))
    assert decide_from(repo, amended, [B], [remote]).reuse


def test_full_selection_is_not_covered_by_a_targeted_record(repo: Path, verified: str) -> None:
    assert decide(repo, verified, []).reason == "SELECTION_NOT_COVERED"
    rewrite(repo, verified, lambda record: record["report"].update(selection={"full": True, "paths": []}))
    assert decide(repo, verified, []).reuse and decide(repo, verified, [A, B]).reuse


def test_record_from_another_platform_does_not_reuse(repo: Path, verified: str,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    other = "linux" if sys.platform == "win32" else "win32"
    monkeypatch.setattr(ev.sys, "platform", other)
    assert decide(repo, verified, [A]).reason == "PLATFORM_MISMATCH"
    monkeypatch.undo()
    rewrite(repo, verified, lambda record: record["platform"].update(machine="other"))
    assert decide(repo, verified, [A]).reason == "PLATFORM_MISMATCH"


@pytest.mark.parametrize("name", ev.default_dependency_files())
def test_changed_dependency_input_does_not_reuse(repo: Path, verified: str, name: str) -> None:
    (repo / name).write_text("changed\n", encoding="utf-8")
    assert decide(repo, verified, [A]).reason == "DEPENDENCY_MISMATCH"
    (repo / name).unlink()
    assert decide(repo, verified, [A]).reason == "DEPENDENCY_MISMATCH"


@pytest.mark.integration
@pytest.mark.parametrize("name", ev.default_dependency_files())
def test_the_line_ends_of_a_dependency_file_do_not_refuse_a_reuse(repo: Path, verified: str, name: str) -> None:
    data = (repo / name).read_bytes().replace(b"\r", b"")
    for copy in (data, data.replace(b"\n", b"\r\n")):
        (repo / name).write_bytes(copy)
        assert decide(repo, verified, [A]).reuse


@pytest.mark.unit
def test_a_dependency_digest_ignores_carriage_returns_and_nothing_else(tmp_path: Path) -> None:
    def digest(data: bytes) -> str:
        (tmp_path / "uv.lock").write_bytes(data)
        return ev.dependency_digests(tmp_path, ["uv.lock"])["uv.lock"]

    lock = b"version = 1\n\n[[package]]\nname = \"a\"\n"
    assert digest(lock) == digest(lock.replace(b"\n", b"\r\n")) == hashlib.sha256(lock).hexdigest()
    others = [lock.replace(b"1", b"2"), lock.replace(b"\n\n", b"\n"), lock + b"\n", lock.rstrip(b"\n"),
              lock.replace(b" = ", b"="), lock.replace(b"a", b"A"), b""]
    assert len({digest(data) for data in (lock, *others)}) == len(others) + 1


def test_record_without_dependency_inputs_does_not_reuse(repo: Path, verified: str) -> None:
    rewrite(repo, verified, lambda record: record["report"].update(dependency_inputs={}))
    assert decide(repo, verified, [A]).reason == "DEPENDENCY_MISMATCH"


def test_inline_verifier_other_than_the_argv_file_does_not_reuse(repo: Path) -> None:
    tip = topic(repo, {"packages/a/src/x.py": "x = 1\n"}, "first")
    integrate(repo, "first", tip)
    assert record_path(repo, tip).is_file()
    rewrite(repo, tip, lambda record: record.__setitem__("verify_argv", [*verifier_argv(), "extra"]))
    assert decide(repo, tip, [A]).reason == "ARGV_MISMATCH"


@pytest.mark.parametrize("content", [None, "not json"])
def test_unreadable_argv_file_does_not_reuse(repo: Path, verified: str, content: str | None) -> None:
    (repo / ARGV_FILE).unlink()
    if content is not None:
        (repo / ARGV_FILE).write_text(content, encoding="utf-8")
    assert decide(repo, verified, [A]).reason == "ARGV_MISMATCH"


def test_other_selector_version_does_not_reuse(repo: Path, verified: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ev, "__version__", "0.4.0")
    assert decide(repo, verified, [A]).reason == "SELECTOR_MISMATCH"
    monkeypatch.undo()
    rewrite(repo, verified, lambda record: record["report"]["selector"].update(name="other"))
    assert decide(repo, verified, [A]).reason == "SELECTOR_MISMATCH"


@pytest.mark.parametrize("stages", [
    STAGES[:1],
    (ev.Stage("parallel", "not slow"), STAGES[1]),
    (STAGES[0], ev.Stage("serial", "serial and not slow")),
], ids=["fewer", "marker", "ignore"])
def test_other_stages_do_not_reuse(repo: Path, verified: str, stages) -> None:
    assert decide(repo, verified, [A], stages).reason == "STAGES_MISMATCH"


@pytest.mark.integration
def test_another_time_slack_does_not_reuse(repo: Path, verified: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert json.loads(record_path(repo, verified).read_text(encoding="utf-8"))["report"]["time_slack"] == 2.0
    monkeypatch.setenv("ATC_TEST_TIME_SLACK", "5")
    assert decide(repo, verified, [A]).reason == "TIME_SLACK_MISMATCH"
    monkeypatch.setenv("ATC_TEST_TIME_SLACK", "2")
    assert decide(repo, verified, [A]).reuse
    rewrite(repo, verified, lambda record: record["report"].update(time_slack=5))
    assert decide(repo, verified, [A]).reason == "TIME_SLACK_MISMATCH"


def test_dirty_candidate_record_does_not_reuse(repo: Path, verified: str) -> None:
    rewrite(repo, verified, lambda record: record.update(clean=False))
    assert decide(repo, verified, [A]).reason == "NOT_CLEAN"


@pytest.mark.parametrize("damage,reason", [
    (lambda raw: raw[: len(raw) // 2], "UNREADABLE"),
    (lambda raw: b"not json", "UNREADABLE"),
    (lambda raw: b"", "UNREADABLE"),
    (lambda raw: b"\xff\xfe", "UNREADABLE"),
    (lambda raw: b"[" + raw + b"]", "UNREADABLE"),
], ids=["truncated", "not-json", "empty", "not-utf8", "not-object"])
def test_damaged_record_does_not_reuse(repo: Path, verified: str, damage, reason: str) -> None:
    path = record_path(repo, verified)
    path.write_bytes(damage(path.read_bytes()))
    decision = decide(repo, verified, [A])
    assert (decision.reuse, decision.reason) == (False, reason)


@pytest.mark.parametrize("change", [
    lambda record: record.update(schema="atc-verification-evidence/2"),
    lambda record: record.pop("schema"),
    lambda record: record["report"].pop("inputs"),
    lambda record: record["report"]["inputs"].pop("excluded"),
    lambda record: record.pop("clean"),
    lambda record: record.update(clean="true"),
    lambda record: record.pop("verify_argv"),
    lambda record: record.pop("platform"),
    lambda record: record.pop("report"),
    lambda record: record["report"].pop("selector"),
    lambda record: record["report"].pop("selection"),
    lambda record: record["report"]["selection"].pop("full"),
    lambda record: record["report"]["selection"].update(paths="packages/a/tests"),
    lambda record: record["report"].pop("stages"),
    lambda record: record["report"].pop("dependency_inputs"),
    lambda record: record["report"].update(schema="atc-verification-report/1"),
    lambda record: record["report"].pop("time_slack"),
    lambda record: record["report"].update(time_slack=True),
    lambda record: record["report"].update(time_slack="2"),
], ids=["schema-version", "no-schema", "no-run-inputs", "no-excluded", "no-clean", "clean-type", "no-argv", "no-platform",
        "no-report", "no-selector", "no-selection", "no-full", "paths-type", "no-stages", "no-inputs",
        "report-schema-1", "no-slack", "slack-bool", "slack-text"])
def test_record_of_another_shape_does_not_reuse(repo: Path, verified: str, change) -> None:
    rewrite(repo, verified, change)
    assert decide(repo, verified, [A]).reason == "SCHEMA_MISMATCH"


def test_verifier_without_report_leaves_no_record(repo: Path) -> None:
    commit(repo, ARGV_FILE, json.dumps([sys.executable, "-c", "pass"]))
    tip = topic(repo, {"packages/a/src/x.py": "x = 1\n"}, "first")
    integrate(repo, "first", tip)
    assert run_git(repo, "rev-parse", "main") == tip
    decision = decide(repo, tip, [A])
    assert (decision.reuse, decision.reason) == (False, "NO_RECORD")
    assert ev.describe(decision) == "pre-push: tests RUN (evidence: NO_RECORD)"


def test_git_failure_while_checking_does_not_reuse(repo: Path, verified: str) -> None:
    def broken(*args: str) -> str:
        raise SelectionError("git unavailable")
    decision = ev.check(broken, repo, verified, [A], STAGES, repo / ARGV_FILE)
    assert (decision.reuse, decision.reason) == (False, "CHECK_FAILED")

    def no_tree(*args: str) -> str:
        if args[0] == "ls-tree":
            raise SelectionError("bad object")
        return run_git(repo, *args)
    decision = ev.check(no_tree, repo, verified, [A], STAGES, repo / ARGV_FILE)
    assert (decision.reuse, decision.reason) == (False, "CHECK_FAILED")


def test_check_never_writes(repo: Path, verified: str) -> None:
    directory = record_path(repo, verified).parent
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    for paths in ([A], [A, B], []):
        decide(repo, verified, paths)
    decide(repo, "0" * 40, [A])
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
    assert run_git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("recorded,own,expected", [
    ({"full": True, "paths": []}, {"full": True, "paths": []}, True),
    ({"full": True, "paths": []}, {"full": False, "paths": [A]}, True),
    ({"full": False, "paths": [A]}, {"full": True, "paths": []}, False),
    ({"full": False, "paths": [A, B]}, {"full": False, "paths": [B]}, True),
    ({"full": False, "paths": [A]}, {"full": False, "paths": [A, B]}, False),
    ({"full": False, "paths": [A]}, {"full": False, "paths": [A + "/test_x.py"]}, True),
    ({"full": False, "paths": [A + "/test_x.py"]}, {"full": False, "paths": [A]}, False),
    ({"full": False, "paths": [A]}, {"full": False, "paths": [A + "_more/test_x.py"]}, False),
    ({"full": False, "paths": [A + "/"]}, {"full": False, "paths": [A.replace("/", "\\") + "\\test_x.py"]}, True),
    ({"full": False, "paths": []}, {"full": False, "paths": []}, True),
    ({"full": False, "paths": []}, {"full": False, "paths": [A]}, False),
])
def test_covers(recorded, own, expected: bool) -> None:
    assert ev.covers(recorded, own) is expected


def test_selection_record() -> None:
    assert ev.selection_record(None) == {"full": False, "paths": []}
    assert ev.selection_record([]) == {"full": True, "paths": []}
    assert ev.selection_record(["packages\\a\\tests", B]) == {"full": False, "paths": [A, B]}


def test_report_carries_the_compared_fields(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_bytes(b"lock\n")
    target = tmp_path / "out" / "report.json"
    target.parent.mkdir()
    assert ev.write_report({}, tmp_path, [A], STAGES) is None
    assert ev.write_report({ev.REPORT_ENV: str(target)}, tmp_path, [A], STAGES, checks=["RUFF"]) == target
    report = json.loads(target.read_text(encoding="utf-8"))
    assert report.pop("python").count(".") == 2
    assert report == {
        "schema": "atc-verification-report/3",
        "selector": {"name": "atc-testkit", "version": atc_testkit.__version__},
        "selection": {"full": False, "paths": [A]},
        "stages": [{"name": "parallel", "marker": "not slow and not serial", "ignore": []},
                   {"name": "serial", "marker": "serial and not slow", "ignore": ["tests/x.py"]}],
        "dependency_inputs": {
            "uv.lock": "d8c9f2728aa278ebcd33ccedf3ad309a866870ad5fb93a03526b4b7655c9e911",
            ".python-version": "absent",
        },
        "time_slack": 2.0,
        "inputs": None,
        "checks": ["RUFF"],
    }
    assert integration_evidence._valid_report(report)
    ran = {"ran_on": "a" * 40, "digest": "d" * 64, "excluded": ["docs/x.md"]}
    ev.write_report({ev.REPORT_ENV: str(target)}, tmp_path, [A], STAGES, inputs=ran)
    report = json.loads(target.read_text(encoding="utf-8"))
    assert report["inputs"] == ran and integration_evidence._valid_report(report)


@pytest.mark.unit
def test_the_report_records_the_slack_the_environment_sets(tmp_path: Path) -> None:
    target = tmp_path / "report.json"
    ev.write_report({ev.REPORT_ENV: str(target), "ATC_TEST_TIME_SLACK": "5"}, tmp_path, [A], STAGES)
    assert json.loads(target.read_text(encoding="utf-8"))["time_slack"] == 5.0


@pytest.mark.unit
def test_the_evidence_module_names_the_schemas_and_directory_atc_integrate_reads() -> None:
    assert (ev.REPORT_SCHEMA, ev.RECORD_SCHEMA) == (integration_evidence.REPORT_SCHEMAS[-1],
                                                    integration_evidence.EVIDENCE_SCHEMA)
    assert ev.EVIDENCE_DIR == integration_evidence.EVIDENCE_DIR
