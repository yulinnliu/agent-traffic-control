"""`atc integrate` reuses a passing `atc verify` record whose run's inputs equal the candidate's
(GIT_WORKFLOW.md § Integrate; shared/conformance/verification-evidence/README.md § Integration reuse)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

import git_integrate as gi
import integration_evidence
import json_fields
from test_git_integrate import (  # noqa: F401  (repo is a fixture)
    commit, declare_verifier, evidence_dir, integrate, main_tip, publish, records, repo, run_git, task_at, topic,
)

pytestmark = pytest.mark.integration

# The inputs a verifier reports: the candidate's tree, with every path under docs/ outside the input set.
INPUTS = ("from atc_testkit import inputs; sha=os.environ['ATC_INTEGRATION_SHA']; "
          "tree=inputs.entries(inputs.git_reader(pathlib.Path.cwd()), sha); "
          "report['inputs']=inputs.summary(tree, [p for _m, _b, p in tree if p.startswith('docs/')], sha); ")


def counting_verifier(tmp_path: Path) -> tuple[str, Path, Path]:
    """A verifier that writes a /3 report, counts its runs in one file and fails while another exists."""
    runs, failing = tmp_path / "runs.txt", tmp_path / "fail.flag"
    script = (
        "import json,os,pathlib,sys; "
        f"runs=pathlib.Path({str(runs)!r}); runs.write_text(runs.read_text() + 'x' if runs.exists() else 'x'); "
        "report={'schema': 'atc-verification-report/3', 'selector': {'name': 'atc-testkit', 'version': '0.10.0'}, "
        "'selection': {'full': True, 'paths': []}, 'stages': [], 'dependency_inputs': {'uv.lock': 'absent'}, "
        "'time_slack': float(os.environ.get('ATC_TEST_TIME_SLACK') or 2)}; " + INPUTS +
        "pathlib.Path(os.environ['ATC_VERIFICATION_REPORT']).write_text(json.dumps(report), encoding='utf-8'); "
        f"sys.exit(1 if pathlib.Path({str(failing)!r}).exists() else 0)"
    )
    return json.dumps([sys.executable, "-c", script]), runs, failing


# The fields of a candidate record `atc integrate` compares before it reuses it (integration_evidence.reuse_check).
REUSE_FIELDS = ("schema", "kind", "result", "clean", "expected_main", "reviewed", "carried_over_from", "verdict",
                "tree", "verify_argv", "timeout", "platform", "report")


def run_count(runs: Path) -> int:
    return len(runs.read_text()) if runs.exists() else 0


def verify(repo: Path, reviewed: str, *extra: str, capsys: pytest.CaptureFixture[str] | None = None) -> int:
    """`atc verify`; with ``capsys``, its output is read and dropped so the next command's output stands alone."""
    code = gi.run_candidate(task_at(repo, reviewed), reviewed, root=repo.parent,
                            as_json="--json" in extra)
    if capsys is not None:
        captured = capsys.readouterr()
        assert code == 0, captured.err
    return code


