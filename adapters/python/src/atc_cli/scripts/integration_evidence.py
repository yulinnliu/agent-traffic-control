"""The verification records an integration writes and reuses
(shared/conformance/verification-evidence/README.md)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import uuid

from atc_testkit import inputs, locations, timing
from git_preflight import GitError, git, git_ok
from integration_target import Target

# Formats: shared/conformance/verification-evidence/README.md
# Every report schema a record wraps: /2 adds the compared time_slack, /1 is a project on an earlier testkit.
REPORT_SCHEMAS = ("atc-verification-report/1", "atc-verification-report/2", "atc-verification-report/3")
# /3 carries the inputs the verifier ran on; only a /3 report is reused.
INPUT_REPORT_SCHEMA = REPORT_SCHEMAS[-1]
EVIDENCE_SCHEMA = "atc-verification-evidence/3"
# An integration record wrapping a /2 or /1 report is a /2 record, the format the gate of that report's testkit reads.
EARLIER_EVIDENCE_SCHEMA = "atc-verification-evidence/2"
EVIDENCE_DIR = ("atc", "verification-evidence")
EVIDENCE_RETENTION_SECONDS = 14 * 24 * 3600
CANDIDATE_RECORDS = "verify"  # the subdirectory of EVIDENCE_DIR holding `atc test --candidate` records, which no gate reads
PASS, FAIL = "PASS", "FAIL"
REUSED = "REUSED"
SHORT_SHA = 12


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _valid_report(report: object) -> bool:
    if not isinstance(report, dict) or report.get("schema") not in REPORT_SCHEMAS:
        return False
    slack = report.get("time_slack")
    if report["schema"] != REPORT_SCHEMAS[0] and (isinstance(slack, bool) or not isinstance(slack, (int, float))):
        return False
    selector, selection, stages, inputs = (
        report.get(key) for key in ("selector", "selection", "stages", "dependency_inputs")
    )
    return (
        isinstance(selector, dict)
        and isinstance(selector.get("name"), str) and isinstance(selector.get("version"), str)
        and isinstance(selection, dict)
        and isinstance(selection.get("full"), bool) and _strings(selection.get("paths"))
        and isinstance(stages, list)
        and all(
            isinstance(stage, dict) and isinstance(stage.get("name"), str)
            and isinstance(stage.get("marker"), str) and _strings(stage.get("ignore"))
            for stage in stages
        )
        and isinstance(inputs, dict)
        and all(isinstance(key, str) and isinstance(value, str) for key, value in inputs.items())
        and (report["schema"] != INPUT_REPORT_SCHEMA or report.get("inputs") is None
             or _valid_inputs(report["inputs"]))
    )


def _valid_inputs(value: object) -> bool:
    return (isinstance(value, dict) and isinstance(value.get("ran_on"), str) and isinstance(value.get("digest"), str)
            and _strings(value.get("excluded")))


def inputs_match(repo: Path, tree: str, report: dict) -> bool:
    """Whether ``tree``'s input digest, outside the paths the report's run excluded, equals that run's."""
    recorded = report.get("inputs")
    if report.get("schema") != INPUT_REPORT_SCHEMA or not _valid_inputs(recorded):
        return False
    entries = inputs.entries(lambda *args: git(repo, *args).stdout, tree)
    return inputs.digest(entries, recorded["excluded"]) == recorded["digest"]


def read_report(path: Path) -> tuple[dict | None, str | None]:
    """The verifier's report, or the reason no evidence record can be written."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, "NO_REPORT"
    except OSError:
        return None, "INVALID_REPORT"
    try:
        report = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "INVALID_REPORT"
    return (report, None) if _valid_report(report) else (None, "INVALID_REPORT")


def evidence_schema(report: dict) -> str:
    """The integration record's schema for a valid ``report``: the one the gate of the report's testkit reads."""
    return EVIDENCE_SCHEMA if report["schema"] == INPUT_REPORT_SCHEMA else EARLIER_EVIDENCE_SCHEMA


def _evidence_dir(repo: Path) -> Path:
    common = Path(git_ok(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    return common.joinpath(*EVIDENCE_DIR)


def store(target: Path, record: dict) -> Path:
    """Write ``record`` to ``target`` atomically, then drop the expired records of both evidence directories."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{uuid.uuid4().hex[:SHORT_SHA]}.tmp")
    partial.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    os.replace(partial, target)
    directory = target.parent if target.parent.name != CANDIDATE_RECORDS else target.parent.parent
    cutoff = time.time() - EVIDENCE_RETENTION_SECONDS
    for old in [*directory.glob("*.json"), *(directory / CANDIDATE_RECORDS).glob("*.json")]:
        try:
            if old != target and old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass
    return target


def write_evidence(repo: Path, record: dict) -> Path:
    """Store the record under the Git common directory and drop expired ones."""
    return store(_evidence_dir(repo) / f"{record['candidate_sha']}.json", record)


def candidate_record_path(repo: Path, verdict: str, expected_main: str, reviewed: str) -> Path:
    """Where `atc test --candidate` keeps the latest result for one candidate: its topology, base and reviewed SHA, each SHA
    by its first 12 characters; the record holds both in full and a reuse compares them."""
    name = f"{verdict}-{expected_main[:SHORT_SHA]}-{reviewed[:SHORT_SHA]}.json"
    return _evidence_dir(repo) / CANDIDATE_RECORDS / name


def host_platform() -> dict:
    return {"system": sys.platform, "machine": platform.machine()}


