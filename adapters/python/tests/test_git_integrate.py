from __future__ import annotations

import json
import re
import shutil
import sys
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from atc_testkit import locations
import atc_cli
import git_history
import git_integrate as gi
import git_preflight as gp
import integration_candidate
import integration_evidence
import integration_stop
import integration_target
import json_fields
import push
import verifier_run

SETTLE = 20.0  # seconds a process gets to reach a state on a loaded host

CANDIDATE_PATH_BOUND = 64


def run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return result.stdout.strip()


def commit(repo: Path, path: str, content: str) -> str:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(content, encoding="utf-8")
    run_git(repo, "add", "--", path)
    run_git(repo, "commit", "-q", "-m", f"edit {path}")
    return run_git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, atc_tmp: Path, monkeypatch: pytest.MonkeyPatch,
         tmp_path_factory: pytest.TempPathFactory) -> Path:
    # The command's own git calls inherit this environment, so the merge
    # commit gets a fixed identity and no user or system config applies.
    for key in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(key)
    for key, value in {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ATC_ROOT", raising=False)
    root = tmp_path / "repo"
    git_history.copied(tmp_path_factory, "integrate", root, lambda built: git_history.new_repository(built, [
        git_history.Commit({"a.txt": "a\n"}, "edit a.txt"),
        git_history.Commit({"b.txt": "b\n"}, "edit b.txt"),
        git_history.Commit({"verify.json": verify_command(), "AGENTS.md": agents_md()}, "edit AGENTS.md"),
    ]))
    register(root)
    return root


TASK_PREFIX = "ATC"
# The record ID each topic branch carries, allocated by `topic`; `integrate` names it.
TASK_IDS: dict[str, str] = {"topic": "ATC-0001"}  # the default branch of `topic`
OWNER = integration_target.OWNER_RUN_QUOTE


def task_id(branch: str) -> str:
    return TASK_IDS.setdefault(branch, f"{TASK_PREFIX}-{len(TASK_IDS) + 1:04d}")


def task_record(branch: str) -> str:
    """A minimal record binding ``branch`` to its task: the record `atc integrate` reads from the reviewed tree."""
    return (
        f"task_id: {task_id(branch)}\nrepository: example/demo\nbase_sha: {'0' * 40}\nscope: plan § 1\n"
        f"governance_source: example/governance\ngovernance_revision: {'0' * 40}\nbranch: {branch}\n"
        "authority:\n  edit: true\n  commit: true\n  push_topic: false\n  integrate_main: false\n"
        "  push_main: false\n  deploy: false\n"
    )


def register(repo: Path, name: str = "repo", workspace: Path | None = None) -> Path:
    """A workspace.yaml in ``workspace`` (default: beside ``repo``) registering ``repo`` as ``name``; the
    workspace root it returns is `--root`."""
    workspace = repo.parent if workspace is None else workspace
    (workspace / "workspace.yaml").write_text(
        f"version: 1\nworkspace_root: '{workspace}'\nprojects:\n  {name}:\n"
        f"    repo: {repo.relative_to(workspace).as_posix()}\n    worktrees: worktrees/{name}\n"
        f"    state: state/{name}-data\n",
        encoding="utf-8",
    )
    return workspace


def declare_verifier(repo: Path, argv: str, timeout: str | None = None) -> str:
    """Commit the verification section and argv file `atc integrate` reads from main."""
    (repo / "verify.json").write_text(argv, encoding="utf-8")
    run_git(repo, "add", "--", "verify.json")
    return commit(repo, "AGENTS.md", agents_md(timeout))


def agents_md(timeout: str | None = None) -> str:
    """The AGENTS.md `declare_verifier` commits: the task prefix and the verification section."""
    lines = "- Verifier argv file: verify.json\n" + (f"- Verifier timeout: {timeout}\n" if timeout else "")
    return (f"# AGENTS.md\n\n## Task records\n\n- Task prefix: {TASK_PREFIX}\n\n"
            f"## Integration verification\n\n{lines}\n## Other\n")


def topic(repo: Path, edits: dict[str, str], branch: str = "topic") -> str:
    """A new ``branch`` from main with one commit per edit, made without checking it out; its tip."""
    # The record rides in the first commit, so a topic keeps one commit per edit.
    record = f".atc/tasks/{task_id(branch)}.yaml"
    commits = [git_history.Commit({path: content, **({record: task_record(branch)} if index == 0 else {})},
                                  f"edit {path}") for index, (path, content) in enumerate(edits.items())]
    return git_history.import_commits(repo, branch, commits, start="main")[-1]


def main_tip(repo: Path) -> str:
    return run_git(repo, "rev-parse", "main")


def add_origin(repo: Path) -> Path:
    """A bare `origin` beside the repository, added once."""
    origin = repo.parent / "origin.git"
    if not origin.exists():
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], capture_output=True, check=True)
        run_git(repo, "remote", "add", "origin", str(origin))
    return origin


def publish(repo: Path, *refs: str) -> None:
    """Push ``refs`` to origin, so a topic branch there is at its reviewed SHA."""
    add_origin(repo)
    run_git(repo, "push", "-q", "origin", *refs)


def verify_command() -> str:
    script = (
        "import os,subprocess; "
        "assert subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()==os.environ['ATC_INTEGRATION_SHA']; "
        "assert not subprocess.check_output(['git','status','--porcelain'],text=True).strip()"
    )
    return json.dumps([sys.executable, "-c", script])


def refusal(err: str) -> tuple[str, str]:
    """The refusal line of stderr and the line after it."""
    lines = err.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith(("STOP ", "ERROR ")))
    return lines[at], (lines[at + 1] if at + 1 < len(lines) else "")


def integrate(repo: Path, branch: str, reviewed: str, *extra: str) -> int:
    """`atc integrate ID --sha reviewed` in the workspace beside ``repo``; ``ID`` is the record ``topic`` made
    for ``branch``."""
    return gi.main([task_id(branch), "--sha", reviewed, *extra], root=repo.parent)


def test_fast_forward_advances_main_to_reviewed(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip) == 0
    assert main_tip(repo) == tip
    line = capsys.readouterr().out.strip()
    assert line.startswith(f'FF repo main {before[:12]} -> {tip[:12]} task="ATC-0001" authority=owner_words log ')
    assert run_git(repo, "status", "--porcelain") == ""


