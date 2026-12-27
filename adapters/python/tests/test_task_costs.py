"""The cost record of `atc task close` and `atc task cost` (docs/TASKS.md § Cost), on transcripts the tests write."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import time

import pytest

import close_out
import json_fields
import task_command
import task_costs
from atc_testkit import workers
from test_close_out import done, outcomes  # noqa: F401 - the fixture
from test_task_records import PROJECT, Workspace, commit, git_env, record, ws  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration
TASK = "DEMO-0001"
OTHER = "DEMO-0002"
SECRET = "a private sentence of a brief"


def stamp(minute: float) -> str:
    """``minute`` minutes after 2030-01-01T00:00Z."""
    return datetime.fromtimestamp(1893456000 + 60 * minute, timezone.utc).isoformat(timespec="seconds")


def user(text: str, **extra: object) -> dict:
    return {"type": "user", "timestamp": stamp(0), "message": {"content": [{"type": "text", "text": text}]}, **extra}


def call(name: str, minute: float, *, read: int = 0, write: int = 0, hour: int = 0, new: int = 0,
         output: int = 0) -> dict:
    return {"type": "assistant", "timestamp": stamp(minute), "message": {"id": name, "usage": {
        "input_tokens": new, "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
        "cache_creation": {"ephemeral_1h_input_tokens": hour}, "output_tokens": output}}}


def result(name: str, minute: float, size: int) -> dict:
    return {"type": "user", "timestamp": stamp(minute), "message": {"content": [
        {"type": "tool_result", "tool_use_id": name, "content": [{"type": "text", "text": "x" * size}]}]}}


class Host:
    """A project repository, its ledger and a Claude configuration directory of transcripts."""

    def __init__(self, ws: Workspace, tmp_path: Path) -> None:
        self.ws, self.config, self.run = ws, tmp_path / "claude", tmp_path / "run"
        (self.config / "projects").mkdir(parents=True)
        self.environ = {task_costs.CONFIG_VARIABLE: str(self.config), workers.POOL_DIRECTORY: str(self.run)}

    def write(self, name: str, *entries: dict, changed: float = 1000) -> Path:
        path = self.config / "projects" / "p" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
        at = 1893456000 + 60 * changed
        os.utime(path, (at, at))
        return path

    def writer(self, task: str, *calls: dict, name: str = "", changed: float = 1000) -> Path:
        return self.write(name or f"writer-{task}.jsonl", user(f"Role: writer\nTask: {task}\n"), *calls, changed=changed)

    def reviewer(self, task: str, *calls: dict, session: str = "coord", name: str = "r",
                 changed: float = 1000) -> Path:
        return self.write(f"{session}/subagents/{name}-{task}.jsonl", user(f"Task: {task}\nVerdict: a file"), *calls,
                          changed=changed)

    def committed(self, repo: Path, minute: float) -> str:
        """A commit object of ``repo`` with the commit time ``minute``."""
        return subprocess.run(["git", "-C", str(repo), "commit-tree", "-m", "dated", "HEAD^{tree}"],
                              capture_output=True, text=True, check=True,
                              env={**git_env(), "GIT_COMMITTER_DATE": stamp(minute)}).stdout.strip()

    def closed(self, task: str, minute: float) -> None:
        self.ws.integrate(self.ws.repo, kind="report", task=task, role="reviewer", file=f"{task}-abc-review.md",
                          closed_at=stamp(minute))

    def record(self, task: str = TASK, session: str = "coord", governance: str = "0" * 40,
               base: str = "0" * 40) -> tuple[dict[str, dict], list[str]]:
        rows, lines = task_costs.record(self.ws.root, self.ws.repo, PROJECT, task,
                                        {"base_sha": base, "governance_revision": governance}, set(),
                                        {**self.environ, task_costs.SESSION_VARIABLE: session})
        return {row["role"]: row for row in rows or []}, lines

    @property
    def store(self) -> Path:
        return self.run / task_costs.FILE


@pytest.fixture()
def host(ws: Workspace, tmp_path: Path) -> Host:
    return Host(ws, tmp_path)


@pytest.mark.parametrize("text, expected", [
    (f"Role: writer\nTask: {TASK}\n", (TASK, "writer")),
    (f"Task: {TASK} (design step)", (TASK, "writer")),
    (f"  Task: {TASK}\n  Verdict: a file", (TASK, "reviewer")),
    ("Task: DEMO-00012", None),
    (f"please look at {TASK}", None),
])
def test_a_brief_names_its_task_and_role(host: Host, text: str, expected: tuple[str, str] | None) -> None:
    path = host.write("s.jsonl", {"type": "mode"}, user("Task: DEMO-0009", isMeta=True), user(text), call("a", 1, new=1))
    found = task_costs.Reader(time.monotonic() + 60).brief(path, 0)
    assert (found and (found.task, found.role)) == expected


def test_a_message_written_twice_counts_once(host: Host) -> None:
    host.writer(TASK, call("a", 1, new=10, output=1), call("a", 1, new=10, output=7), call("b", 2, new=5, output=1))
    host.writer(TASK, call("a", 1, new=10, output=9), call("c", 3, new=1, output=1), name="resumed.jsonl")
    host.closed(TASK, 9)
    writer = host.record()[0]["writer"]
    assert (writer["calls"], writer["input"], writer["output"], writer["sessions"]) == (3, 16, 11, 2)


def test_the_interval_starts_at_the_latest_other_close(host: Host) -> None:
    host.write("coord.jsonl", *(call(f"c{at}", at, new=1) for at in range(1, 10)))
    host.writer(TASK, call("w", 3, new=1))
    host.closed(TASK, 7)
    assert host.record()[0]["coordinator"]["calls"] == 4  # after the writer's first call at 3, to the close at 7
    host.store.unlink()
    host.closed("DEMO-0003", 1)
    host.closed(OTHER, 5)  # its cost is recorded nowhere
    host.closed("DEMO-0004", 8)
    coordinator = host.record()[0]["coordinator"]
    assert (coordinator["calls"], coordinator["until"]) == (2, stamp(7))


def test_a_record_after_a_later_close_keeps_its_interval(host: Host) -> None:
    host.write("coord.jsonl", *(call(f"c{at}", at, new=1) for at in range(1, 13)))
    host.writer("DEMO-0003", call("w0", 0, new=1))
    host.writer(TASK, call("w1", 3, new=1))
    host.writer(OTHER, call("w2", 6, new=1))
    for task, minute in (("DEMO-0003", 2), (TASK, 6), (OTHER, 11)):
        host.closed(task, minute)
    in_order = {task: host.record(task)[0]["coordinator"] for task in (TASK, OTHER)}
    assert [row["calls"] for row in in_order.values()] == [4, 5]
    host.store.unlink()
    assert {task: host.record(task)[0]["coordinator"] for task in (OTHER, TASK)} == in_order


def test_a_transcript_that_ended_before_a_rebased_base_counts(host: Host) -> None:
    governance = host.committed(host.ws.root, 10)
    base = host.committed(host.ws.repo, 50)
    host.reviewer(TASK, call("design", 29, new=1), name="design", changed=30)  # before the base and the interval
    host.reviewer(TASK, call("r", 70, new=1), changed=71)
    host.writer(TASK, call("w", 20, new=1), changed=80)
    host.closed(OTHER, 60)
    host.closed(TASK, 90)
    assert host.record(governance=governance, base=base)[0]["reviewer"]["sessions"] == 2


@pytest.mark.parametrize("known, sessions", [(True, 1), (False, 2)], ids=["bound", "unknown"])
def test_the_governance_revision_limits_what_is_read(host: Host, known: bool, sessions: int) -> None:
    governance = host.committed(host.ws.root, 10) if known else "0" * 40
    host.writer(TASK, call("old", 8, new=1), name="old.jsonl", changed=9)
    host.writer(TASK, call("w", 20, new=1), changed=80)
    host.closed(TASK, 90)
    assert host.record(governance=governance)[0]["writer"]["sessions"] == sessions


def test_every_coordinator_session_counts(host: Host) -> None:
    host.write("first.jsonl", call("a", 2, new=1))
    host.write("closing.jsonl", call("b", 4, new=1))
    host.write("stranger.jsonl", call("x", 4, new=1))
    host.writer(TASK, call("w", 1, new=1))
    host.reviewer(TASK, call("r", 3, new=1), session="first")
    host.closed(TASK, 9)
    rows, _ = host.record(session="closing")
    assert (rows["coordinator"]["sessions"], rows["coordinator"]["calls"]) == (2, 2)
    assert (rows["reviewer"]["rounds"], rows["writer"]["rounds"]) == (1, None)


def test_the_counts_of_a_role(host: Host) -> None:
    host.writer(TASK, call("a", 1, new=2, write=100_000, hour=40_000, output=3), call("b", 2, read=100_000, write=50),
                result("t", 2, task_costs.LARGE_RESULT + 1), result("t", 2, task_costs.LARGE_RESULT + 1),
                result("s", 2, task_costs.LARGE_RESULT), call("c", 3, read=10, write=30_000), call("zero", 4))
    host.closed(TASK, 9)
    rows, lines = host.record()
    writer = rows["writer"]
    assert {name: writer[name] for name in ("calls", "max_context", "last_context", "rewritten", "large_results")} == {
        "calls": 3, "max_context": 100_050, "last_context": 30_010, "rewritten": 30_000,
        "large_results": task_costs.LARGE_RESULT + 1}
    assert task_costs.weighted(writer) == pytest.approx(2 + 0.1 * 100_010 + 1.25 * 90_050 + 2 * 40_000 + 5 * 3)
    assert lines == ["cost 203k: writers 203k"]


def test_unsure_counts_time_shared_with_another_task(host: Host) -> None:
    host.write("coord.jsonl", *(call(f"c{at}", at, new=1) for at in range(1, 11)))
    host.closed("DEMO-0003", 0)
    host.writer(TASK, call("w", 3, new=1))  # the calls at 1 and 2 come before it
    host.writer(OTHER, call("o", 9, new=1))  # the calls at 9 and 10 are shared with it
    host.writer("ELSE-0001", call("e", 1, new=1))  # another project's task shares nothing
    host.closed(TASK, 10)
    rows, lines = host.record()
    assert rows["coordinator"]["unsure"] == 0.4 and "(40% may belong to other tasks)" in lines[0]


def row(task: str, role: str, until: float = 1, **counts: int) -> dict:
    return {**dict.fromkeys(task_costs.COUNTS, 0), "rounds": None, "unsure": 0.5 if role == "coordinator" else None,
            "task": task, "role": role, "project": PROJECT, "until": stamp(until), "atc_version": "1", **counts}


@pytest.mark.parametrize("role, count, least, name", [
    ("coordinator", "last_context", 170_000, "CONTEXT"), ("writer", "rewritten", 100_000, "REWRITE"),
    ("reviewer", "rewritten", 100_000, "REWRITE"),
])
def test_each_signal_at_its_threshold(role: str, count: str, least: int, name: str) -> None:
    for value, expected in ((least - 1, []), (least, [name])):
        assert task_costs.tasks([row(TASK, role, **{count: value})], PROJECT)[0]["signals"] == expected


@pytest.mark.parametrize("earlier, total, expected", [(5, 200, ["HIGH"]), (5, 199, []), (4, 200, [])])
def test_a_high_total_against_the_tasks_before_it(earlier: int, total: int, expected: list[str]) -> None:
    rows = [row(f"DEMO-1{at:03d}", "writer", at, input=100) for at in range(earlier)]
    found = task_costs.tasks([row(TASK, "writer", 50, input=total), *rows], PROJECT)
    assert found[-1]["task"] == TASK and found[-1]["signals"] == expected


def close(ws: Workspace, environ: dict[str, str], capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict]:
    code = task_command.main(["close", TASK, "--json", *argv], root=ws.root, environ=environ, cwd=str(ws.root))
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture()
def closing(done, tmp_path: Path) -> tuple[Host, dict[str, str]]:
    """An integrated task with a writer's and a reviewer's transcript, and the environment of its close."""
    ws, _topic, environ = done
    host = Host(ws, tmp_path)
    host.writer(TASK, user(SECRET), call("w", 1, new=1000))
    host.reviewer(TASK, user(SECRET), call("r", 2, new=1000))
    return host, {**environ, **host.environ}


def test_a_close_records_once(closing, capsys: pytest.CaptureFixture[str]) -> None:
    host, environ = closing
    code, payload = close(host.ws, environ, capsys, "--check")
    assert (code, payload["cost"], payload["cost_lines"], host.store.exists()) == (0, None, [], False)
    code, payload = close(host.ws, environ, capsys)
    assert code == 0 and payload["cost_lines"] == ["cost 2k: writers 1k, reviewers 1k"]
    stored = host.store.read_text(encoding="utf-8")
    assert [json.loads(line) for line in stored.splitlines()] == payload["cost"]
    assert close(host.ws, environ, capsys)[1]["cost"] is None and host.store.read_text(encoding="utf-8") == stored


def test_a_record_holds_counts_only(closing, capsys: pytest.CaptureFixture[str]) -> None:
    host, environ = closing
    rows = close(host.ws, environ, capsys)[1]["cost"]
    assert len(rows) == 2 and all(set(entry) == set(task_costs.FIELDS) for entry in rows)
    named = ("until", "task", "project", "role", "atc_version")
    assert all(entry[key] is None or isinstance(entry[key], (int, float))
               for entry in rows for key in set(entry) - set(named))
    stored = host.store.read_text(encoding="utf-8")
    assert SECRET not in stored and "jsonl" not in stored and "\\" not in stored and "/" not in stored


def broken_store(host: Host, monkeypatch: pytest.MonkeyPatch) -> str:
    host.store.mkdir(parents=True)
    return "cost not recorded ("


def broken_source(host: Host, monkeypatch: pytest.MonkeyPatch) -> str:
    def refuse(self, path: Path, changed: float) -> None:
        raise PermissionError("held")
    monkeypatch.setattr(task_costs.Reader, "brief", refuse)
    return "cost not recorded (PermissionError: held)"


def slow_source(host: Host, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(task_costs, "READ_LIMIT", -1.0)
    return "cost not recorded (reading took more than "


def no_transcript(host: Host, monkeypatch: pytest.MonkeyPatch) -> str:
    for path in host.config.glob("projects/p/**/*.jsonl"):
        path.unlink()
    return f"cost not recorded (no transcript names {TASK})"


@pytest.mark.parametrize("breaks", [broken_store, broken_source, slow_source, no_transcript],
                         ids=lambda breaks: breaks.__name__)
def test_a_cost_that_cannot_be_recorded_leaves_the_close_as_it_was(
        closing, breaks, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    host, environ = closing
    line = breaks(host, monkeypatch)
    code, payload = close(host.ws, environ, capsys)
    assert (code, payload["verdict"], payload["counts"]["deleted"], payload["cost"]) == (0, "CLOSED", 4, None)
    assert len(payload["cost_lines"]) == 1 and payload["cost_lines"][0].startswith(line)
    assert all(outcome == "DELETED" for outcome, _ in outcomes(payload).values())


def test_the_verdict_stands_before_the_transcripts_are_read(closing, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    host, environ = closing
    printed = []

    def record(*_args) -> tuple[None, list[str]]:
        printed.append(capsys.readouterr().out)
        return None, ["cost line"]
    monkeypatch.setattr(close_out.task_costs, "record", record)
    assert task_command.main(["close", TASK], root=host.ws.root, environ=environ, cwd=str(host.ws.root)) == 0
    assert printed == [f"CLOSED {TASK}: 4 deleted; left: none\n"] and capsys.readouterr().out == "cost line\n"


def test_a_refused_item_records_nothing(closing, monkeypatch: pytest.MonkeyPatch,
                                        capsys: pytest.CaptureFixture[str]) -> None:
    host, environ = closing
    monkeypatch.setattr(close_out.hw, "first_held_in_tree", lambda top: top)
    code, payload = close(host.ws, environ, capsys)
    assert (code, payload["cost"], payload["cost_lines"], host.store.exists()) == (3, None, [], False)


@pytest.mark.parametrize("field, value", [
    ("output", "12"), ("input", None), ("calls", True), ("unsure", "0.5"), ("rounds", [1]), ("task", 5), ("until", None),
])
def test_a_stored_line_with_a_value_of_another_kind_is_skipped(closing, field: str, value: object,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    host, environ = closing
    host.run.mkdir()
    good = row(OTHER, "writer", input=3000)
    host.store.write_text("".join(json.dumps(entry) + "\n" for entry in (
        {**row("DEMO-0009", "writer"), field: value}, good)), encoding="utf-8")
    assert task_costs.records(host.store) == [good]
    code, payload = close(host.ws, environ, capsys)
    assert code == 0 and payload["cost_lines"] == ["cost 2k: writers 1k, reviewers 1k"]
    assert task_command.main(["cost"], root=host.ws.root, environ=environ, cwd=str(host.ws.repo)) == 0
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == [
        "task", TASK, OTHER, "mean"]


@pytest.mark.parametrize("torn", ['{"task": "DEMO-0009", "ro', "", "whole\n"], ids=["cut", "empty", "whole"])
def test_a_record_after_a_line_that_was_cut_off_stays_whole(closing, torn: str,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    host, environ = closing
    host.run.mkdir()
    host.store.write_text(torn, encoding="utf-8", newline="\n")
    stored = close(host.ws, environ, capsys)[1]["cost"]
    assert len(stored) == 2 and task_costs.records(host.store) == stored
    text = host.store.read_text(encoding="utf-8")
    assert text.startswith(torn) and "\n\n" not in text and not text.startswith("\n")


@pytest.mark.parametrize("argv", [(), ("--abandon",)], ids=["integrated", "abandoned"])
def test_the_same_close_run_again_records_what_the_limit_cut_off(closing, argv: tuple[str, ...],
                                                                 monkeypatch: pytest.MonkeyPatch,
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    host, environ = closing
    if argv:
        (host.ws.repo / ".git" / "atc" / "integrations.jsonl").unlink()
    with monkeypatch.context() as limited:
        limited.setattr(task_costs, "READ_LIMIT", -1.0)
        code, payload = close(host.ws, environ, capsys, *argv)
    assert code == 0 and payload["cost_lines"][0].endswith("; run the same close again to record it)"), payload
    code, payload = close(host.ws, environ, capsys, *argv)
    assert code == 0 and [entry["role"] for entry in payload["cost"]] == ["writer", "reviewer"]


def test_cost_lists_tasks_and_roles(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    def cost(*argv: str) -> tuple[int, str, str]:
        code = task_command.main(["cost", *argv], root=host.ws.root, environ=host.environ, cwd=str(host.ws.repo))
        said = capsys.readouterr()
        return code, said.out, said.err
    assert cost() == (0, "no cost records\n", "")
    host.run.mkdir()
    rows = [row(OTHER, "writer", 1500, input=3000, calls=2), row(TASK, "coordinator", 10, input=4000, calls=3),
            row(TASK, "writer", 10, input=1000, calls=1), {**row("ATC-0001", "writer"), "project": "root"}]
    host.store.write_text("not json\n{}\n" + "".join(json.dumps(entry) + "\n" for entry in rows), encoding="utf-8")
    code, out, _ = cost()
    assert code == 0 and [line.split() for line in out.splitlines()] == [
        ["task", "total", "coordinator", "unsure", "writers", "reviewers", "calls", "signals"],
        [TASK, "5k", "4k", "50%", "1k", "0k", "4", "-"], [OTHER, "3k", "0k", "-", "3k", "0k", "2", "-"],
        ["mean", "4k", "2k", "2k", "0k", "3"]]
    payload = json.loads(cost("--since", "2030-01-02", "--json")[1])
    json_fields.held("task cost", payload)
    assert [one["task_id"] for one in payload["tasks"]] == [OTHER] and payload["mean"]["total"] == 3000
    code, out, _ = cost(TASK)
    lines = [line.split() for line in out.splitlines()]
    assert code == 0 and lines[0] == [TASK, "coordinator", "writers"] and ["calls", "3", "1"] in lines
    assert [line[0] for line in lines[2:]] == list(task_costs.COUNTS)
    assert cost("DEMO-0009")[2].startswith("ERROR UNKNOWN_TASK ")
    host.store.write_text("", encoding="utf-8")
    commit(host.ws.repo, {f".atc/tasks/{TASK}.yaml": record(TASK, "gone")})
    code, _, err = cost(TASK)
    assert code == 1 and err.startswith("STOP NO_COST_RECORD: ") and err.endswith(f": atc task close {TASK}\n")
    host.store.unlink()
    host.store.mkdir()
    code, _, err = cost()
    assert code == 2 and err.startswith("ERROR COST_STORE ") and "\nhint: check that " in err