def _checkout_digests(repo: Path, tree: str, name: str) -> tuple[str, ...]:
    """The digests a report may hold for ``name`` as a checkout of ``tree`` writes it: without its carriage returns,
    and of its raw bytes, which an earlier testkit reports; ``absent`` when the tree has none."""
    done = subprocess.run(["git", "cat-file", "--filters", f"{tree}:{name}"], cwd=repo, capture_output=True,
                          env={key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
                          stdin=subprocess.DEVNULL)
    if done.returncode:
        return ("absent",)
    return inputs.text_digest(done.stdout), hashlib.sha256(done.stdout).hexdigest()


def _vendored_selector(repo: Path, tree: str) -> str | None:
    done = git(repo, "cat-file", "-p", f"{tree}:vendor/atc-testkit.json", check=False)
    if done.returncode:
        return None
    try:
        version = json.loads(done.stdout).get("version")
    except (json.JSONDecodeError, AttributeError):
        return None
    return version if isinstance(version, str) else None


def candidate_tree(repo: Path, verdict: str, expected_main: str, reviewed: str) -> str | None:
    """The tree the candidate will hold: the reviewed tree on `FF`, the merge's on `NO_FF`."""
    if verdict != "NO_FF":
        done = git(repo, "rev-parse", "--verify", "--quiet", f"{reviewed}^{{tree}}", check=False)
        return done.stdout.strip() or None if done.returncode == 0 else None
    done = git(repo, "merge-tree", "--write-tree", expected_main, reviewed, check=False)
    return done.stdout.split()[0] if done.returncode == 0 and done.stdout.split() else None


def _read_candidate(path: Path) -> dict | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _matching_record(t: Target, tree: str) -> Path | None:
    """The newest passed candidate record of another key that ran on ``tree`` itself: a reuse stands in for the
    whole verifier, whose lint and reference rows read the paths outside the input set too."""
    found = []
    for path in _evidence_dir(t.repo).joinpath(CANDIDATE_RECORDS).glob("*.json"):
        record = _read_candidate(path)
        if (record is not None and record.get("schema") == EVIDENCE_SCHEMA and record.get("kind") == "verify"
                and record.get("result") == PASS and record.get("tree") == tree
                and isinstance(record.get("report"), dict)
                and _valid_report(record["report"]) and inputs_match(t.repo, tree, record["report"])):
            found.append((str(record.get("verified_at", "")), path))
    return max(found)[1] if found else None


def reuse_check(t: Target, verdict: str, expected_main: str) -> tuple[dict | None, str, Path | None]:
    """The candidate record `atc integrate` reuses in place of the verifier, or the first reason it cannot: the record
    under the candidate's own key, else the newest passed one that ran on the candidate tree."""
    tree = candidate_tree(t.repo, verdict, expected_main, t.reviewed)
    try:
        path = candidate_record_path(t.repo, verdict, expected_main, t.reviewed)
        if not path.is_file() and tree is not None:
            path = _matching_record(t, tree) or path
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "NO_RECORD", None
    except (OSError, GitError):
        return None, "UNREADABLE", None
    try:
        record = json.loads(raw)
    except json.JSONDecodeError:
        return None, "UNREADABLE", path
    if not isinstance(record, dict):
        return None, "UNREADABLE", path
    if (record.get("schema") != EVIDENCE_SCHEMA or record.get("kind") != "verify"
            or record.get("result") not in (PASS, FAIL) or not isinstance(record.get("tree"), str)
            or not _strings(record.get("verify_argv")) or not isinstance(record.get("platform"), dict)
            or isinstance(record.get("timeout"), bool) or not isinstance(record.get("timeout"), (int, float))):
        return None, "SCHEMA_MISMATCH", path
    if record["result"] != PASS:
        return None, "NOT_PASS", path
    report = record.get("report")
    if not _valid_report(report):
        return None, "SCHEMA_MISMATCH", path
    if record.get("clean") is not True:
        return None, "NOT_CLEAN", path
    if tree is None or not inputs_match(t.repo, tree, report):
        return None, "INPUTS_MISMATCH", path
    # The input digest keys the test stages, which the verifier itself reuses file by file; a reuse here skips
    # the lint and reference rows as well, and they read the excluded paths, so the record ran on this tree.
    if record["tree"] != tree:
        return None, "TREE_MISMATCH", path
    if record["verify_argv"] != t.verify_argv:
        return None, "ARGV_MISMATCH", path
    if record["timeout"] != t.timeout:
        return None, "TIMEOUT_MISMATCH", path
    if record["platform"] != host_platform():
        return None, "PLATFORM_MISMATCH", path
    dependencies = report["dependency_inputs"]
    if any(digest not in _checkout_digests(t.repo, tree, name) for name, digest in dependencies.items()):
        return None, "DEPENDENCY_MISMATCH", path
    vendored = _vendored_selector(t.repo, tree)
    if vendored is not None and report["selector"]["version"] != vendored:
        return None, "SELECTOR_MISMATCH", path
    try:
        slack = timing.slack(os.environ)
    except locations.Refusal:
        slack = None
    if report.get("time_slack") != slack:
        return None, "TIME_SLACK_MISMATCH", path
    return {**record, "path": str(path), "candidate_tree": tree}, REUSED, path


def reuse_note(reuse: dict | None) -> dict | None:
    """What an evidence record and an integration line say about a reused `atc test --candidate` record."""
    if reuse is None:
        return None
    inputs_of = reuse["report"]["inputs"]
    return {"record": reuse["path"], "candidate_sha": reuse["candidate_sha"], "verified_at": reuse["verified_at"],
            "reused_from": {"ran_on": inputs_of["ran_on"], "inputs": inputs_of["digest"]}}