def test_no_ff_merges_with_subject_and_parents(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"}, branch="claude+demo-topic")
    publish(repo, "claude+demo-topic")
    before = commit(repo, "c.txt", "c\n")
    assert integrate(repo, "claude+demo-topic", tip) == 0
    after = main_tip(repo)
    assert run_git(repo, "rev-parse", "main^1", "main^2").split() == [before, tip]
    assert run_git(repo, "log", "-1", "--format=%s", "main") == "merge(demo-topic): integrate reviewed changes"
    assert capsys.readouterr().out.strip().startswith(f"NO_FF repo main {before[:12]} -> {after[:12]} task=")


@pytest.mark.parametrize(("branch", "expected"), [
    ("claude+demo-topic", "demo-topic"),
    ("topic/demo-topic", "demo-topic"),
    ("task/demo-topic", "demo-topic"),
    ("demo-topic", "demo-topic"),
    ("feature/demo", "feature/demo"),
])
def test_topic_name(branch: str, expected: str) -> None:
    assert integration_candidate.topic_name(branch) == expected


@pytest.mark.parametrize("branch", ["topic/x-y", "task/x-y"])
def test_no_ff_subject_strips_prefix(repo: Path, branch: str) -> None:
    tip = topic(repo, {"a.txt": "a2\n"}, branch=branch)
    publish(repo, branch)
    commit(repo, "c.txt", "c\n")
    assert integrate(repo, branch, tip) == 0
    assert run_git(repo, "log", "-1", "--format=%s", "main") == "merge(x-y): integrate reviewed changes"


def stop_unknown(repo: Path) -> str:
    topic(repo, {"a.txt": "a2\n"})
    return "0123456789abcdef0123456789abcdef01234567"


def stop_rewritten(repo: Path) -> str:
    reviewed = topic(repo, {"a.txt": "a2\n"})
    run_git(repo, "switch", "-q", "topic")
    run_git(repo, "commit", "-q", "--amend", "-m", "reworded")
    run_git(repo, "switch", "-q", "main")
    return reviewed


def stop_unreviewed(repo: Path) -> str:
    reviewed = topic(repo, {"a.txt": "a2\n"})
    run_git(repo, "switch", "-q", "topic")
    commit(repo, "a.txt", "a3\n")
    run_git(repo, "switch", "-q", "main")
    return reviewed


def stop_already_merged(repo: Path) -> str:
    tip = topic(repo, {"a.txt": "a2\n"})
    run_git(repo, "merge", "-q", "--ff-only", tip)
    return tip


def stop_not_on_main(repo: Path) -> str:
    tip = topic(repo, {"a.txt": "a2\n"})
    run_git(repo, "switch", "-q", "-c", "elsewhere")
    return tip


def stop_dirty(repo: Path) -> str:
    tip = topic(repo, {"a.txt": "a2\n"})
    (repo / "b.txt").write_text("dirty\n", encoding="utf-8")
    return tip


def stop_conflict(repo: Path) -> str:
    tip = topic(repo, {"a.txt": "topic\n"})
    commit(repo, "a.txt", "main\n")
    return tip


def stop_overlap(repo: Path) -> str:
    commit(repo, "a.txt", "1\n2\n3\n4\n5\n6\n")
    tip = topic(repo, {"a.txt": "one\n2\n3\n4\n5\n6\n"})
    commit(repo, "a.txt", "1\n2\n3\n4\n5\nsix\n")
    return tip


@pytest.mark.parametrize(("reason", "setup"), [
    ("SHA_NOT_FOUND", stop_unknown),
   ("UNREVIEWED_COMMITS", stop_unreviewed),
    ("ALREADY_MERGED", stop_already_merged),
    ("CHECKOUT_NOT_ON_MAIN", stop_not_on_main),
    ("CHECKOUT_DIRTY", stop_dirty),
    ("CONFLICT", stop_conflict),
    ("OVERLAP", stop_overlap),
])
def test_preflight_stop_leaves_main_unchanged(repo: Path, capsys: pytest.CaptureFixture[str], reason: str, setup) -> None:
    reviewed = setup(repo)
    before = main_tip(repo)
    head = run_git(repo, "rev-parse", "HEAD")
    status = run_git(repo, "status", "--porcelain")
    assert integrate(repo, "topic", reviewed) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith(f"STOP {reason}: ")
    assert after.startswith("hint: ")
    assert (main_tip(repo), run_git(repo, "rev-parse", "HEAD"), run_git(repo, "status", "--porcelain")) == (before, head, status)
    assert not (repo / ".git" / "MERGE_HEAD").exists()


@pytest.mark.integration
def test_a_reviewed_prefix_under_twelve_characters_stops(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    assert integrate(repo, "topic", tip[:11]) == 2
    first, after = refusal(capsys.readouterr().err)
    assert first == f"ERROR SHA_INVALID --sha {tip[:11]} is not 12 to 40 hex characters"
    assert after == "hint: run again with --sha and the full SHA the formal review named"
    assert main_tip(repo) == before


@pytest.mark.integration
def test_a_twelve_character_prefix_integrates_and_the_record_holds_the_full_sha(
        repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip[:12].upper()) == 0
    assert main_tip(repo) == tip
    record = json.loads((repo / ".git" / "atc" / "integrations.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert record["reviewed"] == tip


@pytest.mark.integration
def test_an_unknown_prefix_stops(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", "0" * 12) == 1
    assert refusal(capsys.readouterr().err)[0] == (
        "STOP SHA_NOT_FOUND: the reviewed SHA does not resolve to a commit in this repository: 000000000000")


def colliding_commits(repo: Path, length: int) -> tuple[str, str]:
    """Write two commit objects whose IDs share their first ``length`` characters."""
    import hashlib

    tree = run_git(repo, "rev-parse", "main^{tree}")
    seen: dict[str, bytes] = {}
    for n in range(1 << 20):
        body = f"tree {tree}\nauthor t <t@example.com> {n} +0000\ncommitter t <t@example.com> {n} +0000\n\nc\n".encode()
        sha = hashlib.sha1(b"commit %d\x00" % len(body) + body).hexdigest()
        if sha[:length] in seen:
            ids = []
            for content in (seen[sha[:length]], body):
                written = subprocess.run(["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"],
                                         input=content, capture_output=True, check=True)
                ids.append(written.stdout.decode().strip())
            return ids[0], ids[1]
        seen[sha[:length]] = body
    raise AssertionError("no collision")


@pytest.mark.integration
def test_an_ambiguous_prefix_stops_and_lists_the_matches(
        repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # Git abbreviates no shorter than four characters, so the floor drops to four.
    monkeypatch.setattr(integration_target, "MIN_PREFIX", 4)
    topic(repo, {"a.txt": "a2\n"})
    first_id, second_id = colliding_commits(repo, 4)
    before = main_tip(repo)
    assert integrate(repo, "topic", first_id[:4]) == 1
    line, after = refusal(capsys.readouterr().err)
    assert line.startswith(f"STOP AMBIGUOUS_SHA: --sha {first_id[:4]} matches ")
    shown = line.rsplit(": ", 1)[1].split(", ")
    for full in (first_id, second_id):
        assert [cut for cut in shown if full.startswith(cut) and 4 < len(cut) < 40] != []
    assert after == "hint: run again with a longer prefix or the full SHA the formal review named"
    assert integrate(repo, "topic", first_id[:4], "--json") == 1
    matches = json.loads(capsys.readouterr().out)["refusal"]["evidence"]["matches"]
    assert {first_id, second_id} <= set(matches) and len(shown) == len(matches)
    assert main_tip(repo) == before


@pytest.mark.integration
def test_an_uppercase_reviewed_sha_is_lowered(repo: Path) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip.upper()) == 0
    assert main_tip(repo) == tip


def test_linked_worktree_is_refused(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    wt = tmp_path / "wt"
    run_git(repo, "worktree", "add", "-q", str(wt), "-b", "side", "main")
    register(wt)
    before = main_tip(repo)
    assert integrate(repo, "topic", tip) == 2
    assert "linked worktree" in capsys.readouterr().err
    assert main_tip(repo) == before


def test_subdirectory_is_refused(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    (repo / "sub").mkdir()
    register(repo / "sub", workspace=repo.parent)
    assert integrate(repo, "topic", tip) == 1
    err = capsys.readouterr().err
    assert err.startswith("STOP NOT_A_REPOSITORY: ") and "top of the checkout" in err


def test_main_moved_after_preflight_stops(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    real = gi.merge_preflight
    moved = []

    def preflight_then_advance(*args):
        report = real(*args)
        moved.append(commit(repo, "c.txt", "c\n"))
        return report

    monkeypatch.setattr(gi, "merge_preflight", preflight_then_advance)
    assert integrate(repo, "topic", tip) == 1
    assert "moved after preflight" in capsys.readouterr().err
    assert main_tip(repo) == moved[0]


def test_crash_after_main_update_is_reconciled_without_reset(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    real_git = gi.git
    crashed = []

    def merge_then_crash(repo_arg, *args, **kwargs):
        result = real_git(repo_arg, *args, **kwargs)
        if args[:2] == ("merge", "--ff-only"):
            crashed.append(args[2])
            raise SystemExit(77)
        return result

    monkeypatch.setattr(gi, "git", merge_then_crash)
    with pytest.raises(SystemExit, match="77"):
        integrate(repo, "topic", tip)
    assert main_tip(repo) == tip
    assert run_git(repo, "rev-parse", "HEAD") == tip
    assert run_git(repo, "status", "--porcelain") == ""
    refs = run_git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/atc/integration-candidates")
    assert f"refs/atc/integration-candidates/{tip} {tip}" in refs

    monkeypatch.setattr(gi, "git", real_git)
    assert integrate(repo, "topic", tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["verdict"] == "RECOVERED"
    assert data["recovery_status"] == "CONSISTENT"
    assert data["main_after"] == tip
    assert main_tip(repo) == tip
    assert run_git(repo, "status", "--porcelain") == ""
    assert run_git(repo, "for-each-ref", "--format=%(refname)", "refs/atc/integration-candidates") == ""
    recovery = json.loads((repo / ".git" / "atc" / "integrations.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert (recovery["candidate_sha"], recovery["main_before"], "commits" in recovery) == (
        tip, run_git(repo, "rev-parse", f"{tip}~1"), True)



def test_recovery_ref_from_other_request_does_not_short_circuit_integration(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    first_tip = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    real_git = gi.git

    def merge_then_crash(repo_arg, *args, **kwargs):
        result = real_git(repo_arg, *args, **kwargs)
        if args[:2] == ("merge", "--ff-only"):
            raise SystemExit(77)
        return result

    monkeypatch.setattr(gi, "git", merge_then_crash)
    with pytest.raises(SystemExit, match="77"):
        integrate(repo, "topic-one", first_tip)
    monkeypatch.setattr(gi, "git", real_git)
    assert main_tip(repo) == first_tip

    # A different reviewed request must not inherit the first request's
    # RECOVERED success. Its candidate is based on the now-advanced main.
    run_git(repo, "switch", "-q", "-c", "topic-two", "main")
    (repo / ".atc" / "tasks").mkdir(parents=True, exist_ok=True)
    (repo / ".atc" / "tasks" / f"{task_id('topic-two')}.yaml").write_text(task_record("topic-two"), encoding="utf-8")
    run_git(repo, "add", ".atc/tasks")
    run_git(repo, "commit", "-q", "-m", "record topic-two")
    second_tip = commit(repo, "b.txt", "second\n")
    run_git(repo, "switch", "-q", "main")
    assert integrate(repo, "topic-two", second_tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["verdict"] == "FF"
    assert data["reviewed_sha"] == second_tip
    assert data["main_after"] == second_tip
    assert data["recovered_candidates"][0]["candidate_sha"] == first_tip
    assert main_tip(repo) == second_tip


def test_stale_candidate_ref_is_reported_without_automatic_deletion(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stale_sha = main_tip(repo)
    commit(repo, "main-only.txt", "advance main beyond stale candidate\n")
    stale_ref = f"refs/atc/integration-candidates/{stale_sha}"
    run_git(repo, "update-ref", stale_ref, stale_sha)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["main_after"] == tip
    assert data["stale_candidate_refs"] == [{"candidate_ref": stale_ref, "candidate_sha": stale_sha}]
    assert run_git(repo, "rev-parse", stale_ref) == stale_sha

def test_untracked_file_does_not_make_checkout_dirty_for_integration(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    (repo / "local-notes.txt").write_text("keep me\n", encoding="utf-8")
    assert integrate(repo, "topic", tip) == 0
    assert main_tip(repo) == tip
    assert (repo / "local-notes.txt").read_text(encoding="utf-8") == "keep me\n"
    assert "integration checkout became dirty" not in capsys.readouterr().err


def test_verifier_timeout_is_reported_and_main_stays_unchanged(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    declare_verifier(repo, json.dumps([sys.executable, "-c", "import time; time.sleep(2)"]), timeout="1")
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    assert integrate(repo, "topic", tip) == 3
    err = capsys.readouterr().err
    assert "candidate verification timed out" in err and "test budget exceeded" in err
    assert main_tip(repo) == before


def test_missing_verifier_is_reported_without_traceback(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    declare_verifier(repo, json.dumps(["atc-verifier-command-that-does-not-exist"]))
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    assert integrate(repo, "topic", tip) == 2
    error = capsys.readouterr().err
    assert refusal(error)[0] == "ERROR VERIFIER_NOT_FOUND the verifier executable atc-verifier-command-that-does-not-exist is not on PATH"
    assert refusal(error)[1].startswith("hint: install atc-verifier-command-that-does-not-exist or correct the argv file")
    assert "Traceback" not in error
    assert main_tip(repo) == before
    assert run_git(repo, "worktree", "list").count("\n") == 0


SLEEPER = """import os, sys, time
lock = open(sys.argv[1], "r+b")
if os.name == "nt":
    import msvcrt
    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl
    fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
open(sys.argv[2], "w").close()
time.sleep(60)
"""


def descendant_alive(lock_file: Path) -> bool:
    """Whether the sleeper still holds its lock on ``lock_file``: the lock ends with the process, and unlike its
    PID, which a loaded host hands to a new process within seconds, it names that one process only."""
    with lock_file.open("r+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.lockf(handle, fcntl.LOCK_UN)
        except OSError:
            return True
    return False


def descendant_verifier(sleeper: Path, *, reparent: bool, wrapper_exits: bool) -> str:
    """A verifier whose deepest descendant locks ``sleeper``, then creates ``<sleeper>.ready`` and sleeps.

    reparent: an intermediate process starts the sleeper and exits, so the
    sleeper's parent pid no longer names a live process.
    wrapper_exits: the verifier itself returns 0 right away instead of sleeping.
    """
    sleeper.write_bytes(b"0")
    ready = ready_file(sleeper)
    spawn_sleeper = f"subprocess.Popen([sys.executable,'-c',{SLEEPER!r},{str(sleeper)!r},{str(ready)!r}])"
    if reparent:
        middle = f"import subprocess,sys; {spawn_sleeper}"
        spawn = f"subprocess.run([sys.executable,'-c',{middle!r}])"
    else:
        spawn = spawn_sleeper
    # The verifier only ends after the sleeper holds its lock, so the test
    # observes a descendant that was alive when the verifier returned.
    wait_for_sleeper = f"\nwhile not os.path.exists({str(ready)!r}): time.sleep(0.05)\n"
    tail = "" if wrapper_exits else "time.sleep(60)"
    return json.dumps([sys.executable, "-c", f"import os,subprocess,sys,time; {spawn}{wait_for_sleeper}{tail}"])


def ready_file(sleeper: Path) -> Path:
    return sleeper.with_name(sleeper.name + ".ready")


def wait_until(condition, what: str) -> None:
    """Poll ``condition`` until it holds; ``SETTLE`` seconds is the ceiling on a loaded host, not a timing."""
    deadline = time.monotonic() + SETTLE
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(0.05)


def assert_descendant_ends(sleeper: Path) -> None:
    assert ready_file(sleeper).exists(), "the sleeper never started"
    wait_until(lambda: not descendant_alive(sleeper), "verifier descendant survived")


@pytest.mark.parametrize("reparent", [False, True], ids=["direct-child", "reparented"])
def test_verifier_timeout_kills_descendant_processes(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, reparent: bool
) -> None:
    sleeper = tmp_path / "sleeper.lock"
    declare_verifier(repo, descendant_verifier(sleeper, reparent=reparent, wrapper_exits=False), timeout="1")
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    terminate, killed = verifier_run._ProcessTree.terminate, []

    def once_the_sleeper_runs(tree, process) -> None:
        wait_until(ready_file(sleeper).exists, "the sleeper never started")
        killed.append(time.monotonic())
        terminate(tree, process)

    monkeypatch.setattr(verifier_run._ProcessTree, "terminate", once_the_sleeper_runs)
    assert integrate(repo, "topic", tip) == 3
    elapsed = time.monotonic() - killed[0]
    assert "candidate verification timed out" in capsys.readouterr().err
    assert elapsed < 20, f"timeout was not enforced while a descendant held the verifier open ({elapsed:.1f}s)"
    assert main_tip(repo) == before
    assert_descendant_ends(sleeper)


def test_verifier_descendants_end_when_verifier_returns(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sleeper = tmp_path / "sleeper.lock"
    declare_verifier(repo, descendant_verifier(sleeper, reparent=True, wrapper_exits=True))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip) == 0
    assert main_tip(repo) == tip
    assert_descendant_ends(sleeper)
    assert "candidate worktree retained" not in capsys.readouterr().err


SEEN_BY_THE_VERIFIER = (
    "import json, os, sys, tempfile; "
    "print(json.dumps({'cwd': os.getcwd(), 'report': os.environ['ATC_VERIFICATION_REPORT'], "
    "'tmp': os.environ.get('ATC_TMP'), 'temp': tempfile.gettempdir()})); sys.exit(1)"
)


def verifier_view(repo: Path, capsys: pytest.CaptureFixture[str]) -> dict:
    """What a verifier that prints its locations and refuses saw of an integration of a new topic."""
    declare_verifier(repo, json.dumps([sys.executable, "-c", SEEN_BY_THE_VERIFIER]))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate_with(repo, "topic", tip) == 3
    err = capsys.readouterr().err
    return json.loads(next(line.strip() for line in err.splitlines() if line.strip().startswith('{"cwd"')))


@pytest.mark.integration
def test_the_candidate_and_its_report_lie_in_candidates_under_a_twelve_digit_id(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    seen = verifier_view(repo, capsys)
    tree, report = Path(seen["cwd"]), Path(seen["report"])
    assert tree.parent == atc_tmp / "candidates" and re.fullmatch(r"[0-9a-f]{12}", tree.name)
    assert report == tree.with_name(tree.name + ".report.json")
    assert seen["tmp"] == str(atc_tmp) and Path(seen["temp"]) == atc_tmp / "systmp"
    assert list((atc_tmp / "candidates").iterdir()) == [tree.with_name(tree.name + ".verify.log")]


@pytest.mark.integration
def test_the_candidate_path_keeps_the_bound_at_the_longest_root(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    room = locations.TMP_NAME_BOUND - len(str(atc_tmp)) - 1
    if room < 1:
        pytest.skip(f"the home directory leaves {atc_tmp} no room below the bound")
    longest = atc_tmp / ("r" * room)
    longest.mkdir()
    monkeypatch.setenv("ATC_TMP", str(longest))
    assert len(str(longest)) == locations.TMP_NAME_BOUND
    tree = Path(verifier_view(repo, capsys)["cwd"])
    assert len(str(tree)) == CANDIDATE_PATH_BOUND
    assert not tree.exists()


@pytest.mark.integration
def test_the_verifier_output_is_captured_under_systmp(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = []
    temporary_file = verifier_run.tempfile.TemporaryFile

    def recording(*args, **kwargs):
        created.append(kwargs.get("dir"))
        return temporary_file(*args, **kwargs)
    monkeypatch.setattr(verifier_run.tempfile, "TemporaryFile", recording)
    verifier_view(repo, capsys)
    # stdout goes to the log beside the candidate as it runs; stderr to a temporary file.
    assert created == [atc_tmp / "systmp"]


@pytest.mark.integration
def test_under_ci_the_candidate_keeps_candidates_below_the_platform_directory(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    platform_directory = atc_tmp / "platform"
    platform_directory.mkdir()
    monkeypatch.setenv("CI", "1")
    monkeypatch.delenv("ATC_TMP")
    monkeypatch.setattr(gi.locations.tempfile, "tempdir", str(platform_directory))
    assert Path(verifier_view(repo, capsys)["cwd"]).parent == platform_directory / "candidates"


@pytest.mark.integration
@pytest.mark.parametrize("value", ["relative", "file"])
def test_an_unsuitable_root_exits_nine_before_anything_is_created(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, value: str,
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    if value == "file":
        (atc_tmp / "file").write_text("x", encoding="utf-8")
        value = str(atc_tmp / "file")
    monkeypatch.setenv("ATC_TMP", value)
    before = sorted(atc_tmp.iterdir())
    assert integrate(repo, "topic", tip) == 9
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP " + locations.UNSUITABLE) and after == "hint: set ATC_TMP as the line above says"
    assert sorted(atc_tmp.iterdir()) == before and main_tip(repo) != tip


@pytest.mark.integration
def test_a_candidates_directory_that_cannot_be_created_exits_nine(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    mkdir = Path.mkdir

    def refusing(self: Path, *args, **kwargs) -> None:
        if self == atc_tmp / "candidates":
            raise PermissionError("simulated")
        mkdir(self, *args, **kwargs)
    monkeypatch.setattr(Path, "mkdir", refusing)
    assert integrate(repo, "topic", tip) == 9
    assert refusal(capsys.readouterr().err)[0].startswith("STOP " + locations.UNSUITABLE + ": cannot be created")


@pytest.mark.integration
def test_a_linked_candidates_directory_exits_nine(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    target = tmp_path / "elsewhere"
    target.mkdir()
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(atc_tmp / "candidates"), str(target)], check=True, capture_output=True)
    else:
        (atc_tmp / "candidates").symlink_to(target, target_is_directory=True)
    assert integrate(repo, "topic", tip) == 9
    assert refusal(capsys.readouterr().err)[0].startswith("STOP " + locations.UNSUITABLE) and list(target.iterdir()) == []


def test_text_mode_warns_when_candidate_worktree_is_retained(
    repo: Path, atc_tmp: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    real_git = integration_candidate.git

    def refuse_worktree_remove(repo_arg, *args, **kwargs):
        if args[:2] == ("worktree", "remove"):
            return subprocess.CompletedProcess(args, 1, "", "simulated: directory in use")
        return real_git(repo_arg, *args, **kwargs)

    monkeypatch.setattr(integration_candidate, "git", refuse_worktree_remove)
    assert integrate(repo, "topic", tip) == 0
    captured = capsys.readouterr()
    assert main_tip(repo) == tip
    assert "WARNING candidate worktree retained at" in captured.err
    assert "simulated: directory in use" in captured.err
    assert str(atc_tmp / "candidates") in captured.err


@pytest.mark.skipif(sys.platform != "win32", reason="the Job Object fallback exists only on Windows")
def test_job_object_fallback_is_reported(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(verifier_run, "_create_kill_on_close_job", lambda: None)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["verdict"] == "FF"
    assert "not isolated by a Job Object (job creation failed)" in data["verification_warning"]

    tip2 = topic(repo, {"b.txt": "b2\n"}, branch="topic2")
    assert integrate(repo, "topic2", tip2) == 0
    assert "WARNING verifier process tree is not isolated by a Job Object" in capsys.readouterr().err


@pytest.mark.integration
def test_declared_argv_file_with_bom_is_accepted(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # PowerShell 5.1's Set-Content -Encoding utf8 and Out-File write a BOM.
    (repo / "verify.json").write_bytes(b"\xef\xbb\xbf" + verify_command().encode("utf-8"))
    run_git(repo, "add", "--", "verify.json")
    run_git(repo, "commit", "-q", "-m", "argv with a BOM")
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip) == 0
    assert main_tip(repo) == tip


@pytest.mark.integration
def test_empty_declared_argv_file_is_refused(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, "\n")
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    assert integrate(repo, "topic", tip) == 2
    first, _ = refusal(capsys.readouterr().err)
    assert first.startswith("ERROR VERIFIER_ARGV_INVALID AGENTS.md declares the verifier argv file verify.json")
    assert main_tip(repo) == before


@pytest.mark.integration
def test_a_declared_argv_file_main_does_not_hold_names_the_file_to_commit(
        repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_git(repo, "rm", "-q", "verify.json")
    run_git(repo, "commit", "-q", "-m", "no argv file")
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip) == 2
    first, hint = refusal(capsys.readouterr().err)
    assert first.startswith("ERROR VERIFIER_ARGV_INVALID ") and "holds no verify.json" in first
    assert hint == "hint: commit verify.json on main, or correct the path in AGENTS.md"


@pytest.mark.integration
def test_malformed_declared_argv_is_refused_before_any_candidate_work(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # PowerShell 5.1 hands a native command '[python,-c,pass]' for '["python","-c","pass"]'.
    declare_verifier(repo, "[python,-c,pass]")
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    assert integrate(repo, "topic", tip) == 2
    assert "must be a JSON array" in capsys.readouterr().err
    assert main_tip(repo) == before
    assert run_git(repo, "worktree", "list").count("\n") == 0


def test_other_request_keeps_recovery_ref_while_checkout_needs_reconciliation(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    first_tip = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    second_tip = topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    real_git = gi.git

    def dirty_after_ff(repo_arg, *args, **kwargs):
        result = real_git(repo_arg, *args, **kwargs)
        if args[:2] == ("merge", "--ff-only"):
            (repo / "a.txt").write_text("unexpected checkout mutation\n", encoding="utf-8")
        return result

    monkeypatch.setattr(gi, "git", dirty_after_ff)
    assert integrate(repo, "topic-one", first_tip, "--json") == 3
    monkeypatch.setattr(gi, "git", real_git)
    recovery_ref = json.loads(capsys.readouterr().out)["candidate_ref"]
    assert run_git(repo, "for-each-ref", "--format=%(refname)", "refs/atc/integration-candidates") == recovery_ref

    assert integrate(repo, "topic-two", second_tip) == 1
    captured = capsys.readouterr()
    assert refusal(captured.err)[0].startswith("STOP CHECKOUT_DIRTY: ")
    assert "main_retains_commit_ref_retained_checkout_inconsistent" in captured.err
    assert run_git(repo, "for-each-ref", "--format=%(refname)", "refs/atc/integration-candidates") == recovery_ref
    assert main_tip(repo) == first_tip


def test_candidate_verification_failure_leaves_main_unchanged(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, json.dumps([sys.executable, "-c", "import sys; print('verifier diagnostic: 3 failed', file=sys.stderr); raise SystemExit(9)"]))
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    assert integrate(repo, "topic", tip) == 3
    error = capsys.readouterr().err
    assert "candidate verification failed" in error
    assert "(exit 9): verifier diagnostic: 3 failed" in error
    assert main_tip(repo) == before
    assert run_git(repo, "rev-parse", "HEAD") == before
    assert run_git(repo, "status", "--porcelain") == ""
    refs = run_git(repo, "for-each-ref", "--format=%(refname)", "refs/atc/integration-candidates")
    assert refs == ""



def test_post_integration_checkout_change_keeps_recovery_ref(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    real_git = gi.git

    def dirty_after_ff(repo_arg, *args, **kwargs):
        result = real_git(repo_arg, *args, **kwargs)
        if args[:2] == ("merge", "--ff-only"):
            (repo / "a.txt").write_text("unexpected checkout mutation\n", encoding="utf-8")
        return result

    monkeypatch.setattr(gi, "git", dirty_after_ff)
    assert integrate(repo, "topic", tip, "--json") == 3
    data = json.loads(capsys.readouterr().out)
    assert data["recovery_required"] is True
    assert (data["refusal"]["verdict"], data["refusal"]["reason"]) == ("PARTIAL", "RECOVERY_REQUIRED")
    assert data["main_after"] == tip
    assert data["candidate_ref"] == f"refs/atc/integration-candidates/{tip}"
    assert run_git(repo, "for-each-ref", "--format=%(refname)", "refs/atc/integration-candidates") == data["candidate_ref"]
    monkeypatch.setattr(gi, "git", real_git)



CANDIDATES = "refs/atc/integration-candidates"


@pytest.mark.integration
@pytest.mark.parametrize(("refused", "code", "line", "kept"), [
    (("merge", "--ff-only"), 3,
     "STOP REF_DRIFT: checkout-aware fast-forward rejected candidate; main was not reset: simulated", True),
    (("update-ref", CANDIDATES), 2,
     "ERROR CANDIDATE_REF_FAILED could not retain candidate recovery ref: simulated", False),
], ids=["fast-forward", "recovery-ref"])
def test_a_refused_update_of_main_leaves_main_and_says_why(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    refused: tuple[str, str], code: int, line: str, kept: bool,
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    real_git = gi.git

    def refusing(repo_arg, *args, **kwargs):
        if args[0] == refused[0] and args[1].startswith(refused[1]):
            return subprocess.CompletedProcess(args, 1, "", "simulated")
        return real_git(repo_arg, *args, **kwargs)

    monkeypatch.setattr(gi, "git", refusing)
    assert integrate(repo, "topic", tip) == code
    assert refusal(capsys.readouterr().err)[0] == line
    assert main_tip(repo) == before and run_git(repo, "status", "--porcelain") == ""
    assert (run_git(repo, "for-each-ref", "--format=%(refname)", CANDIDATES) == f"{CANDIDATES}/{tip}") is kept
    assert not (repo / ".git" / "atc" / "integrations.jsonl").exists()


@pytest.mark.integration
def test_a_fast_forward_that_moves_another_branch_requires_recovery_and_is_not_recorded(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    real_git = gi.git

    def switch_before_ff(repo_arg, *args, **kwargs):
        if args[:2] == ("merge", "--ff-only"):
            real_git(repo, "switch", "-q", "-c", "other")
        return real_git(repo_arg, *args, **kwargs)

    monkeypatch.setattr(gi, "git", switch_before_ff)
    assert integrate(repo, "topic", tip, "--json") == 3
    data = json.loads(capsys.readouterr().out)
    assert (data["refusal"]["reason"], data["recovery_required"]) == ("RECOVERY_REQUIRED", True)
    assert data["main_after"] == main_tip(repo) == before
    assert run_git(repo, "rev-parse", "HEAD", "other").split() == [tip, tip]
    assert run_git(repo, "for-each-ref", "--format=%(refname)", CANDIDATES) == f"{CANDIDATES}/{tip}"
    assert not (repo / ".git" / "atc" / "integrations.jsonl").exists()


def test_no_ff_parents_mismatch_fails_verification(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    publish(repo, "topic")
    commit(repo, "c.txt", "c\n")
    real = integration_candidate.git
    moved = []

    def advance_before_merge(repo_arg, *args, **kwargs):
        if args[:2] == ("merge", "--no-ff"):
            moved.append(commit(repo, "d.txt", "d\n"))
        return real(repo_arg, *args, **kwargs)

    monkeypatch.setattr(integration_candidate, "git", advance_before_merge)
    assert integrate(repo, "topic", tip) == 3
    assert "main drifted after candidate verification" in capsys.readouterr().err
    assert main_tip(repo) == moved[0]
    assert run_git(repo, "status", "--porcelain") == ""


def test_failed_merge_is_aborted(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "topic\n"})
    before = commit(repo, "a.txt", "main\n")
    real = gi.merge_preflight

    def claims_compatible(*args):
        report = real(*args)
        report.verdict, report.reason = "NO_FF", "COMPATIBLE"
        return report

    monkeypatch.setattr(gi, "merge_preflight", claims_compatible)
    assert integrate(repo, "topic", tip) == 2
    assert "ERROR CANDIDATE_MERGE_FAILED candidate merge failed" in capsys.readouterr().err
    assert main_tip(repo) == before
    assert run_git(repo, "status", "--porcelain") == ""


def test_json_fields(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    json_fields.held("integrate, integrated or RECOVERED", data)
    assert data.pop("verification_seconds") >= 0
    assert Path(data.pop("integration_record")) == repo / ".git" / "atc" / "integrations.jsonl"
    assert [w for w in data.pop("warnings") if "atc tool checkout" not in w] == []
    assert data.pop("push") == {"main": "main", "main_tip": tip, "origin_main_tip": None, "commits": []}
    assert data.pop("hint") == "atc task close ATC-0001"
    expected = {
        "command": "integrate", "check": False, "project": "repo", "task_id": "ATC-0001",
        "task_ids": ["ATC-0001"], "authority": {"kind": "owner_words", "quote": OWNER}, "records_only": False, "verdict": "FF", "reason": "FAST_FORWARD", "main_before": before,
        "main_after": tip, "reviewed_sha": tip, "topic_tip": tip, "candidate_sha": tip,
        "first_parent": None, "second_parent": None, "message": None, "verification": "PASS",
        "evidence_record": None, "evidence_reason": "NO_REPORT", "candidate_ref": None, "verification_reuse": "NO_RECORD",
        "ledger_backfill": {"added": 0, "unresolvable": 0},
    }
    assert {key: data.get(key, "absent") for key in expected} == expected

    second = topic(repo, {"b.txt": "b2\n"}, branch="next")
    publish(repo, "main", "next")
    base = commit(repo, "c.txt", "c\n")
    assert integrate(repo, "next", second, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    json_fields.held("integrate, integrated or RECOVERED", data)
    assert (data["verdict"], data["reason"], data["main_before"]) == ("NO_FF", "COMPATIBLE", base)
    assert (data["main_after"], data["candidate_sha"], data["first_parent"], data["second_parent"]) == (main_tip(repo), main_tip(repo), base, second)
    assert data["verification"] == "PASS"
    assert data["message"] == "merge(next): integrate reviewed changes"
    approved = {entry["commit"]: entry["push_approval"] for entry in data["push"]["commits"]}
    assert approved == {base: False, second: True, main_tip(repo): True}


def test_json_stop_carries_preflight(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = stop_conflict(repo)
    before = main_tip(repo)
    assert integrate(repo, "topic", tip, "--json") == 1
    data = json.loads(capsys.readouterr().out)
    assert (data["verdict"], data["reason"], data["main_before"], data["main_after"]) == ("STOP", "CONFLICT", before, before)
    assert data["preflight"]["evidence"]["conflict_files"] == ["a.txt"]
    assert data["check"] is False and data["refusal"] == {
        key: data["preflight"][key] for key in ("verdict", "reason", "detail", "hint")}
    assert data["refusal"]["verdict"] == "STOP" and data["refusal"]["hint"]


@pytest.mark.unit
def test_a_refusal_names_its_exit_code() -> None:
    found = [integration_stop.Refused("REF_DRIFT", "d", code) for code in (1, 2, 3)]
    assert [one.as_dict()["verdict"] for one in found] == ["STOP", "ERROR", "PARTIAL"]
    assert [one.lines()[0].split()[0] for one in found] == ["STOP", "ERROR", "STOP"]


@pytest.mark.integration
def test_a_stop_after_the_preflight_prints_the_refusals_verdict(repo: Path,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, json.dumps([sys.executable, "-c", "raise SystemExit(1)"]))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert atc_cli.main(["--root", str(repo.parent), "integrate", "ATC-0001", "--sha", tip, "--json"]) == 3
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert (data["verdict"], data["exit_code"], data["refusal"]["verdict"]) == ("PARTIAL", 3, "PARTIAL")
    assert (data["reason"], data["check"], data["candidate_sha"]) == ("FAST_FORWARD", False, tip)
    assert refusal(captured.err)[0].startswith("STOP VERIFICATION_FAILED: ")


REPORT = {
    "schema": "atc-verification-report/3",
    "selector": {"name": "atc-testkit", "version": "0.6.0"},
    "selection": {"full": False, "paths": ["packages/a/tests"]},
    "stages": [{"name": "parallel", "marker": "not slow", "ignore": []}],
    "dependency_inputs": {"uv.lock": "0" * 64},
    "time_slack": 1.0,
    "inputs": None,
    "python": "3.13.14",
}


def report_command(text: str | None, *, fail: bool = False) -> str:
    """A verifier that writes ``text`` as its report, outside the candidate."""
    script = (
        "import os,pathlib,sys; "
        "report=pathlib.Path(os.environ['ATC_VERIFICATION_REPORT']).resolve(); "
        "assert not report.is_relative_to(pathlib.Path(os.environ['ATC_CANDIDATE_DIR']).resolve()); "
        f"text={text!r}; "
        "text is None or report.write_text(text, encoding='utf-8'); "
        f"sys.exit({int(fail)})"
    )
    return json.dumps([sys.executable, "-c", script])


def integrate_with(repo: Path, branch: str, reviewed: str, *extra: str) -> int:
    """Integrate with the verifier main declares; callers declare a report command before topic branches."""
    return integrate(repo, branch, reviewed, *extra)


def evidence_dir(repo: Path) -> Path:
    return repo / ".git" / "atc" / "verification-evidence"


def records(repo: Path) -> list[str]:
    """The records the pre-push gate reads; `atc verify` records live in a subdirectory no gate reads."""
    return sorted(path.name for path in evidence_dir(repo).glob("*.json")) if evidence_dir(repo).is_dir() else []


def leftover_reports() -> list[Path]:
    return list((Path(os.environ["ATC_TMP"]) / "candidates").rglob("*.report.json"))


def test_valid_report_writes_evidence_record(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import platform

    command = report_command(json.dumps(REPORT))
    declare_verifier(repo, command)
    before = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate_with(repo, "topic", tip) == 0
    path = evidence_dir(repo) / f"{tip}.json"
    line = capsys.readouterr().out.strip()
    assert line.startswith(f"FF repo main {before[:12]} -> {tip[:12]} task=")
    assert records(repo) == [f"{tip}.json"]
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record.pop("duration_seconds") >= 0
    assert record.pop("verified_at").endswith("+00:00")
    assert record == {
        "schema": "atc-verification-evidence/3", "candidate_sha": tip,
        "tree": run_git(repo, "rev-parse", f"{tip}^{{tree}}"), "clean": True,
        "expected_main": before, "reviewed": tip, "verdict": "FF",
        "task": "ATC-0001", "tasks": ["ATC-0001"],
        "authority": {"kind": "owner_words", "quote": OWNER}, "verify_argv": json.loads(command),
        "platform": {"system": sys.platform, "machine": platform.machine()},
        "report": REPORT,
    }
    assert leftover_reports() == []
    assert run_git(repo, "status", "--porcelain") == ""


@pytest.mark.integration
@pytest.mark.parametrize("version", ["1", "2", "4"])
def test_a_report_of_another_schema_integrates_with_a_warning_and_no_record(
        repo: Path, capsys: pytest.CaptureFixture[str], version: str) -> None:
    schema = f"atc-verification-report/{version}"
    declare_verifier(repo, report_command(json.dumps({**REPORT, "schema": schema})))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate_with(repo, "topic", tip, "--json") == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert (data["verification"], data["evidence_record"], data["evidence_reason"]) == (
        "PASS", None, "REPORT_SCHEMA_UNSUPPORTED")
    assert data["verification_warning"] == integration_evidence.SCHEMA_WARNING
    assert main_tip(repo) == tip and records(repo) == []


@pytest.mark.integration
@pytest.mark.skipif(sys.platform != "win32", reason="the Job Object fallback exists only on Windows")
def test_the_schema_warning_joins_the_isolation_warning(
        repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(verifier_run, "_create_kill_on_close_job", lambda: None)
    declare_verifier(repo, report_command(json.dumps({**REPORT, "schema": "atc-verification-report/2"})))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate_with(repo, "topic", tip, "--json") == 0
    warning = json.loads(capsys.readouterr().out)["verification_warning"]
    assert "not isolated by a Job Object" in warning and warning.endswith(f"; {integration_evidence.SCHEMA_WARNING}")


@pytest.mark.integration
def test_the_candidate_run_warns_of_a_report_of_another_schema_and_writes_no_record(
        repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, report_command(json.dumps({**REPORT, "schema": "atc-verification-report/2"})))
    base = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, "topic", tip) == 0
    assert f"WARNING {integration_evidence.SCHEMA_WARNING}" in capsys.readouterr().err
    assert not integration_evidence.candidate_record_path(repo, "FF", base, tip).exists()


def test_no_ff_record_names_the_merge_commit_only(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, report_command(json.dumps(REPORT)))
    tip = topic(repo, {"a.txt": "a2\n"})
    publish(repo, "topic")
    base = commit(repo, "c.txt", "c\n")
    assert integrate_with(repo, "topic", tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    merged = main_tip(repo)
    assert merged not in (tip, base)
    assert records(repo) == [f"{merged}.json"]
    assert Path(data["evidence_record"]).resolve() == (evidence_dir(repo) / f"{merged}.json").resolve()
    assert data["evidence_reason"] is None
    record = json.loads((evidence_dir(repo) / f"{merged}.json").read_text(encoding="utf-8"))
    assert (record["candidate_sha"], record["verdict"], record["expected_main"], record["reviewed"]) == (
        merged, "NO_FF", base, tip)
    assert record["tree"] == run_git(repo, "rev-parse", f"{merged}^{{tree}}")
    assert record["tree"] != run_git(repo, "rev-parse", f"{tip}^{{tree}}")


def test_verifier_without_report_integrates_and_writes_no_record(
    repo: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    declare_verifier(repo, report_command(None))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate_with(repo, "topic", tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["verification"], data["evidence_record"], data["evidence_reason"]) == ("PASS", None, "NO_REPORT")
    assert main_tip(repo) == tip
    assert records(repo) == []


@pytest.mark.parametrize("text", [
    "not json",
    json.dumps(REPORT)[:40],
    json.dumps([REPORT]),
    json.dumps({key: value for key, value in REPORT.items() if key != "schema"}),
    json.dumps({**REPORT, "schema": 3}),
    json.dumps({**REPORT, "inputs": {"digest": "d"}}),
    json.dumps({key: value for key, value in REPORT.items() if key != "time_slack"}),
    json.dumps({**REPORT, "time_slack": True}),
    json.dumps({key: value for key, value in REPORT.items() if key != "selection"}),
    json.dumps({**REPORT, "selection": {"full": "yes", "paths": []}}),
    json.dumps({**REPORT, "selection": {"full": True, "paths": [1]}}),
    json.dumps({**REPORT, "selector": {"name": "atc-testkit"}}),
    json.dumps({**REPORT, "stages": [{"name": "parallel", "marker": "not slow"}]}),
    json.dumps({**REPORT, "dependency_inputs": {"uv.lock": None}}),
    "",
], ids=["not-json", "truncated", "not-object", "no-schema", "schema-type", "inputs-shape", "no-slack", "slack-type", "no-selection", "full-type", "paths-type",
        "selector", "stage-ignore", "input-digest", "empty"])
def test_invalid_report_integrates_and_writes_no_record(
    repo: Path, capsys: pytest.CaptureFixture[str], text: str,
) -> None:
    declare_verifier(repo, report_command(text))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate_with(repo, "topic", tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["verification"], data["evidence_record"], data["evidence_reason"]) == ("PASS", None, "INVALID_REPORT")
    assert main_tip(repo) == tip
    assert records(repo) == []


def test_failed_verification_writes_no_record(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, report_command(json.dumps(REPORT), fail=True))
    before = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate_with(repo, "topic", tip, "--json") == 3
    data = json.loads(capsys.readouterr().out)
    assert (data["verification"], data["evidence_record"], data["evidence_reason"]) == ("FAIL", None, None)
    assert data["candidate_sha"] == tip
    assert main_tip(repo) == before
    assert records(repo) == []
    assert leftover_reports() == []
    failed_path = integration_evidence.candidate_record_path(repo, "FF", before, tip)
    assert failed_path.is_file()
    failed = json.loads(failed_path.read_text(encoding="utf-8"))
    assert (failed["result"], failed["clean"], failed["report"]) == ("FAIL", False, None)


def test_record_write_failure_keeps_the_integration(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(*_args):
        raise OSError("read-only")
    monkeypatch.setattr(gi, "write_evidence", refuse)
    declare_verifier(repo, report_command(json.dumps(REPORT)))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate_with(repo, "topic", tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["verification"], data["evidence_record"], data["evidence_reason"]) == ("PASS", None, "WRITE_FAILED")
    assert main_tip(repo) == tip


def test_expired_records_are_removed_after_a_write(repo: Path) -> None:
    directory = evidence_dir(repo)
    directory.mkdir(parents=True)
    expired, recent, foreign = directory / ("1" * 40 + ".json"), directory / ("2" * 40 + ".json"), directory / "notes.txt"
    day = 24 * 3600
    for path, age in ((expired, 15 * day), (recent, 13 * day), (foreign, 15 * day)):
        path.write_text("{}", encoding="utf-8")
        os.utime(path, (time.time() - age,) * 2)
    declare_verifier(repo, report_command(json.dumps(REPORT)))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate_with(repo, "topic", tip) == 0
    assert records(repo) == sorted([recent.name, f"{tip}.json"]) and foreign.is_file()


# Declarations, refusal forms and target inference (`shared/governance/GIT_WORKFLOW.md` § Integrate, § Integration verifier source with § Authority reference, and § Command results).


def task_at(repo: Path, reviewed: str) -> str:
    """The ID of the record of the branch that points at ``reviewed``, else the first record the tree holds."""
    for branch in run_git(repo, "for-each-ref", "--points-at", reviewed, "--format=%(refname:short)",
                          "refs/heads/").splitlines():
        if branch in TASK_IDS:
            return TASK_IDS[branch]
    names = run_git(repo, "ls-tree", "--name-only", reviewed, ".atc/tasks/").splitlines()
    return Path(names[0]).stem if names else "ATC-0001"  # no record: `integrate` stops TASK_NOT_FOUND


def run(repo: Path, reviewed: str, *extra: str, root: Path | None = None) -> int:
    """`atc integrate ID --sha reviewed` in the workspace beside ``repo``; ID is the reviewed tree's record."""
    return gi.main([task_at(repo, reviewed), "--sha", reviewed, *extra], root=root or repo.parent)


def stderr_lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().err.splitlines()


def verify_start(lines: list[str]) -> str:
    """What the `verify` step's `START` line names: the candidate, the evidence, the timeout and the log."""
    return next(line.split(" START ", 1)[1] for line in lines if line.startswith("STEP verify ") and " START " in line)


STEP_LINE = re.compile(r"STEP (?P<step>\S+) repo \d+\.\ds (?P<result>.+)")


@pytest.mark.integration
def test_each_step_has_a_line_and_verify_names_its_log_as_it_starts(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """docs/WORKFLOW.md § 5. The Owner integrates: a line as each step ends, the log when verify starts."""
    before = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip, "--json") == 0
    lines = stderr_lines(capsys)
    steps = [(match["step"], match["result"]) for match in map(STEP_LINE.fullmatch, lines) if match]
    log = verify_start(lines).split(" log ", 1)[1]
    assert steps == [("fetch", "none"), ("preflight", "FF reuse NO_RECORD"), ("candidate", f"OK {tip}"),
                     ("verify", f"START {tip} RUN (evidence: NO_RECORD) timeout 300s (default) log {log}"),
                     ("verify", "PASS"), ("fast-forward", f"OK {before}..{tip}"), ("ledger", "OK")]
    assert Path(log).parent == atc_tmp / "candidates" and Path(log).name.endswith(".verify.log")


@pytest.mark.integration
def test_the_declared_argv_and_timeout_are_the_defaults(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, verify_command(), timeout="1234")
    tip = topic(repo, {"a.txt": "a2\n"})
    assert run(repo, tip, "--json") == 0
    lines = stderr_lines(capsys)
    assert " timeout 1234s (AGENTS.md) log " in verify_start(lines)
    assert not [line for line in lines if line.startswith("WARNING") and "atc tool checkout" not in line]
    assert main_tip(repo) == tip


@pytest.mark.integration
@pytest.mark.parametrize(("agents", "hint"), [
    ("# AGENTS.md\n\nNo section.\n", "obtain the section from the owner"),
    ("# AGENTS.md\n\n## Integration verification\n\n- Verifier timeout: 60\n",
     "add the line Verifier argv file: <path> to that section on main"),
], ids=["no section", "no argv line"])
def test_a_main_without_the_verification_section_stops(
    repo: Path, capsys: pytest.CaptureFixture[str], agents: str, hint: str,
) -> None:
    commit(repo, "AGENTS.md", "# AGENTS.md\n\n## Task records\n\n- Task prefix: ATC\n\n" + agents)
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    assert integrate(repo, "topic", tip) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith(f"STOP VERIFICATION_SECTION_MISSING: AGENTS.md at main {before[:12]}")
    assert after.startswith(f"hint: {hint}")
    assert main_tip(repo) == before
    assert run_git(repo, "worktree", "list").count("\n") == 0


@pytest.mark.integration
def test_the_one_branch_at_the_reviewed_sha_is_inferred(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"}, branch="claude+demo")
    publish(repo, "claude+demo")
    commit(repo, "c.txt", "c\n")
    assert run(repo, tip, "--json") == 0
    assert run_git(repo, "log", "-1", "--format=%s", "main") == "merge(demo): integrate reviewed changes"


@pytest.mark.integration
def test_no_branch_at_the_reviewed_sha_stops(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    run_git(repo, "branch", "-D", "topic")
    assert run(repo, tip) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP NO_BRANCH: ") and "names branch topic, which is no local branch" in first
    assert after.startswith("hint: ")


@pytest.mark.integration
def test_a_branch_past_the_reviewed_sha_is_unreviewed_commits(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    reviewed = stop_unreviewed(repo)
    assert run(repo, reviewed) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP UNREVIEWED_COMMITS: topic at ")
    tip = run_git(repo, "rev-parse", "topic")
    assert after == (f"hint: review the delta, or re-review; atc integrate ATC-0001 --sha {tip[:12]} --check checks "
                     "the tip before that")


@pytest.mark.integration
def test_a_reviewed_sha_on_main_is_already_merged(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = stop_already_merged(repo)
    assert run(repo, tip) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP ALREADY_MERGED: ")
    assert after == "hint: nothing to integrate; continue with GIT_WORKFLOW.md § Cleanup trigger"


@pytest.mark.integration
def test_checkout_stops_name_the_branch_and_the_paths(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = stop_dirty(repo)
    assert integrate(repo, "topic", tip) == 1
    assert refusal(capsys.readouterr().err)[0].endswith("uncommitted changes to tracked files: b.txt")
    run_git(repo, "checkout", "--", "b.txt")
    run_git(repo, "switch", "-q", "-c", "elsewhere")
    assert integrate(repo, "topic", tip) == 1
    assert refusal(capsys.readouterr().err)[0] == "STOP CHECKOUT_NOT_ON_MAIN: the integration checkout is on elsewhere, not main"


@pytest.mark.integration
def test_every_integration_appends_its_record(repo: Path) -> None:
    first = topic(repo, {"a.txt": "a2\n"}, branch="first")
    assert integrate(repo, "first", first) == 0
    second = topic(repo, {"b.txt": "b2\n"}, branch="second")
    publish(repo, "second")
    commit(repo, "c.txt", "c\n")
    assert integrate(repo, "second", second) == 0
    lines = (repo / ".git" / "atc" / "integrations.jsonl").read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    assert [set(record) for record in records] == [
        {"candidate_sha", "reviewed", "main_before", "commits", "task", "authority", "records_only", "verifier",
         "verification_evidence", "integrated_at"}] * 2
    assert records[0]["commits"] == run_git(repo, "rev-list", "--reverse", f"{records[0]['main_before']}..{first}").split()
    assert records[0]["commits"] == [first]
    assert records[1]["commits"] == run_git(repo, "rev-list", "--reverse", "main^1..main").split()
    assert records[1]["commits"][-1] == main_tip(repo) and second in records[1]["commits"]
    assert [record["verification_evidence"] for record in records] == [None, None]
    assert [record["verifier"] for record in records] == [
        {"argv_file": "verify.json", "timeout": 300.0}] * 2
    assert records[1]["main_before"] == run_git(repo, "rev-parse", "main^1")
    assert (records[0]["candidate_sha"], records[0]["reviewed"]) == (first, first)
    assert (records[1]["candidate_sha"], records[1]["reviewed"]) == (main_tip(repo), second)
    assert (records[1]["task"], records[1]["authority"], records[1]["records_only"]) == (
        task_id("second"), {"kind": "owner_words", "quote": OWNER}, False)


@pytest.mark.integration
def test_a_failed_verification_records_no_integration_and_names_its_log(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    declare_verifier(repo, json.dumps([sys.executable, "-c", "import sys; print('out line'); print('err line', file=sys.stderr); sys.exit(4)"]))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip) == 3
    lines = stderr_lines(capsys)
    first, after = refusal("\n".join(lines))
    assert first == f"STOP VERIFICATION_FAILED: candidate verification failed for {tip[:12]} (exit 4): err line"
    assert after.startswith("hint: correct the cause on the topic branch")
    named = lines[lines.index(after) + 1]
    log = Path(named.removeprefix("log "))
    assert named.startswith("log ") and log.parent == atc_tmp / "candidates" and log.name.endswith(".verify.log")
    text = log.read_text(encoding="utf-8")
    assert "--- stdout ---\nout line\n--- stderr ---\nerr line\n" in text and "exit: 4" in text
    # The verifier's first stderr line, then, from a log without FAILED or ERROR lines, its last twenty lines.
    assert lines[lines.index(named) + 1:] == ["verifier: err line", *(f"  {line}" for line in text.splitlines())]
    assert not (repo / ".git" / "atc" / "integrations.jsonl").exists()


FAILING_VERIFIER = (
    "import sys; print('collected 30 items'); "
    "[print(f'FAILED tests/test_x.py::test_{n} - assert 0') for n in range(25)]; "
    "print('TESTS_FAILED', file=sys.stderr); print('ERROR tests/test_y.py::test_z', file=sys.stderr); sys.exit(1)"
)


@pytest.mark.integration
def test_a_failed_verification_repeats_the_last_twenty_failure_lines_of_its_log(
    repo: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    declare_verifier(repo, json.dumps([sys.executable, "-c", FAILING_VERIFIER]))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip) == 3
    captured = capsys.readouterr()
    lines = captured.err.splitlines()
    first, after = refusal(captured.err)
    assert first == f"STOP VERIFICATION_FAILED: candidate verification failed for {tip[:12]} (exit 1): ERROR tests/test_y.py::test_z"
    at = lines.index(after)
    assert lines[at + 1].startswith("log ") and lines[at + 1].endswith(".log")
    assert lines[at + 2:] == [
        "verifier: TESTS_FAILED",
        *(f"  FAILED tests/test_x.py::test_{n} - assert 0" for n in range(6, 25)),
        "  ERROR tests/test_y.py::test_z",
    ]
    assert captured.out == ""


@pytest.mark.integration
def test_a_later_run_finds_the_required_recovery(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    real_git = gi.git

    def dirty_after_ff(repo_arg, *args, **kwargs):
        result = real_git(repo_arg, *args, **kwargs)
        if args[:2] == ("merge", "--ff-only"):
            (repo / "a.txt").write_text("unexpected checkout mutation\n", encoding="utf-8")
        return result

    monkeypatch.setattr(gi, "git", dirty_after_ff)
    assert integrate(repo, "topic", tip) == 3
    monkeypatch.setattr(gi, "git", real_git)
    capsys.readouterr()
    # main holds the candidate, so the stopped run already recorded the integration.
    record_file = repo / ".git" / "atc" / "integrations.jsonl"
    assert [json.loads(line)["candidate_sha"] for line in record_file.read_text(encoding="utf-8").splitlines()] == [tip]
    refs = run_git(repo, "for-each-ref", "--format=%(refname)", "refs/atc/integration-candidates")
    args = [tip]
    assert run(repo, *args, "--check") == 3
    assert refusal(capsys.readouterr().err)[0].startswith("STOP RECOVERY_REQUIRED: ")
    assert run_git(repo, "for-each-ref", "--format=%(refname)", "refs/atc/integration-candidates") == refs
    assert run(repo, *args) == 3
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP RECOVERY_REQUIRED: ")
    assert after.startswith("hint: reconcile main and its checkout with the retained candidate ref")
    run_git(repo, "checkout", "--", "a.txt")
    assert run(repo, *args, "--check") == 0
    assert capsys.readouterr().out.startswith("CHECK RECOVERED CANDIDATE_ALREADY_ON_MAIN: ")
    assert run(repo, *args) == 0
    assert run_git(repo, "for-each-ref", "--format=%(refname)", "refs/atc/integration-candidates") == ""
    assert len(record_file.read_text(encoding="utf-8").splitlines()) == 1


@pytest.mark.integration
def test_a_stopped_update_is_recorded_when_another_request_drops_its_ref(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    first_tip = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    second_tip = topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    publish(repo, "topic-two")
    real_git = gi.git

    def head_moves_after_ff(repo_arg, *args, **kwargs):
        result = real_git(repo_arg, *args, **kwargs)
        if args[:2] == ("merge", "--ff-only"):
            real_git(repo, "switch", "-q", "--detach", "main~1")
        return result

    monkeypatch.setattr(gi, "git", head_moves_after_ff)
    assert integrate(repo, "topic-one", first_tip) == 3
    monkeypatch.setattr(gi, "git", real_git)
    run_git(repo, "switch", "-q", "main")
    assert integrate(repo, "topic-two", second_tip) == 0
    assert "main_retains_commit_ref_removed_request_not_matched" in capsys.readouterr().err
    records = [json.loads(line) for line in (repo / ".git" / "atc" / "integrations.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(r["candidate_sha"], r["reviewed"]) for r in records] == [(first_tip, first_tip), (main_tip(repo), second_tip)]


@pytest.mark.integration
def test_main_moved_since_its_declaration_was_read_is_ref_drift(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    publish(repo, "topic")
    real = gi.resolve
    moved = []

    def resolve_then_advance(*args):
        target = real(*args)
        moved.append(commit(repo, "c.txt", "c\n"))
        return target

    monkeypatch.setattr(gi, "resolve", resolve_then_advance)
    assert integrate(repo, "topic", tip) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP REF_DRIFT: main moved from ")
    assert after == "hint: run again; the preflight reassesses the table against the new refs"
    assert main_tip(repo) == moved[0]
    assert run_git(repo, "worktree", "list").count("\n") == 0


@pytest.mark.integration
def test_the_declaration_comes_from_main_not_the_topic(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, verify_command(), timeout="1234")
    tip = topic(repo, {"AGENTS.md": "# AGENTS.md\n\n## Integration verification\n\n- Verifier argv file: other.json\n- Verifier timeout: 5\n"})
    assert run(repo, tip, "--json") == 0
    assert " timeout 1234s (AGENTS.md) log " in verify_start(stderr_lines(capsys))
    assert main_tip(repo) == tip


@pytest.mark.integration
def test_a_verifier_that_cannot_start_is_an_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, json.dumps(["missing/atc-verifier-that-does-not-exist"]))
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    assert integrate(repo, "topic", tip) == 2
    error = capsys.readouterr().err
    assert refusal(error)[0].startswith("ERROR VERIFIER_NOT_STARTED could not start candidate verifier "
                                        "missing/atc-verifier-that-does-not-exist: ")
    assert "Traceback" not in error
    assert main_tip(repo) == before
    assert run_git(repo, "worktree", "list").count("\n") == 0


@pytest.mark.integration
def test_the_verifiers_program_is_the_file_found_on_path(
        repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows starts a `.cmd` by its whole path only."""
    programs = tmp_path / "programs"
    programs.mkdir()
    program = programs / ("atc-check.cmd" if os.name == "nt" else "atc-check")
    program.write_text(f'@"{sys.executable}" -c "print(\'ran\', 7)"\n' if os.name == "nt" else "#!/bin/sh\necho ran 7\n",
                       encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    declare_verifier(repo, json.dumps(["atc-check"]))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert run(repo, tip, "--json") == 0
    captured = capsys.readouterr()
    assert "ran 7" in captured.err and main_tip(repo) == tip


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="a file that is no program is found on PATH by its extension")
def test_a_file_on_path_that_is_no_program_is_named_as_declared(
        repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "atc-broken.exe").write_text("not a program\n", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    declare_verifier(repo, json.dumps(["atc-broken"]))
    tip = topic(repo, {"a.txt": "a2\n"})
    assert run(repo, tip) == 2
    error = capsys.readouterr().err
    assert "ERROR VERIFIER_NOT_STARTED could not start candidate verifier atc-broken: " in error
    assert "hint: install atc-broken or correct the argv file AGENTS.md names" in error


@pytest.mark.integration
@pytest.mark.parametrize(("script", "token", "verification", "logged"), [
    ("raise SystemExit(4)", "VERIFICATION_FAILED", "FAIL", True),
    ("import time; time.sleep(60)", "VERIFICATION_TIMEOUT", "FAIL", True),
    ("open('a.txt', 'a').write('x')", "CANDIDATE_CHANGED", "FAIL", True),
    (None, "VERIFIER_NOT_STARTED", "NOT_RUN", False),
], ids=["failed", "timed out", "changed", "not started"])
@pytest.mark.parametrize("command", ["integrate", "test"])
def test_a_refused_verifier_gives_its_verdict_and_its_log(
        repo: Path, capsys: pytest.CaptureFixture[str], command: str, script: str | None, token: str, verification: str,
        logged: bool) -> None:
    argv = ["missing/atc-verifier"] if script is None else [sys.executable, "-c", script]
    declare_verifier(repo, json.dumps(argv), timeout="3" if token == "VERIFICATION_TIMEOUT" else None)
    tip = topic(repo, {"a.txt": "a2\n"})
    if command == "integrate":
        assert run(repo, tip, "--json") == (3 if logged else 2)
    else:
        assert gi.run_candidate(task_at(repo, tip), tip, root=repo.parent, as_json=True) == (3 if logged else 2)
    data = json.loads(capsys.readouterr().out)
    assert (data["refusal"]["reason"], data["verification"]) == (token, verification)
    assert (Path(data["log"]).is_file() if logged else data.get("log") is None)
    if logged:
        json_fields.held("integrate, refused after its verifier ran", data)


@pytest.mark.integration
@pytest.mark.parametrize("args", [
    [],
    ["ATC-0001", "--reviewed", "0" * 40],
    ["ATC-0001", "--owner-words", "x"],
    ["ATC-0001", "--owner-run"],
    ["ATC-0001", "--rebased", "0" * 40],
    ["ATC-0001", "--task", "ATC-0001"],
], ids=["no ID", "reviewed flag", "owner words", "owner run", "rebased", "task flag"])
def test_removed_and_missing_arguments_are_usage_errors(repo: Path, capsys: pytest.CaptureFixture[str],
                                                                 args: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        gi.main(args, root=repo.parent)
    assert stopped.value.code == 2
    lines = capsys.readouterr().err.splitlines()
    assert lines[0].startswith("usage: atc integrate ")
    assert lines[-1].startswith("atc integrate: error: ")


@pytest.mark.integration
def test_a_project_without_main_is_no_main(repo: Path) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    [name] = integration_target.hw.workspace(repo.parent).projects
    run_git(repo, "branch", "-m", "main", "trunk")
    with pytest.raises(integration_stop.Refused) as refused:
        integration_target.resolve(SimpleNamespace(project=name, task=None, reviewed=tip, rebased=None), repo.parent)
    assert (refused.value.token, refused.value.code) == ("NO_MAIN", 2)


@pytest.mark.integration
def test_check_resolves_and_preflights_without_a_candidate(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    assert run(repo, tip, "--check") == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("CHECK FF FAST_FORWARD: ")
    assert "resolved: " not in captured.err
    assert main_tip(repo) == before
    assert run_git(repo, "worktree", "list").count("\n") == 0
    assert not (repo / ".git" / "atc").exists()

    commit(repo, "a.txt", "main\n")
    run_git(repo, "switch", "-q", "topic")
    commit(repo, "a.txt", "topic\n")
    conflicting = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "switch", "-q", "main")
    assert run(repo, conflicting, "--check", "--json") == 1
    captured = capsys.readouterr()
    assert refusal(captured.err)[0].startswith("STOP CONFLICT: ")
    data = json.loads(captured.out)
    assert (data["check"], data["refusal"]["reason"], data["resolved"]["branch"]) == (True, "CONFLICT", "topic")


@pytest.mark.integration
def test_check_warns_of_whitespace_problems_and_keeps_its_verdict(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for name, text in (("a.txt", "a2 \n"), ("b.txt", "b\t\n"), ("c.txt", "c\n")):
        (repo / name).write_bytes(text.encode())
    run_git(repo, "switch", "-q", "-c", "topic")
    (repo / ".atc" / "tasks").mkdir(parents=True)
    (repo / ".atc" / "tasks" / "ATC-0001.yaml").write_bytes(task_record("topic").encode("utf-8"))
    run_git(repo, "add", "a.txt", "b.txt", ".atc/tasks/ATC-0001.yaml")
    run_git(repo, "commit", "-q", "-m", "whitespace")
    tip = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "switch", "-q", "main")
    run_git(repo, "switch", "-q", "-c", "clean")
    (repo / ".atc" / "tasks").mkdir(parents=True, exist_ok=True)
    (repo / ".atc" / "tasks" / f"{task_id('clean')}.yaml").write_bytes(task_record("clean").encode("utf-8"))
    run_git(repo, "add", "c.txt", f".atc/tasks/{task_id('clean')}.yaml")
    run_git(repo, "commit", "-q", "-m", "clean")
    clean = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "switch", "-q", "main")
    assert run(repo, tip, "--check", "--json") == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    json_fields.held("integrate --check, it would proceed", data)
    assert data["verdict"] == "CHECK"
    [warning] = [w for w in data["warnings"] if w.startswith("DIFF_CHECK: ")]
    assert warning.startswith("DIFF_CHECK: 2 whitespace problems in ") and "first: a.txt:1: trailing whitespace." in warning, warning
    assert warning.endswith("LINT_FAILED where the repository's .pre-commit-config.yaml holds a whitespace hook, "
                            "else the token of the project's own verifier"), warning
    assert data["preflight"]["verdict"] == "FF" and f"WARNING {warning}" in captured.err
    assert run(repo, clean, "--check") == 0
    assert "DIFF_CHECK" not in capsys.readouterr().err


def not_warnings(text: str) -> list[str]:
    """The stderr lines that are neither a warning nor progress: a step's line or a line the verifier printed."""
    return [line for line in text.splitlines()
            if not line.startswith(("WARNING ", "STEP ", integration_candidate.ECHO_PREFIX))]


@pytest.mark.integration
def test_the_default_check_output_is_the_check_line(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip, "--check") == 0
    captured = capsys.readouterr()
    assert captured.out == (
        f'CHECK FF FAST_FORWARD: repo branch=topic tip={tip[:12]} task="ATC-0001" authority=owner_words '
        'reuse=NO_RECORD\n'
    )
    assert not_warnings(captured.err) == []


@pytest.mark.integration
def test_a_default_check_stop_is_the_stop_and_next_lines(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "topic\n"})
    commit(repo, "a.txt", "main\n")
    assert run(repo, tip, "--check") == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert not_warnings(captured.err) == [
        "STOP CONFLICT: main advanced and the merge conflicts; reconcile on the topic branch and re-review",
        f"hint: {gi.gp.NEXT_UNPUBLISHED['CONFLICT']}",
    ]


@pytest.mark.integration
def test_the_default_integration_output_is_one_line_naming_the_log(
    repo: Path, atc_tmp: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    before = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip) == 0
    captured = capsys.readouterr()
    match = re.fullmatch(
        rf'FF repo main {before[:12]} -> {tip[:12]} task="ATC-0001" authority=owner_words '
        r"log (?P<log>.+[0-9a-f]{12}\.verify\.log)\n", captured.out,
    )
    assert match, captured.out
    log = Path(match["log"])
    assert log.parent == atc_tmp / "candidates"
    text = log.read_text(encoding="utf-8")
    assert "\n--- stdout ---\n" in text and "\n--- stderr ---\n" in text and text.endswith("\nexit: 0\n")
    assert not_warnings(captured.err) == []


@pytest.fixture
def workspace(repo: Path) -> Path:
    """The workspace root beside the fixture repository, which it registers as `demo`."""
    return register(repo, "demo")


@pytest.mark.integration
def test_atc_hands_its_root_to_integrate(repo: Path, workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    args = [tip]
    with pytest.raises(SystemExit) as stopped:
        atc_cli.main(["--root", str(workspace), "integrate", "--repo", str(repo), *args])
    assert stopped.value.code == 2 and "error: unrecognized arguments: --repo" in capsys.readouterr().err
    assert atc_cli.main(["--root", str(workspace), "integrate", "ATC-0001", "--sha", *args]) == 0
    assert main_tip(repo) == tip


@pytest.mark.integration
def test_a_relative_working_directory_keeps_every_dot_in_the_output(
        repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    declare_verifier(repo, verify_command(), timeout="1234")
    tip = topic(repo, {"a.txt": "a2\n"})
    monkeypatch.chdir(repo)
    assert run(repo, tip) == 0
    log = capsys.readouterr().out.strip().rsplit(" log ", 1)[1]
    assert log.endswith(".log") and Path(log).is_file()


def verify(repo: Path, branch: str, reviewed: str) -> int:
    """`atc test ID --candidate --sha reviewed`: the candidate `atc integrate ID` would build, verified."""
    return gi.run_candidate(task_id(branch), reviewed, root=repo.parent)


@pytest.mark.integration
def test_atc_verify_builds_the_merge_for_a_no_ff_and_moves_nothing(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"}, branch="claude+demo-topic")
    publish(repo, "claude+demo-topic")
    before = commit(repo, "c.txt", "c\n")
    refs = run_git(repo, "for-each-ref")
    seen = []
    real = integration_candidate._verify_candidate

    def record_candidate(argv, candidate_dir, candidate_sha, *rest):
        seen.append(run_git(candidate_dir, "rev-parse", "HEAD^1", "HEAD^2").split())
        return real(argv, candidate_dir, candidate_sha, *rest)

    gi_patch = pytest.MonkeyPatch()
    gi_patch.setattr(integration_candidate, "_verify_candidate", record_candidate)
    try:
        assert verify(repo, "claude+demo-topic", tip) == 0
    finally:
        gi_patch.undo()
    assert seen == [[before, tip]]
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("PASS candidate ") and " NO_FF" in last
    assert main_tip(repo) == before and run_git(repo, "for-each-ref") == refs


@pytest.mark.integration
def test_atc_verify_takes_a_reviewed_prefix(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, "topic", tip[:12]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith(f"PASS candidate {tip[:12]} FF log ")


@pytest.mark.integration
def test_atc_verify_stops_when_main_moved_since_its_declaration_was_read(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    publish(repo, "topic")
    real = gi.resolve
    moved = []

    def resolve_then_advance(*args):
        target = real(*args)
        moved.append(commit(repo, "c.txt", "c\n"))
        return target

    monkeypatch.setattr(gi, "resolve", resolve_then_advance)
    assert verify(repo, "topic", tip) == 1
    first, _ = refusal(capsys.readouterr().err)
    assert first.startswith("STOP REF_DRIFT: main moved from ")
    assert main_tip(repo) == moved[0] and run_git(repo, "worktree", "list").count("\n") == 0


@pytest.mark.integration
def test_the_candidate_has_an_owner_marker_while_it_exists(repo: Path, atc_tmp: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    from atc_testkit import owner
    seen: dict = {}
    real = integration_candidate._verify_candidate

    def spy(argv, candidate_dir, *rest):
        seen.update(owner.read_marker(candidate_dir) or {}, state=owner.state(candidate_dir)[0])
        return real(argv, candidate_dir, *rest)
    monkeypatch.setattr(integration_candidate, "_verify_candidate", spy)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip) == 0
    assert (seen["state"], seen["command"], seen["pid"], seen["repo"]) == ("in use", "integrate", os.getpid(), str(repo))
    assert list((atc_tmp / "candidates").glob("*.owner.json")) == []


@pytest.mark.integration
def test_a_dirty_locked_candidate_is_removed_and_a_gone_one_loses_only_its_record(repo: Path, atc_tmp: Path) -> None:
    from atc_testkit import owner
    dirty, gone, kept = (atc_tmp / "candidates" / name for name in ("dirty", "gone", "kept"))
    for tree in (dirty, gone, kept):
        run_git(repo, "worktree", "add", "-q", "--detach", str(tree), "main")
        owner.write_marker(tree, "verify", repo, None)
    run_git(repo, "worktree", "lock", str(dirty))
    (dirty / "a.txt").write_text("changed\n", encoding="utf-8")
    (dirty / "new.txt").write_text("new\n", encoding="utf-8")
    shutil.rmtree(gone)
    shutil.rmtree(kept)
    assert integration_candidate._remove_candidate(repo, dirty) is None
    assert integration_candidate._remove_candidate(repo, gone) is None
    listed = run_git(repo, "worktree", "list", "--porcelain")
    assert not dirty.exists() and "candidates/dirty" not in listed and "candidates/gone" not in listed
    assert "candidates/kept" in listed
    assert not owner.marker(dirty).exists() and not owner.marker(gone).exists()
    run_git(repo, "worktree", "prune")


@pytest.mark.integration
def test_a_candidates_folder_that_cannot_be_made_names_what_to_set(repo: Path, tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("x", encoding="utf-8")
    monkeypatch.setattr(locations, "locate", lambda: SimpleNamespace(tmp=blocked, systmp=tmp_path))
    main = run_git(repo, "rev-parse", "main")
    with pytest.raises(locations.Refusal, match="cannot be created: ") as refused:
        with integration_candidate.build_and_verify(repo, main, main, "FF", [], 60, integration_candidate.Built(),
                                                    branch="topic", records_only=False):
            pass
    assert refused.value.token == "ATC_TMP_UNSUITABLE" and refused.value.detail.endswith(locations.UNSUITABLE_FIX)


@pytest.mark.integration
def test_a_failed_record_cleanup_is_the_cleanup_warning(repo: Path, atc_tmp: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    from atc_testkit import scratch
    gone = atc_tmp / "candidates" / "gone"

    def refuse(_common, _candidate):
        raise OSError("held open")
    monkeypatch.setattr(scratch, "forget_worktree", refuse)
    assert integration_candidate._remove_candidate(repo, gone) == f"candidate worktree record retained for {gone}: held open"
    assert "retained for" in integration_candidate._remove_candidate(repo.parent / "not-a-repo", gone)


@pytest.fixture
def unreviewed(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of review reports, empty."""
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    reports = tmp_path / "home" / ".atc" / "reports"
    reports.mkdir(parents=True)
    return reports


def integrate_task(repo: Path, *extra: str) -> int:
    """`atc integrate ID` for the branch ``topic``, without `--sha`."""
    return gi.main([task_id("topic"), *extra], root=repo.parent)


@pytest.mark.integration
def test_a_check_without_a_pass_review_checks_the_branch_tip(repo: Path, unreviewed: Path,
                                                             capsys: pytest.CaptureFixture[str]) -> None:
    before, tip = main_tip(repo), topic(repo, {"a.txt": "a2\n"})
    assert integrate_task(repo, "--check") == 0
    said = capsys.readouterr()
    warning = f"NO_PASS_REVIEW: no PASS review report names a SHA; checked topic at {tip}"
    assert said.out.startswith("CHECK FF ")
    assert f"WARNING {warning.replace(tip, tip[:12])}\n" in said.err
    assert integrate_task(repo, "--check", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["reviewed_sha"] == tip and warning in result["warnings"]
    assert main_tip(repo) == before


@pytest.mark.integration
def test_no_sha_and_no_pass_review_stops_with_no_pass_review(repo: Path, unreviewed: Path,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    before = main_tip(repo)
    topic(repo, {"a.txt": "a2\n"})
    assert integrate_task(repo) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP NO_PASS_REVIEW: no PASS review report for ATC-0001")
    assert after == ("hint: the reviewer's PASS comes first; atc integrate ATC-0001 --check checks the branch before it")
    assert main_tip(repo) == before


@pytest.mark.integration
def test_a_check_of_an_unreviewed_topic_behind_main_keeps_its_verdict(repo: Path, unreviewed: Path,
                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    topic(repo, {"a.txt": "a2\n"})
    commit(repo, "b.txt", "b2\n")
    assert integrate_task(repo, "--check") == 1
    err = capsys.readouterr().err
    assert refusal(err)[0].startswith("STOP REBASE_REQUIRED") and "WARNING NO_PASS_REVIEW: " in err


@pytest.mark.integration
def test_a_pass_review_decides_the_sha_of_a_check(repo: Path, unreviewed: Path,
                                                 capsys: pytest.CaptureFixture[str]) -> None:
    reviewed = stop_unreviewed(repo)
    tip = run_git(repo, "rev-parse", "topic")
    (unreviewed / f"ATC-0001-{reviewed}-review.md").write_text(f"PASS ATC-0001 {reviewed}\n", encoding="utf-8")
    assert integrate_task(repo, "--check") == 1
    err = capsys.readouterr().err
    first, after = refusal(err)
    assert first.startswith("STOP UNREVIEWED_COMMITS: topic at ") and "NO_PASS_REVIEW" not in err
    assert after == (f"hint: review the delta, or re-review; atc integrate ATC-0001 --sha {tip[:12]} --check checks "
                     "the tip before that")
    capsys.readouterr()
    assert gi.main([task_id("topic"), "--sha", tip[:12], "--check"], root=repo.parent) == 0


# Ledger backfill (governance GIT_WORKFLOW.md § Integrate)

def ledger_lines(repo: Path) -> list[dict]:
    path = repo / ".git" / "atc" / "integrations.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def legacy_ledger(repo: Path) -> tuple[str, str]:
    """Older lines without `commits`: an off-main candidate of two commits (twice, a binding of two tasks), one
    whose candidate is gone, one already carrying `commits` and a recovery line. Returns (base, candidate)."""
    base = main_tip(repo)
    run_git(repo, "switch", "-q", "-c", "withdrawn")
    commit(repo, "w.txt", "1\n")
    candidate = commit(repo, "w.txt", "2\n")
    run_git(repo, "switch", "-q", "main")
    run_git(repo, "branch", "-q", "-D", "withdrawn")
    old = {"reviewed": candidate, "records_only": False, "integrated_at": "2026-11-01T00:00:00+00:00"}
    lines = [
        {"candidate_sha": candidate, "main_before": base, "task": "OLD-0001", **old},
        {"candidate_sha": candidate, "main_before": base, "task": "OLD-0002", **old},
        {"candidate_sha": "f" * 40, "main_before": base, "task": "OLD-0003", **old},
        {"candidate_sha": "e" * 40, "main_before": base, "commits": ["e" * 40], "task": "OLD-0004", **old},
        {"candidate_sha": base, "main_before": None, "task": "OLD-0005", **old},
    ]
    path = repo / ".git" / "atc" / "integrations.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return base, candidate


@pytest.mark.integration
def test_an_integration_backfills_older_lines_once_before_its_own(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base, candidate = legacy_ledger(repo)
    first = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", first) == 0
    assert "ledger: backfilled 1 lines" in capsys.readouterr().err
    lines = ledger_lines(repo)
    assert len(lines) == 7
    supplement, own = lines[5], lines[6]
    assert set(supplement) == {"kind", "of", "main_before", "commits", "recorded_at"}
    assert (supplement["kind"], supplement["of"], supplement["main_before"]) == ("commits", candidate, base)
    assert supplement["commits"] == run_git(repo, "rev-list", "--reverse", f"{base}..{candidate}").split()
    assert len(supplement["commits"]) == 2 and supplement["commits"][-1] == candidate
    assert supplement["recorded_at"] == own["integrated_at"]
    assert own["candidate_sha"] == first
    assert [r["candidate_sha"] for r in gp.read_integrations(repo)] == [
        candidate, candidate, "f" * 40, "e" * 40, base, first]

    second = topic(repo, {"b.txt": "b2\n"}, branch="second")
    assert integrate(repo, "second", second, "--json") == 0
    assert json.loads(capsys.readouterr().out)["ledger_backfill"] == {"added": 0, "unresolvable": 1}
    assert [r.get("kind") for r in ledger_lines(repo)].count("commits") == 1


@pytest.mark.integration
def test_a_check_or_a_refused_integration_writes_no_backfill(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, json.dumps([sys.executable, "-c", "raise SystemExit(4)"]))
    legacy_ledger(repo)
    before = ledger_lines(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip, "--check") == 0
    assert ledger_lines(repo) == before
    assert integrate(repo, "topic", tip) == 3
    assert "VERIFICATION_FAILED" in capsys.readouterr().err
    assert ledger_lines(repo) == before


@pytest.mark.integration
def test_a_backfill_git_failure_still_records_the_runs_own_line(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _base, candidate = legacy_ledger(repo)
    real = gp.recorded_range

    def broken(repo_arg: Path, sha: str, base: object) -> list[str] | None:
        if sha == candidate:
            raise gp.GitError("rev-list failed: missing intermediate object")
        return real(repo_arg, sha, base)

    monkeypatch.setattr(gp, "recorded_range", broken)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert integrate(repo, "topic", tip, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ledger_backfill"] == {"added": 0, "unresolvable": 2}
    assert Path(data["integration_record"]).name == "integrations.jsonl"
    last = ledger_lines(repo)[-1]
    assert (last["candidate_sha"], last["commits"]) == (tip, [tip])
    assert [r.get("kind") for r in ledger_lines(repo)].count("commits") == 0


# The ledger line of an interrupted integration (governance GIT_WORKFLOW.md § Integrate)

def kill_after_ff(repo: Path, monkeypatch: pytest.MonkeyPatch, branch: str, tip: str) -> list[dict]:
    """Integrate ``branch`` and end the run right after `main` moved; the ledger lines the run left to write."""
    real_git = gi.git

    def merge_then_crash(repo_arg, *args, **kwargs):
        result = real_git(repo_arg, *args, **kwargs)
        if args[:2] == ("merge", "--ff-only"):
            raise SystemExit(77)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(gi, "git", merge_then_crash)
        with pytest.raises(SystemExit, match="77"):
            integrate(repo, branch, tip)
    assert ledger_lines(repo) == []
    return json.loads(gi._lines_file(repo, main_tip(repo)).read_text(encoding="utf-8"))


def assert_settled(repo: Path, lines: list[dict]) -> None:
    """The ledger holds each of ``lines`` once, as the killed run made them, and nothing is left to recover."""
    held = [line for line in ledger_lines(repo) if line.get("candidate_sha") == lines[0]["candidate_sha"]]
    assert held == lines
    assert run_git(repo, "for-each-ref", "--format=%(refname)", CANDIDATES) == ""
    assert list((repo / ".git" / "atc" / "integration-candidates").iterdir()) == []


@pytest.mark.integration
@pytest.mark.parametrize("later", ["same request", "other request integrates", "other request stops",
                                   "other request is refused unresolved"])
def test_any_later_run_records_a_killed_integration(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], later: str,
) -> None:
    publish(repo, "main")
    before = main_tip(repo)
    first = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    second = topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    lines = kill_after_ff(repo, monkeypatch, "topic-one", first)
    assert [(line["task"], line["reviewed"], line["main_before"], line["commits"], line["authority"])
            for line in lines] == [(task_id("topic-one"), first, before, [first], {"kind": "owner_words", "quote": OWNER})]
    assert push.main(["repo", "--check"], root=repo.parent) == 1
    assert "UNRECORDED_COMMITS" in capsys.readouterr().out
    note = (f"NOTE recovery ref for candidate {first[:12]}: main_retains_commit_ref_removed_request_not_matched "
            f"({CANDIDATES}/{first[:12]}); ledger line WRITTEN for {task_id('topic-one')}")
    if later == "same request":
        assert integrate(repo, "topic-one", first) == 0
        assert capsys.readouterr().out.startswith(f"RECOVERED repo main {first[:12]} -> {first[:12]} ")
    elif later == "other request integrates":
        publish(repo, "topic-two")
        assert integrate(repo, "topic-two", second) == 0
        assert note in capsys.readouterr().err.splitlines()
    elif later == "other request stops":
        assert integrate(repo, "topic-two", second) == 1
        err = capsys.readouterr().err
        assert note in err.splitlines() and refusal(err)[0].startswith("STOP REBASE_REQUIRED: ")
    else:
        run_git(repo, "remote", "set-url", "origin", str(repo.parent / "missing.git"))
        assert integrate(repo, "topic-two", second, "--json") == 1
        data = json.loads(capsys.readouterr().out)
        assert (data["refusal"]["reason"], data["recovered_candidates"][0]["ledger_backfill"]) == (
            "FETCH_FAILED", {"added": 0, "unresolvable": 0})
        run_git(repo, "remote", "set-url", "origin", str(repo.parent / "origin.git"))
    assert_settled(repo, lines)
    assert push.main(["repo", "--check"], root=repo.parent) == 0


@pytest.mark.integration
def test_a_killed_integration_is_recorded_after_main_moved_on(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    lines = kill_after_ff(repo, monkeypatch, "topic", tip)
    commit(repo, "c.txt", "a sync commit\n")
    assert integrate(repo, "topic", tip) == 0
    assert_settled(repo, lines)


@pytest.mark.integration
@pytest.mark.parametrize(("state", "branch", "code", "stopped"), [
    ("dirty", "topic-one", 3, "STOP RECOVERY_REQUIRED: "), ("dirty", "topic-two", 1, "STOP CHECKOUT_DIRTY: "),
    ("off main", "topic-one", 3, "STOP RECOVERY_REQUIRED: "),
    ("off main", "topic-two", 1, "STOP CHECKOUT_NOT_ON_MAIN: ")])
def test_a_killed_integration_in_a_checkout_to_reconcile_is_recorded_and_keeps_its_ref(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    state: str, branch: str, code: int, stopped: str,
) -> None:
    tips = {"topic-one": topic(repo, {"a.txt": "first\n"}, branch="topic-one"),
            "topic-two": topic(repo, {"b.txt": "second\n"}, branch="topic-two")}
    lines = kill_after_ff(repo, monkeypatch, "topic-one", tips["topic-one"])
    if state == "dirty":
        (repo / "a.txt").write_text("unexpected checkout mutation\n", encoding="utf-8")
    else:
        run_git(repo, "switch", "-q", "-c", "elsewhere", "main~1")
    assert integrate(repo, branch, tips[branch]) == code
    assert refusal(capsys.readouterr().err)[0].startswith(stopped)
    assert ledger_lines(repo) == lines
    assert run_git(repo, "for-each-ref", "--format=%(refname)", CANDIDATES) == f"{CANDIDATES}/{tips['topic-one']}"
    run_git(repo, "checkout", "--", "a.txt")
    run_git(repo, "switch", "-q", "main")
    assert integrate(repo, "topic-one", tips["topic-one"]) == 0
    assert_settled(repo, lines)


@pytest.mark.integration
def test_a_check_reports_a_killed_integration_and_writes_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    kill_after_ff(repo, monkeypatch, "topic", tip)
    capsys.readouterr()
    assert integrate(repo, "topic", tip, "--check") == 0
    assert capsys.readouterr().out == (
        f'CHECK RECOVERED CANDIDATE_ALREADY_ON_MAIN: repo tip={tip[:12]} task="ATC-0001" authority=owner_words\n')
    assert ledger_lines(repo) == []
    assert run_git(repo, "for-each-ref", "--format=%(refname)", CANDIDATES) == f"{CANDIDATES}/{tip}"


@pytest.mark.integration
@pytest.mark.parametrize("killed", ["_record_integration", "_release"])
def test_a_recovery_killed_at_any_step_is_finished_by_the_next(
    repo: Path, monkeypatch: pytest.MonkeyPatch, killed: str,
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    lines = kill_after_ff(repo, monkeypatch, "topic", tip)

    def crash(*_args):
        raise SystemExit(77)

    with monkeypatch.context() as patch:
        patch.setattr(gi, killed, crash)
        with pytest.raises(SystemExit, match="77"):
            integrate(repo, "topic", tip)
    assert run_git(repo, "for-each-ref", "--format=%(refname)", CANDIDATES) == f"{CANDIDATES}/{tip}"
    assert integrate(repo, "topic", tip) == 0
    assert_settled(repo, lines)


@pytest.mark.integration
@pytest.mark.parametrize("appended", [False, True])
def test_an_interrupt_while_the_line_is_written_keeps_the_recovery_ref(
    repo: Path, monkeypatch: pytest.MonkeyPatch, appended: bool,
) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    real = gi._record_integration

    def interrupted(*args):
        if appended:
            real(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(gi, "_record_integration", interrupted)
        with pytest.raises(KeyboardInterrupt):
            integrate(repo, "topic", tip)
    assert len(ledger_lines(repo)) == int(appended)
    lines = json.loads(gi._lines_file(repo, tip).read_text(encoding="utf-8"))
    assert integrate(repo, "topic", tip) == 0
    assert_settled(repo, lines)


@pytest.mark.integration
def test_a_failed_append_stops_with_the_recovery_ref_until_a_run_writes_the_line(
    repo: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    first = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    second = topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    publish(repo, "topic-two")
    ledger = repo / ".git" / "atc" / "integrations.jsonl"
    ledger.mkdir(parents=True)  # a directory there refuses the append on every platform
    for branch, reviewed in (("topic-one", first), ("topic-one", first), ("topic-two", second)):
        assert integrate(repo, branch, reviewed) == 3
        stopped, hint = refusal(capsys.readouterr().err)
        assert stopped.startswith(f"STOP LEDGER_WRITE_FAILED: main holds {first[:12]}, but its line is not in ")
        assert stopped.endswith(f"; retained {CANDIDATES}/{first[:12]}")
        assert hint.startswith("hint: make the ledger the detail names writable, then run the same command again")
        assert main_tip(repo) == first
        assert run_git(repo, "for-each-ref", "--format=%(refname)", CANDIDATES) == f"{CANDIDATES}/{first}"
    lines = json.loads(gi._lines_file(repo, first).read_text(encoding="utf-8"))
    ledger.rmdir()
    assert integrate(repo, "topic-one", first) == 0
    assert_settled(repo, lines)


@pytest.mark.integration
def test_lines_that_cannot_be_retained_leave_main_unchanged(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    before = main_tip(repo)
    (repo / ".git" / "atc").mkdir(parents=True, exist_ok=True)
    (repo / ".git" / "atc" / "integration-candidates").write_text("a file, not a directory\n", encoding="utf-8")
    assert integrate(repo, "topic", tip) == 2
    assert refusal(capsys.readouterr().err)[0].startswith(
        "ERROR CANDIDATE_REF_FAILED could not retain candidate recovery ref: ")
    assert main_tip(repo) == before and run_git(repo, "for-each-ref", CANDIDATES) == ""


@pytest.mark.integration
@pytest.mark.parametrize("kept", [30, None], ids=["fragment", "only the newline is missing"])
def test_lines_after_a_torn_append_stand_on_their_own_and_complete_the_tasks(repo: Path, kept: int | None) -> None:
    sha = main_tip(repo)
    records = [{"candidate_sha": sha, "task": task, "integrated_at": "2026-12-16T00:00:00+00:00"}
               for task in ("ATC-0001", "ATC-0002")]
    path = repo / ".git" / "atc" / "integrations.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records[0]) + "\n" + json.dumps(records[1])[:kept], encoding="utf-8")
    assert gi._record_integration(repo, records)[1] == (None if kept is None else {"added": 0, "unresolvable": 0})
    assert gp._ledger(repo) == records and path.read_bytes().endswith(b"\n")
    written = path.read_bytes()
    assert gi._record_integration(repo, records)[1] is None
    assert path.read_bytes() == written


def stop_at_ff(repo: Path, monkeypatch: pytest.MonkeyPatch, branch: str, tip: str, how: str) -> None:
    """Integrate ``branch`` and end the run with its ref made and `main` unmoved: killed before, or refused by, the
    fast-forward."""
    real_git = gi.git
    before = main_tip(repo)

    def at_ff(repo_arg, *args, **kwargs):
        if args[:2] != ("merge", "--ff-only"):
            return real_git(repo_arg, *args, **kwargs)
        if how == "killed":
            raise SystemExit(77)
        return subprocess.CompletedProcess(args, 1, "", "simulated")

    with monkeypatch.context() as patch:
        patch.setattr(gi, "git", at_ff)
        if how == "killed":
            with pytest.raises(SystemExit, match="77"):
                integrate(repo, branch, tip)
        else:
            assert integrate(repo, branch, tip) == 3
    assert main_tip(repo) == before and gi._lines_file(repo, tip).exists()


@pytest.mark.integration
@pytest.mark.parametrize("how", ["killed", "refused"])
def test_a_candidate_main_does_not_hold_gets_no_line_and_keeps_its_ref(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], how: str,
) -> None:
    first = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    second = topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    stop_at_ff(repo, monkeypatch, "topic-one", first, how)
    (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
    capsys.readouterr()
    assert integrate(repo, "topic-two", second, "--json") == 1
    data = json.loads(capsys.readouterr().out)
    assert data["stale_candidate_refs"] == [{"candidate_ref": f"{CANDIDATES}/{first}", "candidate_sha": first}]
    assert "recovered_candidates" not in data
    assert ledger_lines(repo) == [] and gi._lines_file(repo, first).exists()
    assert run_git(repo, "for-each-ref", "--format=%(refname)", CANDIDATES) == f"{CANDIDATES}/{first}"


@pytest.mark.integration
@pytest.mark.parametrize("how", ["killed", "refused"])
@pytest.mark.parametrize("later_killed", [False, True])
def test_a_candidate_that_reaches_main_inside_a_later_one_gets_no_line(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], how: str, later_killed: bool,
) -> None:
    before = main_tip(repo)
    first = topic(repo, {"a.txt": "first\n"})
    stop_at_ff(repo, monkeypatch, "topic", first, how)
    run_git(repo, "switch", "-q", "topic")
    second = commit(repo, "b.txt", "a further commit\n")
    run_git(repo, "switch", "-q", "main")
    if later_killed:
        kill_after_ff(repo, monkeypatch, "topic", second)
    else:
        assert integrate(repo, "topic", second) == 0
    other = topic(repo, {"a.txt": "third\n"}, branch="topic-three")
    capsys.readouterr()
    assert integrate(repo, "topic-three", other, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert [(line["candidate_sha"], line["main_before"], line["commits"]) for line in ledger_lines(repo)] == [
        (second, before, [first, second]), (other, second, [other])]
    assert data["stale_candidate_refs"] == [{"candidate_ref": f"{CANDIDATES}/{first}", "candidate_sha": first}]


@pytest.mark.integration
@pytest.mark.parametrize("content", ["[{\"candidate_sha\": ", "{\"a\": 1}", "[1]", "[{}]"])
def test_an_unreadable_lines_file_makes_its_ref_stale(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], content: str,
) -> None:
    first = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    kill_after_ff(repo, monkeypatch, "topic-one", first)
    gi._lines_file(repo, first).write_text(content, encoding="utf-8")
    second = topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    capsys.readouterr()
    assert integrate(repo, "topic-two", second, "--json") == 0
    assert json.loads(capsys.readouterr().out)["stale_candidate_refs"] == [
        {"candidate_ref": f"{CANDIDATES}/{first}", "candidate_sha": first}]
    assert [line["candidate_sha"] for line in ledger_lines(repo)] == [second]


@pytest.mark.integration
@pytest.mark.parametrize("branch", ["topic-one", "topic-two"])
def test_a_backfill_made_while_settling_is_reported(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], branch: str,
) -> None:
    tips = {"topic-one": topic(repo, {"a.txt": "first\n"}, branch="topic-one"),
            "topic-two": topic(repo, {"b.txt": "second\n"}, branch="topic-two")}
    kill_after_ff(repo, monkeypatch, "topic-one", tips["topic-one"])
    legacy_ledger(repo)
    integrate(repo, branch, tips[branch])
    assert capsys.readouterr().err.count("ledger: backfilled 1 lines") == 1


@pytest.mark.integration
def test_a_run_past_its_settle_spares_the_lines_of_a_candidate_on_main(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    first = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    second = topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    publish(repo, "topic-two")
    real_settle = gi.settle
    killed: list[dict] = []

    def settle_then_another_run_is_killed(*args, **kwargs):
        settled = real_settle(*args, **kwargs)
        monkeypatch.setattr(gi, "settle", real_settle)  # the other run settles as usual
        killed.extend(kill_after_ff(repo, monkeypatch, "topic-one", first))
        return settled

    monkeypatch.setattr(gi, "settle", settle_then_another_run_is_killed)
    assert integrate(repo, "topic-two", second) == 0
    assert [(line["reviewed"], line["main_before"]) for line in ledger_lines(repo)] == [(second, first)]
    assert json.loads(gi._lines_file(repo, first).read_text(encoding="utf-8")) == killed
    assert integrate(repo, "topic-one", first) == 0
    assert_settled(repo, killed)


@pytest.mark.integration
def test_a_further_commit_of_a_killed_task_is_integrated_and_not_taken_for_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    first = topic(repo, {"a.txt": "first\n"})
    lines = kill_after_ff(repo, monkeypatch, "topic", first)
    run_git(repo, "switch", "-q", "topic")
    second = commit(repo, "b.txt", "a further commit\n")
    run_git(repo, "switch", "-q", "main")
    assert integrate(repo, "topic", second) == 0
    assert capsys.readouterr().out.startswith(f"FF repo main {first[:12]} -> {second[:12]} ")
    assert [line["commits"] for line in ledger_lines(repo)] == [[first], [second]]
    assert_settled(repo, lines)


@pytest.mark.integration
def test_another_task_naming_the_killed_sha_is_not_recovered_as_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    first = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    lines = kill_after_ff(repo, monkeypatch, "topic-one", first)
    capsys.readouterr()
    assert integrate(repo, "topic-two", first) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and refusal(captured.err)[0].startswith("STOP ALREADY_MERGED: ")
    assert f"; ledger line WRITTEN for {task_id('topic-one')}" in captured.err
    assert_settled(repo, lines)


@pytest.mark.integration
def test_a_check_of_another_request_is_silent_about_a_killed_integration(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    first = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    second = topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    publish(repo, "topic-two")
    kill_after_ff(repo, monkeypatch, "topic-one", first)
    capsys.readouterr()
    assert integrate(repo, "topic-two", second, "--check") == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("CHECK NO_FF ") and "NOTE" not in captured.err
    assert integrate(repo, "topic-two", second, "--check", "--json") == 0
    assert "recovered_candidates" not in json.loads(capsys.readouterr().out)
    run_git(repo, "remote", "set-url", "origin", str(repo.parent / "missing.git"))
    assert integrate(repo, "topic-two", second, "--check", "--json") == 1
    data = json.loads(capsys.readouterr().out)
    assert data["refusal"]["reason"] == "FETCH_FAILED" and "recovered_candidates" not in data
    assert ledger_lines(repo) == [] and gi._lines_file(repo, first).exists()
    assert run_git(repo, "for-each-ref", "--format=%(refname)", CANDIDATES) == f"{CANDIDATES}/{first}"


@pytest.mark.integration
def test_a_ref_that_cannot_be_deleted_keeps_its_lines_file(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    first = topic(repo, {"a.txt": "first\n"}, branch="topic-one")
    second = topic(repo, {"b.txt": "second\n"}, branch="topic-two")
    lines = kill_after_ff(repo, monkeypatch, "topic-one", first)
    real_git = gi.git

    def refusing(repo_arg, *args, **kwargs):
        if args[:2] == ("update-ref", "-d"):
            return subprocess.CompletedProcess(args, 1, "", "simulated")
        return real_git(repo_arg, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(gi, "git", refusing)
        assert integrate(repo, "topic-two", second) == 1
    assert "main_retains_commit_ref_removal_failed_request_not_matched" in capsys.readouterr().err
    assert ledger_lines(repo) == lines
    assert json.loads(gi._lines_file(repo, first).read_text(encoding="utf-8")) == lines
    assert integrate(repo, "topic-two", second) == 1
    assert "; ledger line PRESENT for " in capsys.readouterr().err
    assert_settled(repo, lines)


@pytest.mark.integration
def test_settling_holds_the_slot_only_when_it_may_write(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Taken(Exception):
        pass

    def taken(_repo):
        raise Taken

    def settle(**options) -> gi.Settled:
        with monkeypatch.context() as patch:
            patch.setattr(gi, "IntegrationSlot", taken)
            return gi.settle(repo, "main", "ATC-0001", tip, **options)

    tip = topic(repo, {"a.txt": "a2\n"})
    assert settle() == gi.Settled()
    kill_after_ff(repo, monkeypatch, "topic", tip)
    assert settle(check=True).own[0] == 0
    with pytest.raises(Taken):
        settle()
