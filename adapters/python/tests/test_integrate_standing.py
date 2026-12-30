"""`atc integrate --standing` end to end (docs/WORKFLOW.md § 5, Pre-authorized work)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import git_integrate as gi
import git_preflight as gp
import json_fields
import push
import standing
import verification_start
from standing_setup import TASK, granted, on_main, review, work
from test_git_integrate import (  # noqa: F401  (repo and unreviewed are fixtures)
    OWNER, add_origin, main_tip, publish, refusal, repo, run_git, unreviewed,
)
from test_integrate_reuse import counted, run_count  # noqa: F401  (counted is a fixture)

pytestmark = pytest.mark.integration


@pytest.fixture
def verified(repo: Path, counted, unreviewed: Path, capsys) -> tuple[Path, str, Path, str]:  # noqa: F811
    """A repository with the policy, and a task whose candidate passed and whose review ends with the command: the
    repository, the SHA, the reports directory and the policy's commit."""
    policy = granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    candidate(repo, sha, capsys)
    review(unreviewed, sha)
    return repo, sha, unreviewed, policy


def candidate(repo: Path, sha: str, capsys) -> None:  # noqa: F811
    code = gi.run_candidate(TASK, sha, root=repo.parent)
    said = capsys.readouterr()
    assert code == 0, said.err


def warnings(result: dict) -> list[str]:
    """The warnings of ``result`` but the whitespace one, which the fixture's line endings give on Windows."""
    return [warning for warning in result["warnings"] if not warning.startswith("DIFF_CHECK: ")]


def run(repo: Path, sha: str, *extra: str) -> int:  # noqa: F811
    return gi.main([TASK, "--sha", sha, *extra], root=repo.parent)


