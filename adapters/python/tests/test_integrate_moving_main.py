"""`atc integrate` against a moving main: fetch first, rebase with approval carry-over, the push listing.

Each test runs a sandbox repository with a bare `origin` beside it.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import atc_cli
import git_history
import git_integrate as gi
import json_fields
import git_preflight as gp
import task_records
from test_git_integrate import (  # noqa: F401  (repo is a fixture)
    OWNER, REPORT, add_origin, assert_settled, commit, declare_verifier, evidence_dir, integrate, kill_after_ff, main_tip,
    publish, refusal, repo, report_command, run_git, task_at, task_id, task_record, topic,
)

pytestmark = pytest.mark.integration


def marker_verifier(marker: Path) -> str:
    """A verifier that leaves ``marker`` behind, so a test can tell whether it ran."""
    return json.dumps([sys.executable, "-c", f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"])


def other_clone(repo: Path) -> Path:
    """A second clone of origin, standing in for another machine or a cloud writer."""
    other = repo.parent / "other"
    if not other.exists():
        subprocess.run(["git", "clone", "-q", str(add_origin(repo)), str(other)], capture_output=True, check=True)
    return other


def push_from_other(repo: Path, path: str, content: str) -> str:
    other = other_clone(repo)
    run_git(other, "pull", "-q", "--ff-only")
    sha = commit(other, path, content)
    run_git(other, "push", "-q", "origin", "main")
    return sha


def records(repo: Path) -> list[dict]:
    path = repo / ".git" / "atc" / "integrations.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def short(sha: str) -> str:
    """A SHA as human output prints it."""
    return sha[:12]


def run(repo: Path, reviewed: str, *extra: str) -> int:
    """`atc integrate ID --sha reviewed`; a branch tip past a rebase is the rebased SHA the run carries over to."""
    return gi.main([task_at(repo, reviewed), "--sha", reviewed, *extra], root=repo.parent)


def rebase(repo: Path, branch: str, onto: str = "main") -> str:
    run_git(repo, "switch", "-q", branch)
    run_git(repo, "rebase", "-q", onto)
    tip = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "switch", "-q", "main")
    return tip


# Fetch first


def test_main_behind_origin_stops_before_the_verifier(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    marker = tmp_path / "ran"
    declare_verifier(repo, marker_verifier(marker))
    publish(repo, "main")
    tip = topic(repo, {"a.txt": "a2\n"})
    remote = push_from_other(repo, "c.txt", "c\n")
    before = main_tip(repo)
    assert run(repo, tip, "--check") == 1
    assert refusal(capsys.readouterr().err)[0].startswith("STOP MAIN_BEHIND_ORIGIN: ")
    assert run(repo, tip, "--json") == 1
    err = capsys.readouterr().err
    first, after = refusal(err)
    assert first == f"STOP MAIN_BEHIND_ORIGIN: local main {before} is 1 commits behind origin/main {remote}"
    assert after.startswith("hint: fast-forward local main to origin/main")
    assert not marker.exists()
    assert main_tip(repo) == before


def test_main_diverged_from_origin_stops_with_both_counts(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    publish(repo, "main")
    tip = topic(repo, {"a.txt": "a2\n"})
    local = commit(repo, "d.txt", "d\n")
    remote = push_from_other(repo, "c.txt", "c\n")
    assert run(repo, tip) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first == (
        f"STOP MAIN_DIVERGED_FROM_ORIGIN: local main {short(local)} has 1 commits origin/main lacks, "
        f"and origin/main {short(remote)} has 1 commits local main lacks"
    )
    assert after.startswith("hint: the Owner decides how the local-only main commits reach origin")
    assert main_tip(repo) == local


def test_a_failed_fetch_stops(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    run_git(repo, "remote", "add", "origin", str(tmp_path / "missing.git"))
    before = main_tip(repo)
    assert run(repo, tip) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP FETCH_FAILED: git fetch origin failed")
    assert after == "hint: restore access to origin (network, credentials), then run again"
    assert main_tip(repo) == before


def test_local_main_ahead_of_origin_integrates(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    publish(repo, "main")
    first = topic(repo, {"a.txt": "a2\n"}, branch="first")
    assert run(repo, first) == 0
    second = topic(repo, {"b.txt": "b2\n"}, branch="second")
    assert run(repo, second) == 0
    assert main_tip(repo) == second


# An unpublished topic on a stale base


def test_an_unpublished_compatible_topic_requires_a_rebase(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    marker = tmp_path / "ran"
    declare_verifier(repo, marker_verifier(marker))
    tip = topic(repo, {"a.txt": "a2\n"})
    base = commit(repo, "c.txt", "c\n")
    assert run(repo, tip) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP REBASE_REQUIRED: main advanced by 1 commits since the topic's base ")
    assert f"rebase the topic onto main {short(base)}" in first
    assert after.startswith("hint: rebase the unpublished topic onto main, then run again;")
    assert not marker.exists()
    assert main_tip(repo) == base


@pytest.mark.parametrize(("setup", "reason", "next_start"), [
    ("overlap", "OVERLAP", "hint: rebase the unpublished topic onto main, then run again;"),
    ("conflict", "CONFLICT", "hint: rebase the unpublished topic onto main and resolve the conflicts"),
])
def test_unpublished_overlap_and_conflict_name_the_rebase(
    repo: Path, capsys: pytest.CaptureFixture[str], setup: str, reason: str, next_start: str,
) -> None:
    if setup == "overlap":
        commit(repo, "a.txt", "1\n2\n3\n4\n5\n6\n7\n8\n9\n")
        tip = topic(repo, {"a.txt": "one\n2\n3\n4\n5\n6\n7\n8\n9\n"})
        commit(repo, "a.txt", "1\n2\n3\n4\n5\n6\n7\n8\nnine\n")
    else:
        tip = topic(repo, {"a.txt": "topic\n"})
        commit(repo, "a.txt", "main\n")
    assert run(repo, tip) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith(f"STOP {reason}: ")
    assert after.startswith(next_start)


def stale_two_commit_topic(repo: Path) -> tuple[str, str]:
    """An unpublished two-commit topic, and main advanced by one commit on another file."""
    reviewed = topic(repo, {"a.txt": "a2\n", "d.txt": "d\n"})
    between = commit(repo, "c.txt", "c\n")
    return reviewed, between


def test_a_clean_rebase_carries_the_approval_over(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, report_command(json.dumps(REPORT)))
    reviewed, between = stale_two_commit_topic(repo)
    rebased = rebase(repo, "topic")
    assert run(repo, reviewed, "--check") == 0
    assert capsys.readouterr().out.rstrip().endswith(f"carried_from={short(reviewed)} reuse=NO_RECORD")
    assert run(repo, reviewed[:12], "--check") == 0
    assert capsys.readouterr().out.rstrip().endswith(f"carried_from={short(reviewed)} reuse=NO_RECORD")
    assert run(repo, reviewed, "--check", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    json_fields.held("integrate or test --candidate, the review carried over", data)
    carried = data["carried_over"]
    assert (carried["carried_over_from"], data["reviewed_sha"], carried["commit_count"]) == (reviewed, rebased, 2)
    assert len(carried["main_between"]) == 1 and carried["main_between"][0].startswith(between)
    assert run(repo, reviewed) == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(f"FF repo main {short(between)} -> {short(rebased)} task=")
    assert f" carried_from={short(reviewed)} log " in lines[0]
    assert main_tip(repo) == rebased
    assert (records(repo)[-1]["reviewed"], records(repo)[-1]["carried_over_from"]) == (rebased, reviewed)
    assert (records(repo)[-1]["task"], records(repo)[-1]["authority"]) == ("ATC-0001", {"kind": "owner_words", "quote": OWNER})
    evidence = json.loads((evidence_dir(repo) / f"{rebased}.json").read_text(encoding="utf-8"))
    assert (evidence["reviewed"], evidence["carried_over_from"], evidence["verdict"]) == (rebased, reviewed, "FF")


def test_a_carried_over_rebase_still_runs_the_verifier(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    declare_verifier(repo, json.dumps([sys.executable, "-c", "import sys; sys.exit(5)"]))
    reviewed, between = stale_two_commit_topic(repo)
    rebased = rebase(repo, "topic")
    assert run(repo, reviewed) == 3
    assert refusal(capsys.readouterr().err)[0].startswith(f"STOP VERIFICATION_FAILED: candidate verification failed for {short(rebased)}")
    assert main_tip(repo) == between


def commit_with_record(repo: Path, path: str, content: str, branch: str) -> str:
    """Commit ``path`` with the record of ``branch``, so the commit still binds its task."""
    (repo / ".atc" / "tasks").mkdir(parents=True, exist_ok=True)
    record = f".atc/tasks/{task_id(branch)}.yaml"
    (repo / record).write_text(task_record(branch), encoding="utf-8")
    (repo / path).write_text(content, encoding="utf-8")
    run_git(repo, "add", "--", record, path)
    run_git(repo, "commit", "-q", "-m", f"edit {path}")
    return run_git(repo, "rev-parse", "HEAD")


def amended(repo: Path) -> tuple[str, str]:
    reviewed, _ = stale_two_commit_topic(repo)
    run_git(repo, "switch", "-q", "-C", "topic", "main")
    commit_with_record(repo, "a.txt", "a2\n", "topic")
    commit(repo, "d.txt", "d changed\n")
    run_git(repo, "switch", "-q", "main")
    return reviewed, run_git(repo, "rev-parse", "topic")


def squashed(repo: Path) -> tuple[str, str]:
    reviewed, _ = stale_two_commit_topic(repo)
    rebase(repo, "topic")
    run_git(repo, "switch", "-q", "topic")
    run_git(repo, "reset", "-q", "--soft", "HEAD~2")
    run_git(repo, "commit", "-q", "-m", "squashed")
    run_git(repo, "switch", "-q", "main")
    return reviewed, run_git(repo, "rev-parse", "topic")


def reordered(repo: Path) -> tuple[str, str]:
    reviewed, _ = stale_two_commit_topic(repo)
    first, second = run_git(repo, "rev-list", "--reverse", f"{reviewed}~2..{reviewed}").split()
    run_git(repo, "switch", "-q", "-C", "topic", "main")
    run_git(repo, "cherry-pick", second, first)
    run_git(repo, "switch", "-q", "main")
    return reviewed, run_git(repo, "rev-parse", "topic")


def onto_old_main(repo: Path) -> tuple[str, str]:
    reviewed, between = stale_two_commit_topic(repo)
    rebased = rebase(repo, "topic")
    commit(repo, "e.txt", "e\n")
    # Published, so the preflight admits it as NO_FF and the carry-over check decides.
    publish(repo, "topic")
    return reviewed, rebased


def published_reviewed(repo: Path) -> tuple[str, str]:
    reviewed, _ = stale_two_commit_topic(repo)
    publish(repo, f"{reviewed}:refs/heads/topic")
    return reviewed, rebase(repo, "topic")


@pytest.mark.parametrize(("setup", "detail"), [
    (amended, "commit 2: patch-id of "),
    (squashed, "has 2 commits, the rebased range "),
    (reordered, "commit 1: patch-id of "),
    (onto_old_main, "the rebased tip is not based on main "),
    (published_reviewed, "the reviewed SHA is published at origin/topic"),
])
def test_a_rebase_that_is_not_equivalent_is_refused(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], setup, detail: str,
) -> None:
    marker = tmp_path / "ran"
    declare_verifier(repo, marker_verifier(marker))
    reviewed, rebased = setup(repo)
    before = main_tip(repo)
    assert run(repo, reviewed) == 1
    first, after = refusal(capsys.readouterr().err)
    assert first.startswith("STOP CARRY_OVER_REFUSED: ")
    assert detail in first
    assert first.endswith(f"the approval for {short(reviewed)} does not carry over to {short(rebased)}")
    assert after == "hint: the rebased tip needs a fresh review; integrate the SHA that review names"
    assert not marker.exists()
    assert main_tip(repo) == before


# Closed records and designs that main removed first

RECORDS = (".atc/tasks/ATC-0801.yaml", ".atc/tasks/ATC-0802.yaml")
DESIGNS = "docs/design"
DESIGN = f"{DESIGNS}/ATC-0801.md"
CLOSED = (*RECORDS, DESIGN)
# Paths near the two shapes `atc task create` removes.
NEAR = (f"{DESIGNS}/notes.md", f"{DESIGNS}/old/ATC-0801.md", f"{DESIGNS}/ATC-0801.yaml", ".atc/tasks/ATC-0801.md",
        "ATC-0801.yaml")


def without(*paths: str) -> dict[str, None]:
    return dict.fromkeys(paths)


def on_main(repo: Path, files: dict[str, str | None]) -> str:
    sha, = git_history.import_commits(repo, "main", [git_history.Commit(files, "edit main")], start="main")
    run_git(repo, "reset", "-q", "--hard")
    return sha


def opened(repo: Path, *commits: dict[str, str | None], branch: str = "topic") -> str:
    """``branch`` from main with ``commits``, the first of which also adds its record, as `atc task create` does."""
    first, *rest = commits
    record = {f".atc/tasks/{task_id(branch)}.yaml": task_record(branch)}
    return git_history.import_commits(repo, branch, [
        git_history.Commit(files, "edit") for files in ({**record, **first}, *rest)], start="main")[-1]


def rewritten(repo: Path, *commits: dict[str, str | None]) -> str:
    """`topic` made anew from main with ``commits``, in place of a rebase."""
    run_git(repo, "branch", "-q", "-D", "topic")
    return opened(repo, *commits)


@pytest.fixture
def closed(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    """``repo`` with the files of two closed tasks on main, each of its own text, so none reads as a renamed copy."""
    monkeypatch.setattr(task_records, "is_finished", lambda _repo, task: task in ("ATC-0801", "ATC-0802"))
    on_main(repo, {path: "".join(f"{path} {line}\n" for line in range(9)) for path in (*CLOSED, *NEAR)})
    return repo


def test_two_topics_that_remove_the_same_closed_records_need_one_review_each(
        closed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = opened(closed, without(*CLOSED), {"a.txt": "a2\n"}, branch="first")
    reviewed = opened(closed, without(*CLOSED), {"b.txt": "b2\n"})
    assert integrate(closed, "first", first) == 0
    rebased = rebase(closed, "topic")
    assert run_git(closed, "diff", "--name-only", "--diff-filter=D", "main", rebased) == ""
    capsys.readouterr()
    assert run(closed, reviewed, "--check") == 0
    assert f" carried_from={short(reviewed)} " in capsys.readouterr().out
    assert run(closed, reviewed) == 0
    assert main_tip(closed) == rebased
    assert (records(closed)[-1]["reviewed"], records(closed)[-1]["carried_over_from"]) == (rebased, reviewed)


@pytest.mark.parametrize("gone", [RECORDS, RECORDS[:1], (DESIGN,), CLOSED])
def test_a_review_carries_over_whichever_closed_files_main_removed(closed: Path, gone: tuple[str, ...]) -> None:
    reviewed = opened(closed, {**without(*CLOSED), "a.txt": "a2\n"}, {"b.txt": "b2\n"})
    main = on_main(closed, without(*gone))
    rebased = rebase(closed, "topic")
    assert set(run_git(closed, "diff", "--name-only", "--diff-filter=D", main, rebased).split()) == {*CLOSED} - {*gone}
    assert gi.carry_over(closed, "main", reviewed, rebased, main)["carried_over_from"] == reviewed


@pytest.mark.parametrize(("reviewed_makes", "main_makes", "rebased_makes"), [
    *(pytest.param([without(*CLOSED, path)], without(*CLOSED, path), [{}], id=f"lost removal of {path}")
      for path in ("b.txt", *NEAR)),
    pytest.param([{RECORDS[0]: "changed\n"}], without(RECORDS[0]), [{}], id="lost change of a record"),
    pytest.param([without(*RECORDS)], without(RECORDS[0]), [{}], id="lost removal of a record main holds"),
    pytest.param([without(RECORDS[0])], without(RECORDS[0]), [without(RECORDS[1])], id="added removal"),
    pytest.param([{**without(*CLOSED), "a.txt": "a2\n"}], without(*CLOSED), [{"a.txt": "a3\n"}],
                 id="lost removal and another change"),
    pytest.param([{**without(*CLOSED), "a.txt": "a2\n"}], without(*CLOSED), [{}],
                 id="lost removal and a lost change"),
])
def test_a_commit_that_lacks_or_adds_anything_else_is_refused(
        closed: Path, reviewed_makes: list[dict], main_makes: dict, rebased_makes: list[dict]) -> None:
    reviewed = opened(closed, *reviewed_makes)
    main = on_main(closed, main_makes)
    rebased = rewritten(closed, *rebased_makes)
    with pytest.raises(gi.Refused) as refused:
        gi.carry_over(closed, "main", reviewed, rebased, main)
    assert refused.value.token == "CARRY_OVER_REFUSED"
    assert f"commit 1: patch-id of {rebased} " in refused.value.detail


def test_a_commit_left_with_no_change_is_refused(closed: Path) -> None:
    reviewed = opened(closed, {"a.txt": "a2\n"}, without(*CLOSED))
    main = on_main(closed, without(*CLOSED))
    rebased = rewritten(closed, {"a.txt": "a2\n"}, {})
    with pytest.raises(gi.Refused) as refused:
        gi.carry_over(closed, "main", reviewed, rebased, main)
    assert f"commit 2: patch-id of {rebased} (empty) differs from {reviewed} " in refused.value.detail


def test_a_refused_carry_over_prints_the_refusals_verdict(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    reviewed, _rebased = squashed(repo)
    assert atc_cli.main(["--root", str(repo.parent), "integrate", "ATC-0001", "--sha", reviewed, "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert (data["verdict"], data["refusal"]["verdict"], data["refusal"]["reason"]) == (
        "STOP", "STOP", "CARRY_OVER_REFUSED")
    assert (data["reason"], data["check"]) == ("FAST_FORWARD", False)


def test_a_conflicting_replay_is_refused_even_when_the_patch_ids_match(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    reviewed = topic(repo, {"a.txt": "topic\n"})
    commit(repo, "a.txt", "main\n")
    run_git(repo, "switch", "-q", "-C", "topic", "main")
    commit_with_record(repo, "a.txt", "topic\n", "topic")
    run_git(repo, "switch", "-q", "main")
    monkeypatch.setattr(gi, "_patch_ids", lambda _repo, commits: ["same"] * len(commits))
    assert run(repo, reviewed) == 1
    first, _ = refusal(capsys.readouterr().err)
    assert first.startswith(f"STOP CARRY_OVER_REFUSED: replaying {short(reviewed)} onto main conflicts in a.txt")


# A published topic


def test_a_published_topic_merges_and_keeps_the_reviewed_sha(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    publish(repo, "main")
    reviewed = topic(repo, {"a.txt": "a2\n"})
    publish(repo, "topic")
    remote = push_from_other(repo, "c.txt", "c\n")
    run_git(repo, "fetch", "-q", "origin")
    run_git(repo, "merge", "-q", "--ff-only", remote)
    assert run(repo, reviewed) == 0
    assert run_git(repo, "rev-parse", "main^1", "main^2").split() == [remote, reviewed]
    assert run_git(repo, "rev-parse", "topic", "origin/topic").split() == [reviewed, reviewed]
    assert capsys.readouterr().out.startswith(f"NO_FF repo main {short(remote)} -> ")


def test_a_published_overlap_keeps_the_reconcile_step(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    commit(repo, "a.txt", "1\n2\n3\n4\n5\n6\n7\n8\n9\n")
    tip = topic(repo, {"a.txt": "one\n2\n3\n4\n5\n6\n7\n8\n9\n"})
    publish(repo, "topic")
    commit(repo, "a.txt", "1\n2\n3\n4\n5\n6\n7\n8\nnine\n")
    assert run(repo, tip) == 1
    assert refusal(capsys.readouterr().err)[1] == f"hint: {gp.NEXT['OVERLAP']}"


def test_a_killed_carry_over_is_recovered_by_the_same_command(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    approved = topic(repo, {"a.txt": "a2\n"})
    commit(repo, "c.txt", "c\n")
    rebased = rebase(repo, "topic")
    lines = kill_after_ff(repo, monkeypatch, "topic", approved)
    assert [(line["reviewed"], line["carried_over_from"]) for line in lines] == [(rebased, approved)]
    capsys.readouterr()
    assert integrate(repo, "topic", approved) == 0
    assert capsys.readouterr().out.startswith("RECOVERED repo main ")
    assert_settled(repo, lines)
