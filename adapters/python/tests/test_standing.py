"""The Owner's standing authorization: which condition refuses a range, and `atc standing` (docs/WORKFLOW.md § 5,
Pre-authorized work)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

import pytest

import close_out
import git_integrate as gi
import globs
import hook_state
import json_fields
import standing
import task_records
from integration_stop import Refused
from integration_target import Target
from standing_setup import POLICY, TASK, granted, on_main, review, work
from test_git_integrate import main_tip, repo, run_git, task_record, topic, unreviewed  # noqa: F401  (fixtures)

pytestmark = pytest.mark.integration
SHA = "a" * 40
ROOT = Path(__file__).resolve().parents[3]


def target(repo: Path, sha: str) -> Target:  # noqa: F811
    request = gi.target_args(TASK, sha, repo.parent, check=False, standing=True)
    return gi.resolve(request, repo.parent)


def judge(repo: Path, sha: str, reuse: str = "REUSED", **options) -> dict:  # noqa: F811
    return standing.authority(target(repo, sha), reuse, **options)


def refused(repo: Path, sha: str, reuse: str = "REUSED", **options) -> Refused:  # noqa: F811
    with pytest.raises(Refused) as caught:
        judge(repo, sha, reuse, **options)
    assert caught.value.code == 1
    return caught.value


def owners(sha: str) -> str:
    return f"the Owner integrates this one: atc integrate {TASK} --sha {sha}"


@pytest.fixture
def reports(unreviewed: Path) -> Path:  # noqa: F811
    return unreviewed


def test_a_range_within_the_kinds_is_authorized_and_names_what_authorized_it(repo, reports):  # noqa: F811
    commit = granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha)
    assert judge(repo, sha) == {"kind": "standing", "policy_commit": commit, "kinds": ["documents", "everything"],
                                "review": f"{TASK}-{sha}-review.md"}


def test_the_kinds_named_are_those_a_path_fell_under(repo, reports):  # noqa: F811
    granted(repo)
    sha = work(repo, {"src/a.py": "a\n"})
    review(reports, sha)
    assert judge(repo, sha)["kinds"] == ["everything"]


# The policy


def test_a_project_without_the_file_has_no_authorization(repo, reports):  # noqa: F811
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha)
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail, refusal.hint) == (
        "NOT_PREAUTHORIZED", "main holds no policies/standing-integration.yaml", owners(sha))


def test_a_policy_only_in_the_range_is_not_read(repo, reports):  # noqa: F811
    sha = work(repo, {"docs/a.md": "a\n", "policies/standing-integration.yaml": POLICY})
    review(reports, sha)
    assert refused(repo, sha).detail == "main holds no policies/standing-integration.yaml"


def test_an_invalid_policy_authorizes_nothing(repo, reports):  # noqa: F811
    granted(repo, POLICY + "later: true\n")
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha)
    refusal = refused(repo, sha)
    assert refusal.token == "POLICY_INVALID" and "'later' was unexpected" in refusal.detail
    assert refusal.hint == ("correct policies/standing-integration.yaml on main; until then the Owner integrates: "
                            f"atc integrate {TASK} --sha {sha}")


def test_a_policy_that_is_not_utf_8_authorizes_nothing_and_is_named(repo, reports, capsys):  # noqa: F811
    path = repo / standing.POLICY
    path.parent.mkdir()
    path.write_bytes(b"version: 1\n# \xff\n")
    on_main(repo, {})
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha)
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail) == ("POLICY_INVALID", f"{standing.POLICY} is not UTF-8")
    assert standing.main([], root=repo.parent) == 0
    assert f"  repo: not in force, {standing.POLICY} is not UTF-8" in capsys.readouterr().out


@pytest.mark.parametrize("kind", [None, "standing", "sync"])
def test_a_policy_that_no_run_of_the_owner_brought_authorizes_nothing(repo, reports, kind):  # noqa: F811
    commit = on_main(repo, {"policies/standing-integration.yaml": POLICY}, kind)
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha)
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail) == (
        "NOT_PREAUTHORIZED", f"{commit}, the last change of policies/standing-integration.yaml, comes from no "
                             "integration the Owner ran")


def test_a_later_change_by_hand_ends_what_the_owner_granted(repo, reports):  # noqa: F811
    granted(repo)
    commit = on_main(repo, {"policies/standing-integration.yaml": POLICY + "# wider\n"}, None)
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha)
    assert refused(repo, sha).detail.startswith(f"{commit}, the last change of ")


# The range


def test_a_range_of_records_only_is_the_owners(repo, reports):  # noqa: F811
    granted(repo)
    sha = work(repo, {})
    review(reports, sha)
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail) == ("NOT_PREAUTHORIZED", "the range changes only task records")


@pytest.mark.parametrize(("level", "detail"), [
    ("strict", "the task is strict"),
    (None, f"the record of {TASK} names no test level"),
])
def test_a_strict_task_or_one_without_a_level_is_the_owners(repo, reports, level, detail):  # noqa: F811
    granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"}, level)
    review(reports, sha)
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail, refusal.hint) == ("NOT_PREAUTHORIZED", detail, owners(sha))


def test_a_range_that_lowers_the_level_main_holds_is_the_owners(repo, reports):  # noqa: F811
    granted(repo)
    on_main(repo, {f".atc/tasks/{TASK}.yaml": task_record("topic") + "tests: strict\n"})
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha)
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail) == ("NOT_PREAUTHORIZED", "the task is strict in main's copy of its record")


@pytest.mark.parametrize("files", [{"a.txt": None}, {"a.txt": None, "docs/a.txt": "a\n"}], ids=["deleted", "renamed"])
def test_a_range_that_removes_a_file_is_the_owners(repo, reports, files):  # noqa: F811
    granted(repo)
    sha = work(repo, files)
    review(reports, sha)
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail) == ("NOT_PREAUTHORIZED", "the range removes a.txt")


DESIGN = f"{task_records.DESIGN_DIR}/ATC-0800.md"
CLOSED = {".atc/tasks/ATC-0800.yaml": "task_id: ATC-0800\nbranch: old\n", DESIGN: "design\n"}


def test_removing_the_record_and_design_of_a_closed_task_needs_no_owner(repo, reports, monkeypatch):  # noqa: F811
    on_main(repo, CLOSED)
    granted(repo, POLICY.replace('["**"]', '["src/**"]').replace('["docs/**"]', '["docs/*.md"]'))
    monkeypatch.setattr(task_records, "is_finished", lambda repo, task: task == "ATC-0800")
    sha = work(repo, {"docs/a.md": "a\n", **dict.fromkeys(CLOSED)})
    review(reports, sha)
    assert judge(repo, sha)["kinds"] == ["documents"]


def test_removing_the_design_of_an_open_task_is_the_owners(repo, reports, monkeypatch):  # noqa: F811
    on_main(repo, CLOSED)
    granted(repo)
    monkeypatch.setattr(task_records, "is_finished", lambda repo, task: False)
    sha = work(repo, {"docs/a.md": "a\n", DESIGN: None})
    review(reports, sha)
    assert refused(repo, sha).detail == f"the range removes {DESIGN}"


# Each fixed glob, by a path only it matches.
FIXED = {
    "policies/**": "policies/x/hard-deny.yaml", "generated/enforcement/**": "generated/enforcement/x/y.json",
    "scripts/git-hooks/**": "scripts/git-hooks/pre-push", ".claude/settings*.json": ".claude/settings.local.json",
    ".claude/hooks/**": ".claude/hooks/x.py", ".codex/**": ".codex/rules/x", "**/AGENTS.md": "docs/x/AGENTS.md",
    "**/CLAUDE.md": "docs/CLAUDE.md", ".github/**": ".github/workflows/ci.yml",
    "atc-manifest.yaml": "atc-manifest.yaml", ".atc/**": ".atc/governance/CORE.md",
}


def test_every_fixed_glob_has_a_case():
    assert set(FIXED) == set(standing.OWNER_PATHS)


@pytest.mark.parametrize("path", [*FIXED.values(), "verify.json", ".GitHub/Workflows/ci.yml", ".atc/tasks/ATC-0801.yaml"])
def test_a_fixed_path_is_the_owners_whatever_the_file_says(repo, reports, path):  # noqa: F811
    granted(repo)
    content = "task_id: ATC-0801\nauthority: {push_topic: false, integrate_main: false, push_main: false, deploy: false}\n"
    sha = work(repo, {"docs/a.md": "a\n", path: content})
    review(reports, sha)
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail) == ("NOT_PREAUTHORIZED", f"always the Owner's: {path}")


@pytest.mark.parametrize("path", ["src/Billing/a.py", "SRC/billing/a.py"])
def test_the_projects_owner_paths_win_over_a_kind_in_any_case(repo, reports, path):  # noqa: F811
    granted(repo)
    sha = work(repo, {path: "a\n"})
    review(reports, sha)
    assert refused(repo, sha).detail == f"always the Owner's: {path}"


def test_an_argv_file_named_with_a_dot_is_the_owners(repo, reports):  # noqa: F811
    granted(repo)
    text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert text.count("verify.json") == 1
    on_main(repo, {"AGENTS.md": text.replace("verify.json", "./verify.json")})
    sha = work(repo, {"docs/a.md": "a\n", "verify.json": "[]\n"})
    review(reports, sha)
    assert refused(repo, sha).detail == "always the Owner's: verify.json"


def test_a_moved_submodule_under_an_owner_path_is_seen_though_its_configuration_ignores_it(repo, reports):  # noqa: F811
    granted(repo)
    on_main(repo, {".gitmodules": '[submodule "s"]\n\tpath = policies/s\n\turl = ./s\n\tignore = all\n'})
    (repo / "policies/s").mkdir()

    def pin(commit: str) -> None:
        run_git(repo, "update-index", "--add", "--cacheinfo", f"160000,{commit},policies/s")
        run_git(repo, "commit", "-q", "--allow-empty", "-m", "pin s")
    pin("1" * 40)
    work(repo, {"docs/a.md": "a\n"})
    run_git(repo, "switch", "-q", "topic")
    pin("2" * 40)
    sha = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "switch", "-q", "main")
    review(reports, sha)
    assert "policies/s" not in run_git(repo, "diff", "--name-only", "main", sha)
    assert refused(repo, sha).detail == "always the Owner's: policies/s"


def test_a_line_break_in_a_name_takes_no_path_out_of_an_owner_glob():
    assert standing._is_owners("policies/a\nb", ["policies/**"])


def test_a_path_in_no_kind_is_the_owners_and_the_rest_are_counted(repo, reports):  # noqa: F811
    granted(repo, POLICY.replace('["**"]', '["src/**"]'))
    sha = work(repo, {"docs/a.md": "a\n", **{f"new/{n}": "x\n" for n in range(7)}})
    review(reports, sha)
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail) == (
        "NOT_PREAUTHORIZED", "in no pre-authorized kind: new/0, new/1, new/2, new/3, new/4 and 2 more")


def test_a_kind_is_compared_with_case(repo, reports):  # noqa: F811
    granted(repo, POLICY.replace('["**"]', '["Guide/**"]'))
    sha = work(repo, {"guide/a.md": "a\n"})
    review(reports, sha)
    assert refused(repo, sha).detail == "in no pre-authorized kind: guide/a.md"


# The review and the candidate run


def test_no_review_is_no_authorization(repo, reports):  # noqa: F811
    granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail, refusal.hint) == (
        "NO_PASS_REVIEW", f"{TASK} has no review", f"the reviewer's PASS on {sha} comes first")


@pytest.mark.parametrize("first", ["FAIL", "CONDITIONAL PASS", "Reviewed"])
def test_a_review_without_an_unconditional_pass_stops_the_run(repo, reports, first):  # noqa: F811
    granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha, first)
    refusal = refused(repo, sha)
    said = "no verdict" if first == "Reviewed" else first
    assert (refusal.token, refusal.detail) == (
        "NO_PASS_REVIEW", f"the newest review of {TASK} is {TASK}-{sha}-review.md, {said}")
    assert refused(repo, sha, check=True).token == "NO_PASS_REVIEW"


@pytest.mark.parametrize("first", ["FAIL", "PASS"])
def test_a_later_review_of_another_commit_ends_the_pass(repo, reports, first):  # noqa: F811
    granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha, age=60)
    review(reports, SHA, first)
    assert refused(repo, sha).detail == f"the newest review of {TASK} is {TASK}-{SHA}-review.md, {first}"


def test_an_unreadable_newest_review_is_no_pass(repo, reports):  # noqa: F811
    granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha, age=60)
    (reports / f"{TASK}-{SHA}-review.md").write_bytes(b"\xff\xfe\xff")
    assert refused(repo, sha).detail == f"the newest review of {TASK} is {TASK}-{SHA}-review.md, no verdict"
    assert close_out.latest_pass_review(TASK, dict(os.environ))[0] == sha


@pytest.mark.parametrize("last", ["atc integrate {task} --sha {sha}", "atc integrate {task} --sha {short} --standing",
                                  "atc integrate {task} --sha {sha} --standing --check"])
def test_a_review_that_does_not_end_with_the_standing_command_leaves_it_to_the_owner(repo, reports, last):  # noqa: F811
    granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha, last=last.format(task=TASK, sha=sha, short=sha[:12]))
    refusal = refused(repo, sha)
    assert (refusal.token, refusal.detail) == (
        "NOT_PREAUTHORIZED", f"the last line of {TASK}-{sha}-review.md is not the --standing command")


def test_without_a_reusable_candidate_run_nothing_is_integrated(repo, reports):  # noqa: F811
    granted(repo)
    sha = work(repo, {"docs/a.md": "a\n"})
    review(reports, sha)
    refusal = refused(repo, sha, "NO_RECORD")
    assert (refusal.token, refusal.detail, refusal.hint) == (
        "NOT_VERIFIED", "no reusable candidate run: NO_RECORD", f"atc test {TASK} --candidate --sha {sha}")


def test_a_check_before_the_review_warns_and_judges_the_rest(repo, reports):  # noqa: F811
    granted(repo)
    review(reports, SHA, "FAIL")
    sha = work(repo, {"docs/a.md": "a\n"})
    found = target(repo, sha)
    assert standing.authority(found, "REUSED", check=True)["review"] is None
    assert found.warnings == [f"NO_PASS_REVIEW: no review names {sha} yet; the other conditions were checked"]
    assert refused(repo, sha, "NO_RECORD", check=True).token == "NOT_VERIFIED"


# The stop


def stop_file(root: Path) -> Path:
    home = Path(os.environ["USERPROFILE" if os.name == "nt" else "HOME"]) / ".atc"
    return hook_state.state_paths(home, root / "workspace.yaml")["standing_stop"]


@pytest.mark.parametrize(("sha", "command"), [(None, f"atc integrate {TASK}"), (SHA, f"atc integrate {TASK} --sha {SHA}")])
def test_a_stop_hands_the_owner_the_command_it_was_given(tmp_path, reports, sha, command):
    environ = dict(os.environ)
    standing.check_stop(tmp_path, environ, TASK, sha)
    standing.main(["--stop"], root=tmp_path)
    for after, code in ((False, 1), (True, 3)):
        with pytest.raises(Refused) as caught:
            standing.check_stop(tmp_path, environ, TASK, sha, after_candidate=after)
        assert (caught.value.token, caught.value.code) == ("STANDING_STOPPED", code)
        assert caught.value.hint == f"the Owner integrates this one: {command}"
        assert re.fullmatch(r"standing authorizations are stopped since \d{4}-\d\d-\d\dT[\d:]+\+00:00", caught.value.detail)


@pytest.mark.parametrize("content", ["", "[]", "{\"stopped_at\": 3}", None])
def test_a_stop_file_that_says_nothing_still_stops(tmp_path, reports, content):
    path = stop_file(tmp_path)
    path.parent.mkdir(parents=True)
    path.mkdir() if content is None else path.write_text(content, encoding="utf-8")
    assert standing.stopped_since(tmp_path, dict(os.environ)) == "an unknown time"


def test_atc_standing_shows_stops_and_resumes(repo, reports, capsys):  # noqa: F811
    root = repo.parent

    def say(*args: str) -> str:
        assert standing.main(list(args), root=root) == 0
        return capsys.readouterr().out

    assert "OK standing: in force\n" in say() and "  repo: none\n" in say()
    granted(repo)
    assert "  repo: documents, everything\n" in say()
    assert say("--stop") == "UPDATED standing: stopped\n"
    held = stop_file(root).read_text(encoding="utf-8")
    assert say("--stop") == "UPDATED standing: stopped\n" and stop_file(root).read_text(encoding="utf-8") == held
    assert say().startswith(f"OK standing: stopped since {json.loads(held)['stopped_at']}\n")
    assert say("--resume") == say("--resume") == "RESET standing: in force\n"
    assert not stop_file(root).exists()


def test_atc_standing_prints_its_fields(repo, reports, capsys):  # noqa: F811
    commit = on_main(repo, {"policies/standing-integration.yaml": POLICY}, None)
    for args, verdict, stopped in (([], "OK", False), (["--stop"], "UPDATED", True), (["--resume"], "RESET", False)):
        assert standing.main([*args, "--json"], root=repo.parent) == 0
        found = json.loads(capsys.readouterr().out)
        json_fields.held("standing", found)
        assert (found["verdict"], found["stopped"]) == (verdict, stopped)
        [row] = [row for row in found["projects"] if row["project"] == "repo"]
        assert row["kinds"] == [] and row["detail"].startswith(f"{commit}, the last change of ")


def test_a_stop_holds_though_the_map_cannot_be_read(tmp_path, reports, capsys):
    (tmp_path / "workspace.yaml").unlink()
    assert standing.main(["--stop", "--json"], root=tmp_path) == 0
    said = capsys.readouterr()
    assert json.loads(said.out)["stopped"] is True and "the projects are not listed" in said.err
    assert standing.stopped_since(tmp_path, dict(os.environ)) is not None


def test_a_stop_that_cannot_be_written_says_so(tmp_path, reports, capsys, monkeypatch):
    def fail(path, data):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(hook_state, "write_json", fail)
    assert standing.main(["--stop"], root=tmp_path) == 2
    assert capsys.readouterr().err.startswith("ERROR WRITE_FAILED ")


# This repository's own list


def exported(path: str) -> bool:
    """Whether an export, which has no `.git` and no empty folder, holds a file ``path`` names, in this spelling: a
    file, or `<folder>/**`. No folder is listed, so the guard of declared readers (`root_reads.py`) has nothing to see."""
    place = ROOT / path.removesuffix("/**")
    there = place.is_dir() if path.endswith("/**") else place.is_file()
    return there and place.resolve().as_posix() == f"{ROOT.as_posix()}/{path.removesuffix('/**')}"


def test_each_owner_path_of_this_repository_names_a_file_of_the_tree():
    text = (ROOT / "docs/development/OWNER_PATHS.md").read_text(encoding="utf-8")
    listed = re.findall(r'- path: "([^"]+)"', text)
    if not (ROOT / ".git").exists():
        assert listed and [path for path in listed if not exported(path)] == []
        return
    files = run_git(ROOT, "ls-files", "--cached", "--others", "--exclude-standard").splitlines()
    assert listed and [path for path in listed if not any(globs.matches(name, path) for name in files)] == []
    assert [path for path in listed if not exported(path)] == []  # the form an export runs agrees