def test_a_coordinators_run_integrates_and_records_the_standing_authorization(
        verified, counted, capsys, monkeypatch):  # noqa: F811
    repo, sha, _reports, policy = verified  # noqa: F811
    publish(repo, "main")
    monkeypatch.setattr(verification_start, "claimed", lambda *args, **options: pytest.fail("claims room on the host"))
    runs = run_count(counted[0])
    assert run(repo, sha, "--standing", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("integrate, integrated or RECOVERED", result)
    recorded = {"kind": "standing", "policy_commit": policy, "kinds": ["documents", "everything"],
                "review": f"{TASK}-{sha}-review.md"}
    assert main_tip(repo) == sha and run_count(counted[0]) == runs
    assert result["authority"] == recorded and result["warnings"] == []
    assert gp.read_integrations(repo)[-1]["authority"] == recorded
    assert json.loads(Path(result["evidence_record"]).read_text(encoding="utf-8"))["authority"] == recorded
    push.main(["repo", "--check"], root=repo.parent)
    assert "authority=standing" in capsys.readouterr().out


def test_the_plain_command_still_records_the_owners_words(verified, capsys):
    repo, sha, _reports, _policy = verified  # noqa: F811
    assert run(repo, sha, "--json") == 0
    owner = {"kind": "owner_words", "quote": OWNER}
    assert json.loads(capsys.readouterr().out)["authority"] == owner
    assert gp.read_integrations(repo)[-1]["authority"] == owner


def test_a_rebased_tip_integrates_under_the_reviewed_sha(verified, capsys):
    repo, sha, _reports, _policy = verified  # noqa: F811
    on_main(repo, {"b.txt": "b2\n"})
    run_git(repo, "rebase", "-q", "main", "topic")
    run_git(repo, "switch", "-q", "main")
    tip = run_git(repo, "rev-parse", "topic")
    assert run(repo, sha, "--standing") == 1
    first, hint = refusal(capsys.readouterr().err)
    assert first == "STOP NOT_VERIFIED: no reusable candidate run: NO_RECORD"
    assert hint == f"hint: atc test {TASK} --candidate --sha {sha[:12]}"
    candidate(repo, sha, capsys)
    assert run(repo, sha, "--standing", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert main_tip(repo) == tip and result["authority"]["review"] == f"{TASK}-{sha}-review.md"


def test_a_stopped_run_touches_nothing(verified, capsys):
    repo, sha, _reports, _policy = verified  # noqa: F811
    before = main_tip(repo)
    assert standing.main(["--stop"], root=repo.parent) == 0
    for extra in ([], ["--check"]):
        capsys.readouterr()
        assert run(repo, sha, "--standing", "--json", *extra) == 1
        assert json.loads(capsys.readouterr().out)["refusal"]["reason"] == "STANDING_STOPPED"
    assert main_tip(repo) == before
    assert run(repo, sha) == 0


def test_a_stop_after_the_candidate_exists_leaves_main_where_it_was(verified, capsys, monkeypatch):
    repo, sha, _reports, _policy = verified  # noqa: F811
    before, lines = main_tip(repo), len(gp.read_integrations(repo))
    judged = standing.authority

    def then_stopped(*args, **options):
        found = judged(*args, **options)
        assert standing.main(["--stop"], root=repo.parent) == 0
        capsys.readouterr()
        return found

    monkeypatch.setattr(standing, "authority", then_stopped)
    assert run(repo, sha, "--standing", "--json") == 3
    result = json.loads(capsys.readouterr().out)
    assert (result["refusal"]["reason"], result["authority"]) == ("STANDING_STOPPED", None)
    assert result["refusal"]["hint"] == f"the Owner integrates this one: atc integrate {TASK} --sha {sha}"
    assert (main_tip(repo), len(gp.read_integrations(repo))) == (before, lines)
    assert run_git(repo, "for-each-ref", gi.CANDIDATE_REFS) == ""


def test_a_run_that_moved_main_keeps_its_authority_when_the_ledger_fails(verified, capsys, monkeypatch):
    repo, sha, _reports, _policy = verified  # noqa: F811

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(gi, "_record_integration", fail)
    assert run(repo, sha, "--standing", "--json") == 3
    result = json.loads(capsys.readouterr().out)
    assert (result["refusal"]["reason"], result["authority"]["kind"]) == ("LEDGER_WRITE_FAILED", "standing")
    assert main_tip(repo) == sha


def test_a_stopped_run_leaves_an_interrupted_integration_to_the_next(verified, capsys, monkeypatch):
    repo, sha, _reports, _policy = verified  # noqa: F811
    written = gi._write_lines
    monkeypatch.setattr(gi, "_write_lines", lambda *args: pytest.exit("interrupted"))
    with pytest.raises(pytest.exit.Exception):
        run(repo, sha, "--standing")
    monkeypatch.setattr(gi, "_write_lines", written)
    lines = len(gp.read_integrations(repo))
    assert main_tip(repo) == sha
    standing.main(["--stop"], root=repo.parent)
    assert run(repo, sha, "--standing") == 1
    assert len(gp.read_integrations(repo)) == lines
    capsys.readouterr()
    assert run(repo, sha, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["verdict"], result["authority"]["kind"]) == ("RECOVERED", "standing")
    assert gp.read_integrations(repo)[-1]["authority"]["kind"] == "standing"


def test_a_check_that_would_proceed_names_the_authorization(verified, capsys):
    repo, sha, _reports, _policy = verified  # noqa: F811
    before = main_tip(repo)
    assert run(repo, sha, "--standing", "--check", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    json_fields.held("integrate --check, it would proceed", result)
    assert (result["authority"]["kind"], warnings(result), result["verification_reuse"]) == ("standing", [], "REUSED")
    assert run(repo, sha, "--standing", "--check") == 0
    assert "authority=standing" in capsys.readouterr().out and main_tip(repo) == before


def test_the_reviewers_check_before_the_verdict_file_exists_warns(verified, capsys):
    repo, sha, reports, _policy = verified  # noqa: F811
    (reports / f"{TASK}-{sha}-review.md").unlink()
    warning = f"NO_PASS_REVIEW: no review names {sha} yet; the other conditions were checked"
    assert run(repo, sha, "--standing", "--check", "--json") == 0
    said = capsys.readouterr()
    result = json.loads(said.out)
    assert warnings(result) == [warning] and result["authority"]["review"] is None
    assert f"WARNING {warning}\n" in said.err
    assert gi.main([TASK, "--standing", "--check", "--json"], root=repo.parent) == 0
    [own] = warnings(json.loads(capsys.readouterr().out))
    assert own.startswith("NO_PASS_REVIEW: no PASS review report names a SHA")


def test_a_refused_run_prints_no_authority(repo, unreviewed, capsys):  # noqa: F811
    sha = work(repo, {"docs/a.md": "a\n"})
    review(unreviewed, sha)
    before = main_tip(repo)
    assert run(repo, sha, "--standing", "--json") == 1
    result = json.loads(capsys.readouterr().out)
    assert (result["authority"], result["refusal"]["reason"]) == (None, "NOT_PREAUTHORIZED")
    assert main_tip(repo) == before


def test_a_run_without_a_reusable_candidate_waits_for_no_room_on_the_host(repo, unreviewed, capsys, monkeypatch):  # noqa: F811
    granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    review(unreviewed, sha)
    monkeypatch.setattr(verification_start, "claimed", lambda *args, **options: pytest.fail("claims room on the host"))
    assert run(repo, sha, "--standing") == 1
    assert refusal(capsys.readouterr().err)[0].startswith("STOP NOT_VERIFIED: ")


def test_a_refused_check_keeps_its_preflight_and_warnings(repo, unreviewed, capsys):  # noqa: F811
    granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    assert run(repo, sha, "--standing", "--check", "--json") == 1
    result = json.loads(capsys.readouterr().out)
    assert (result["authority"], result["refusal"]["reason"]) == (None, "NOT_VERIFIED")
    assert result["preflight"]["verdict"] == "FF"
    assert warnings(result) == [f"NO_PASS_REVIEW: no review names {sha} yet; the other conditions were checked"]