@pytest.fixture
def counted(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    monkeypatch.delenv("ATC_TEST_TIME_SLACK", raising=False)
    argv, runs, failing = counting_verifier(tmp_path)
    declare_verifier(repo, argv)
    return runs, failing


def candidate_record(repo: Path, verdict: str, base: str, reviewed: str) -> dict:
    return json.loads(integration_evidence.candidate_record_path(repo, verdict, base, reviewed).read_text(encoding="utf-8"))


def test_integrate_reuses_a_passing_verify_of_the_same_candidate(
        repo: Path, counted: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    runs, _failing = counted
    base = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, tip, "--json") == 0
    out = json.loads(capsys.readouterr().out)
    json_fields.held("test --candidate, a candidate was verified", out)
    record = candidate_record(repo, "FF", base, tip)
    assert out["candidate_record"] == str(integration_evidence.candidate_record_path(repo, "FF", base, tip))
    assert (record["kind"], record["result"], record["clean"], record["candidate_sha"]) == ("verify", "PASS", True, tip)
    assert record["tree"] == run_git(repo, "rev-parse", f"{tip}^{{tree}}") and record["timeout"] == 300
    assert records(repo) == [] and run_count(runs) == 1

    assert integrate(repo, "topic", tip, "--json") == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert run_count(runs) == 1 and main_tip(repo) == tip
    assert (data["verification"], data["verification_reuse"]) == ("PASS", "REUSED")
    assert data["candidate_record"] == out["candidate_record"]
    assert re.fullmatch(rf"STEP verify repo \d+\.\ds REUSED {re.escape(out['candidate_record'])} "
                        rf"\(verified {re.escape(record['verified_at'])}\)",
                        next(line for line in captured.err.splitlines() if line.startswith("STEP verify ")))
    evidence = json.loads(Path(data["evidence_record"]).read_text(encoding="utf-8"))
    note = {"record": out["candidate_record"], "candidate_sha": tip, "verified_at": record["verified_at"],
            "reused_from": {"ran_on": tip, "inputs": record["report"]["inputs"]["digest"]}}
    assert evidence.get("reused") == note and evidence["report"] == record["report"]
    line = json.loads((repo / ".git" / "atc" / "integrations.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert line["verification_evidence"] == note


def test_a_failed_candidate_prints_its_fields(repo: Path, counted: tuple[Path, Path],
                                              capsys: pytest.CaptureFixture[str]) -> None:
    _runs, failing = counted
    tip = topic(repo, {"a.txt": "a2\n"})
    failing.write_text("x")
    assert verify(repo, tip, "--json") == 3
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    json_fields.held("test --candidate, a candidate was verified", data)
    assert (data["candidate_sha"], data["reviewed_sha"], data["preflight"]["verdict"]) == (tip, tip, "FF")
    assert (data["refusal"]["verdict"], data["refusal"]["reason"]) == ("PARTIAL", "VERIFICATION_FAILED")
    assert "STOP VERIFICATION_FAILED: " in captured.err


def test_a_merge_candidate_is_reused_when_its_tree_matches(
        repo: Path, counted: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    runs, _failing = counted
    second = topic(repo, {"b.txt": "b2\n"}, branch="topic/next")
    publish(repo, "topic/next")
    base = commit(repo, "c.txt", "c\n")
    assert verify(repo, second, capsys=capsys) == 0
    record = candidate_record(repo, "NO_FF", base, second)
    time.sleep(1.1)  # a later merge commit gets another SHA but the same tree
    assert integrate(repo, "topic/next", second, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert run_count(runs) == 1 and data["verification_reuse"] == "REUSED"
    assert run_git(repo, "rev-parse", f"{data['candidate_sha']}^{{tree}}") == record["tree"]
    evidence = json.loads(Path(data["evidence_record"]).read_text(encoding="utf-8"))
    assert (evidence.get("reused") or {}).get("candidate_sha") == record["candidate_sha"] != data["candidate_sha"]
    assert evidence["verified_at"] == record["verified_at"]  # the verifier's own time, over a second before this run


def test_a_built_merge_whose_tree_is_not_the_one_the_reuse_check_read_stops(
        repo: Path, counted: tuple[Path, Path], capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    runs, _failing = counted
    second = topic(repo, {"b.txt": "b2\n"}, branch="topic/next")
    publish(repo, "topic/next")
    commit(repo, "c.txt", "c\n")
    assert verify(repo, second, capsys=capsys) == 0
    before = main_tip(repo)
    checked = gi.reuse_check

    def other_tree(*args, **kwargs):
        record, reason, path = checked(*args, **kwargs)
        return ({**record, "candidate_tree": "0" * 40} if record else record), reason, path

    monkeypatch.setattr(gi, "reuse_check", other_tree)
    assert integrate(repo, "topic/next", second, "--json") != 0
    captured = capsys.readouterr()
    assert "CANDIDATE_CHANGED" in captured.out + captured.err
    assert run_count(runs) == 1 and main_tip(repo) == before


def tamper(repo: Path, base: str, tip: str, change) -> None:
    path = integration_evidence.candidate_record_path(repo, "FF", base, tip)
    record = json.loads(path.read_text(encoding="utf-8"))
    change(record)
    path.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize(("change", "reason"), [
    (lambda r: r.update(kind="integrate"), "SCHEMA_MISMATCH"),
    (lambda r: r.update(report={"schema": "x"}), "SCHEMA_MISMATCH"),
    (lambda r: r.update(clean=False), "NOT_CLEAN"),
    (lambda r: r["report"]["inputs"].update(digest="0" * 64), "INPUTS_MISMATCH"),
    (lambda r: r["report"].update(inputs=None), "INPUTS_MISMATCH"),
    (lambda r: r.update(verify_argv=["other"]), "ARGV_MISMATCH"),
    (lambda r: r.update(platform={"system": "other", "machine": "x"}), "PLATFORM_MISMATCH"),
    (lambda r: r["report"]["dependency_inputs"].update({"uv.lock": "0" * 64}), "DEPENDENCY_MISMATCH"),
    (lambda r: r["report"].update(schema="atc-verification-report/2"), "SCHEMA_MISMATCH"),
    (lambda r: r.update(tree="0" * 40), "TREE_MISMATCH"),
])
def test_a_mismatched_record_runs_the_verifier(repo: Path, counted: tuple[Path, Path],
                                               capsys: pytest.CaptureFixture[str], change, reason: str) -> None:
    runs, _failing = counted
    base = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, tip) == 0
    tamper(repo, base, tip, change)
    capsys.readouterr()
    assert integrate(repo, "topic", tip, "--json") == 0
    captured = capsys.readouterr()
    assert run_count(runs) == 2 and json.loads(captured.out)["verification_reuse"] == reason
    assert f"STEP verify repo 0.0s START {tip} RUN (evidence: {reason}) timeout 300s (default) log " in captured.err


@pytest.mark.parametrize(("reported", "reused"), [
    (b"lock 1\n", True), (b"lock 1\r\n", False), (b"lock 2\n", False), (b"lock 1", False)])
def test_only_the_dependency_digest_without_carriage_returns_is_reused(
        repo: Path, counted: tuple[Path, Path], capsys: pytest.CaptureFixture[str], reported: bytes,
        reused: bool) -> None:
    """The checkout writes CRLF here, and the one digest a report holds is of the bytes without carriage returns."""
    runs, _failing = counted
    # on main: `git cat-file --filters` takes the attributes from the repository's checkout, not from the candidate tree
    base = commit(repo, ".gitattributes", "uv.lock text eol=crlf\n")
    tip = topic(repo, {"uv.lock": b"lock 1\n"})
    assert verify(repo, tip) == 0
    digest = hashlib.sha256(reported).hexdigest()
    tamper(repo, base, tip, lambda r: r["report"]["dependency_inputs"].update({"uv.lock": digest}))
    capsys.readouterr()
    assert integrate(repo, "topic", tip, "--json") == 0
    verdict = json.loads(capsys.readouterr().out)["verification_reuse"]
    assert (verdict, run_count(runs)) == (("REUSED", 1) if reused else ("DEPENDENCY_MISMATCH", 2))


def test_a_reworded_tip_reuses_the_record_of_the_same_tree(
        repo: Path, counted: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    runs, _failing = counted
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, tip, capsys=capsys) == 0
    run_git(repo, "switch", "-q", "topic")
    run_git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--amend", "-m", "reworded")
    reworded = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "switch", "-q", "main")
    assert integrate(repo, "topic", reworded, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert run_count(runs) == 1 and data["verification_reuse"] == "REUSED" and main_tip(repo) == reworded
    evidence = json.loads(Path(data["evidence_record"]).read_text(encoding="utf-8"))
    assert evidence["reused"]["reused_from"]["ran_on"] == tip


def test_a_change_only_outside_the_input_set_runs_the_verifier_whose_lint_can_refuse_it(
        repo: Path, counted: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    """The input digest leaves docs/ out, but the verifier's lint and reference rows read it: a record of another
    tree stands in for no row, so the verifier runs, and its failure (here the lint row's) keeps main where it was."""
    runs, failing = counted
    commit(repo, "docs/main.md", "main notes\n")
    tip = topic(repo, {"a.txt": "a2\n", "docs/notes.md": "notes\n"})
    assert verify(repo, tip, capsys=capsys) == 0
    run_git(repo, "switch", "-q", "topic")
    amended = commit(repo, "docs/notes.md", "a broken [link](#nowhere)\n")
    run_git(repo, "switch", "-q", "main")
    before = main_tip(repo)
    failing.write_text("lint")
    assert integrate(repo, "topic", amended, "--json") != 0
    data = json.loads(capsys.readouterr().out)
    assert run_count(runs) == 2 and data["verification_reuse"] == "NO_RECORD" and main_tip(repo) == before


def test_an_unreadable_record_runs_the_verifier(repo: Path, counted: tuple[Path, Path],
                                                capsys: pytest.CaptureFixture[str]) -> None:
    runs, _failing = counted
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, tip) == 0
    integration_evidence.candidate_record_path(repo, "FF", main_tip(repo), tip).write_text("{", encoding="utf-8")
    capsys.readouterr()
    assert integrate(repo, "topic", tip, "--json") == 0
    assert run_count(runs) == 2 and json.loads(capsys.readouterr().out)["verification_reuse"] == "UNREADABLE"


def test_another_timeout_or_slack_or_vendored_selector_runs_the_verifier(
        repo: Path, counted: tuple[Path, Path], capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    runs, _failing = counted
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, tip, capsys=capsys) == 0
    second = topic(repo, {"b.txt": "b2\n"}, branch="second")
    assert verify(repo, second, capsys=capsys) == 0
    monkeypatch.setenv("ATC_TEST_TIME_SLACK", "5")
    assert integrate(repo, "second", second, "--json") == 0
    assert json.loads(capsys.readouterr().out)["verification_reuse"] == "TIME_SLACK_MISMATCH"
    monkeypatch.delenv("ATC_TEST_TIME_SLACK")

    (repo / "vendor").mkdir()
    third = topic(repo, {"vendor/atc-testkit.json": json.dumps({"version": "0.9.9"})}, branch="third")
    assert verify(repo, third, capsys=capsys) == 0
    assert integrate(repo, "third", third, "--json") == 0
    assert json.loads(capsys.readouterr().out)["verification_reuse"] == "SELECTOR_MISMATCH"
    assert run_count(runs) == 5


def test_only_the_latest_result_counts(repo: Path, counted: tuple[Path, Path],
                                       capsys: pytest.CaptureFixture[str]) -> None:
    runs, failing = counted
    base = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, tip) == 0
    failing.write_text("x")
    assert verify(repo, tip) == 3
    assert candidate_record(repo, "FF", base, tip)["result"] == "FAIL"
    failing.unlink()
    capsys.readouterr()
    assert integrate(repo, "topic", tip, "--json") == 0
    assert run_count(runs) == 3 and json.loads(capsys.readouterr().out)["verification_reuse"] == "NOT_PASS"


def test_a_moved_main_finds_no_record(repo: Path, counted: tuple[Path, Path],
                                      capsys: pytest.CaptureFixture[str]) -> None:
    runs, _failing = counted
    tip = topic(repo, {"a.txt": "a2\n"})
    publish(repo, "topic")
    assert verify(repo, tip) == 0
    commit(repo, "c.txt", "c\n")
    capsys.readouterr()
    assert integrate(repo, "topic", tip, "--json") == 0
    assert run_count(runs) == 2 and json.loads(capsys.readouterr().out)["verification_reuse"] == "NO_RECORD"


def test_verify_without_a_report_or_for_records_only_writes_no_record(repo: Path, tmp_path: Path) -> None:
    declare_verifier(repo, json.dumps([sys.executable, "-c", "pass"]))
    base = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, tip) == 0
    assert not integration_evidence.candidate_record_path(repo, "FF", base, tip).exists()


def test_the_gate_never_reads_a_verify_record_and_old_ones_expire(repo: Path, counted: tuple[Path, Path]) -> None:
    tip = topic(repo, {"a.txt": "a2\n"})
    stale = evidence_dir(repo) / integration_evidence.CANDIDATE_RECORDS / "FF-old-old.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}", encoding="utf-8")
    old = time.time() - integration_evidence.EVIDENCE_RETENTION_SECONDS - 60
    os.utime(stale, (old, old))
    assert verify(repo, tip) == 0
    assert not stale.exists()
    assert records(repo) == [] and not (evidence_dir(repo) / f"{tip}.json").exists()


def test_a_verify_under_another_worker_grant_is_still_reused(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """docs/TESTKIT.md § Host worker budget: the grant a verifier gets is no part of the candidate record."""
    from atc_testkit import workers
    from test_testkit_workers import start_holder
    pool, grants = tmp_path / "pool", tmp_path / "grants.txt"
    monkeypatch.setenv(workers.POOL_DIRECTORY, str(pool))
    monkeypatch.delenv("ATC_TEST_TIME_SLACK", raising=False)
    script = tmp_path / "granting.py"
    script.write_text(
        "import json, os, pathlib, sys\nfrom atc_testkit import workers\n"
        "workers.available_memory = lambda: None\n"  # as conftest.py sets it in the test's own process
        "budget = workers.Budget(workers.Pool(pathlib.Path(os.environ[workers.POOL_DIRECTORY]), 4), label='verifier',"
        " per_worker=1)\n"
        "grant = budget.acquire('parallel', 4, 1)\n"
        f"grants = pathlib.Path({str(grants)!r})\n"
        "grants.write_text((grants.read_text() if grants.exists() else '') + str(grant.count))\n"
        "report = {'schema': 'atc-verification-report/3', 'selector': {'name': 'atc-testkit', 'version': '0.11.0'},"
        " 'selection': {'full': True, 'paths': []}, 'stages': [], 'dependency_inputs': {'uv.lock': 'absent'},"
        " 'time_slack': 2.0}\n" + INPUTS.replace("; ", "\n") +
        "pathlib.Path(os.environ['ATC_VERIFICATION_REPORT']).write_text(json.dumps(report), encoding='utf-8')\n"
        "budget.release(grant)\n", encoding="utf-8")
    declare_verifier(repo, json.dumps([sys.executable, str(script)]))
    base = main_tip(repo)
    tip = topic(repo, {"a.txt": "a2\n"})
    assert verify(repo, tip, capsys=capsys) == 0
    first = candidate_record(repo, "FF", base, tip)
    holder = start_holder(tmp_path, pool, 4, 3, 120, label="busy")
    try:
        assert verify(repo, tip, capsys=capsys) == 0
        second = candidate_record(repo, "FF", base, tip)
        assert grants.read_text() == "41"
        assert {key: second.get(key) for key in REUSE_FIELDS} == {key: first.get(key) for key in REUSE_FIELDS}
        assert integrate(repo, "topic", tip, "--json") == 0
        assert json.loads(capsys.readouterr().out)["verification_reuse"] == "REUSED"
        assert grants.read_text() == "41"
    finally:
        holder.kill()
        holder.wait()
