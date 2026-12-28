"""The mutant run behind ``atc test ID --mutants`` (docs/TESTKIT.md § ``atc test ID --mutants FILE``)."""
from __future__ import annotations

import argparse
import contextlib
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ElementTree

from . import elapsed, inputs, lines, mutant_baseline, scratch, stages, testrun, timing
from . import workers as host_workers
from .git import git_env
from .locations import Refusal

MUTANT_SECONDS = 900.0
SUMMARY_WIDTH = 150
KILLED, SURVIVED, INCONCLUSIVE, NOT_COVERED = "KILLED", "SURVIVED", "INCONCLUSIVE", "NOT_COVERED"
BASELINE_STAGE, MUTANT_STAGE = "baseline", "mutant:"
KILL_FAILURE, KILL_ASSERTION = "failure", "assertion"
# The start of a junit failure message that kills a mutant under the assertion rule.
ASSERTION_FAILURE = re.compile(r"(?:AssertionError|assert |Failed: DID NOT RAISE)")
JUNIT = "junit"
MUTANTS_COMMAND = "mutants"
# The key of a mutant in ``mutants-selected.json`` whose ``tests`` are all the selection's: it named none of its own.
SELECTED = "selected"


def execute(tree_argument: str, scratch_argument: str, python_argument: str, pytest_arguments: Sequence[str],
            environ: MutableMapping[str, str], *, task: str, timeout: float | None = None,
            junit: Path | None = None, recording: lines.Prepared | None = None) -> testrun.Result:
    """One captured pytest run of a mutant; a refusal raises ``Refusal`` with its token and exit code. With
    ``recording`` the run records the lines each test runs (docs/TESTKIT.md § ``atc test ID --mutants FILE``)."""
    tree = testrun.resolve_tree(tree_argument)
    python = testrun.resolve_python(python_argument)
    root, place = testrun.locate_scratch(scratch_argument, environ)
    testrun.claim_scratch(root, place, tree, task)
    private = testrun.isolate(tree, place, python, environ)
    child = testrun.child_environment(tree, place, environ)
    if recording is not None:
        child = lines.environment(recording, tree, child)
        pytest_arguments = ["-p", lines.PLUGIN, *pytest_arguments]
    command = testrun.pytest_command(python, tree, place, child, private, pytest_arguments, junit)
    return testrun.capture(command, tree, child, private, timeout)


def verify_commit(worktree: str, sha: str) -> None:
    """Refuse a ``<sha>`` that names no commit in ``worktree`` with ``SHA_NOT_FOUND`` (exit 9)."""
    try:
        found = subprocess.run(["git", "-C", worktree, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"],
                               capture_output=True, text=True, env=git_env(), stdin=subprocess.DEVNULL,
                               creationflags=scratch.WINDOW_HIDDEN)
    except OSError as error:
        raise Refusal("SHA_NOT_FOUND", f"{sha} in {worktree}: {error}") from error
    if found.returncode != 0:
        raise Refusal("SHA_NOT_FOUND", f"{sha} names no commit in {worktree}")


def _unasserted(junit: Path) -> str | None:
    """Why the junit report shows a run that did not fail by assertion alone; ``None`` when it did."""
    try:
        cases = list(ElementTree.parse(junit).getroot().iter("testcase"))
    except (OSError, ElementTree.ParseError) as error:
        return f"no junit report ({type(error).__name__})"
    errored = [case for case in cases if case.find("error") is not None]
    if errored:
        return f"errored: {errored[0].find('error').get('message', '')}"
    for case in cases:
        failure = case.find("failure")
        if failure is not None and not ASSERTION_FAILURE.match(failure.get("message", "")):
            return f"failed by {failure.get('message', '')!r}, not by an assertion"
    return None


XDIST_STOPPED = re.compile(r"xdist\.dsession\.Interrupted: stopping after \d+ failures?\b")


def _verdict(result: testrun.Result, junit: Path | None = None) -> tuple[str, str]:
    """``SURVIVED`` on a pass, ``KILLED`` on a failed test, and ``INCONCLUSIVE`` on any other ending of the run.

    With ``junit``, the assertion rule: a failed run kills only when every failure in that report is an assertion
    and no test errored.
    """
    if result.code is None:
        return INCONCLUSIVE, f"timed out after {MUTANT_SECONDS:.0f} seconds"
    failed = next((line for line in result.lines if line.startswith("FAILED")), None)
    code = result.code
    if code == testrun.PYTEST_INTERRUPTED and any(XDIST_STOPPED.search(line) for line in result.lines):
        code = 1  # pytest-xdist ends a run that reached -x's one failure as an interrupt
    if code == 1 and failed:
        why = _unasserted(junit) if junit is not None else None
        if why is not None:
            return INCONCLUSIVE, why[:SUMMARY_WIDTH]
        return KILLED, failed[:SUMMARY_WIDTH]
    last = next((line for line in reversed(result.lines) if line.strip()), "")
    if result.code == 0:
        return SURVIVED, last[:SUMMARY_WIDTH]
    errored = next((line for line in result.lines if line.startswith("ERROR")), last)
    return INCONCLUSIVE, f"pytest exit {result.code}: {errored}"[:SUMMARY_WIDTH]


class _Aborted(Exception):
    """A run that stops before its last mutant: the message and exit code."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def _rewrite(target: Path, data: bytes) -> None:
    """Replace a file's bytes and move it past its last whole second, which a bytecode cache records with the size."""
    before = int(target.stat().st_mtime)
    target.write_bytes(data)
    if int(target.stat().st_mtime) <= before:
        os.utime(target, (before + 1, before + 1))


def _apply(tree: Path, mutant: Mapping, touched: set[str], originals: dict[Path, bytes]) -> None:
    for edit in mutant["edits"]:
        target = tree / edit["path"]
        data = target.read_bytes()
        originals.setdefault(target, data)
        old, new = edit["old"].encode(), edit["new"].encode()
        if b"\r\n" in data:
            old, new = old.replace(b"\n", b"\r\n"), new.replace(b"\n", b"\r\n")
        count = data.count(old)
        if count != 1:
            raise _Aborted(f"{mutant['label']}: `old` occurs {count} times in {edit['path']}, need exactly 1")
        _rewrite(target, data.replace(old, new))
        touched.add(edit["path"])


MUTANTS_SHAPE = ('a JSON list of {"label": TEXT, "edits": [{"path": PATH, "old": TEXT, "new": TEXT}], '
                 '"tests"?: [ARG], "kill_rule"?: "failure" | "assertion"}; edit paths and tests are relative to the '
                 'repository root')


def _relative(path: str) -> bool:
    return not (PurePosixPath(path).is_absolute() or re.match(r"^[A-Za-z]:", path) or path.startswith("\\"))


def mutants_problem(entries: object) -> str | None:
    """The first way ``entries`` breaks the mutants file shape, or None."""
    if not isinstance(entries, list) or not entries:
        return "the top level is not a non-empty JSON list of mutants"
    for index, mutant in enumerate(entries):
        if not isinstance(mutant, dict):
            return f"mutant {index} is not an object"
        label = mutant.get("label")
        if not isinstance(label, str) or not label.strip():
            return f"mutant {index} has no label"
        edits = mutant.get("edits")
        if not isinstance(edits, list) or not edits:
            return f"{label}: edits is not a non-empty list"
        for edit in edits:
            if not isinstance(edit, dict) or not all(isinstance(edit.get(key), str) for key in ("path", "old", "new")):
                return f"{label}: an edit is not {{path, old, new}} as text"
            if not _relative(edit["path"]):
                return f"{label}: edit path {edit['path']} is not relative to the repository root"
        tests = mutant.get("tests", [])
        if not isinstance(tests, list) or not all(isinstance(test, str) for test in tests):
            return f"{label}: tests is not a list of pytest arguments"
        if mutant.get("kill_rule", KILL_FAILURE) not in (KILL_FAILURE, KILL_ASSERTION):
            return f"{label}: kill_rule {mutant['kill_rule']!r} is not {KILL_FAILURE} or {KILL_ASSERTION}"
    return None


def read_mutants(path: str | os.PathLike[str]) -> list[dict]:
    """The mutants of ``path``; Refusal ``MUTANTS_INVALID`` naming the first problem (§ ``MUTANTS_SHAPE``)."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise Refusal("MUTANTS_INVALID", f"{path}: cannot be read ({getattr(exc, 'strerror', None) or exc})") from None
    try:
        entries = json.loads(text)
    except ValueError as exc:
        raise Refusal("MUTANTS_INVALID", f"{path}: not JSON ({exc})") from None
    problem = mutants_problem(entries)
    if problem:
        raise Refusal("MUTANTS_INVALID", f"{path}: {problem}")
    return entries


@dataclass(frozen=True)
class Session:
    """One checked mutant run: its request, its places and the environment its children get."""
    args: argparse.Namespace
    environ: MutableMapping[str, str]
    root: Path
    place: Path
    tree: Path
    worktree: str
    commit: str
    python: str
    entries: list[dict]
    tests: list[str]
    private: bool
    recording: lines.Prepared | None
    child: dict[str, str]


def run(argv: Sequence[str], environ: MutableMapping[str, str] | None = None) -> int:
    """``<scratch> <sha> <worktree> <mutants.json> --python <py> --tests <path>...``.

    The command holds the scratch's mutants lock from before the pristine check to its end, the baseline's host
    worker tokens for the baseline, and then what the mutants still to run can use (docs/TESTKIT.md § Host worker
    budget).
    """
    with contextlib.ExitStack() as stack:
        return _run(build_parser().parse_args(argv), os.environ if environ is None else environ, stack)


@dataclass
class _Tokens:
    """The host worker tokens of one mutant run, which only ever shrink after the baseline."""
    budget: host_workers.Budget
    grant: host_workers.Grant

    def keep(self, count: int) -> None:
        self.grant = self.budget.release(self.grant, keep=count, record=False)


def failed_tests(result: testrun.Result) -> list[str]:
    """The node IDs of the ``FAILED`` and ``ERROR`` lines of a run."""
    return [line.split(" ", 1)[1].split(" - ", 1)[0] for line in result.lines
            if line.startswith(("FAILED ", "ERROR ")) and " " in line]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atc test --mutants", allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Apply each mutant alone to <scratch>/tree and run the tests on it, after a baseline run in\n"
                    "parallel on the host's workers, or reused from the last passed baseline of the same inputs,\n"
                    "tests, recorder and testkit, in this scratch or another of the task.",
        epilog="Exit: 0 when every mutant ran and was killed and every file is restored; 1 for a survivor (named\n"
               "on the last line), a red baseline, an aborted run or a restore mismatch; 9 for a refusal before the\n"
               "baseline (MUTANTS_RUNNING while another run holds the scratch, TREE_NOT_PRISTINE for a file left\n"
               "mutated, STALL_SECONDS_INVALID for a bad ATC_TEST_STALL_SECONDS), 8 for an import-guard refusal; 124\n"
               "when the wait for host workers passes 900 seconds, 130 when that wait is interrupted.\n"
               "See: docs/TESTKIT.md § Commands")
    parser.add_argument("scratch", metavar="NAME", help="scratch name; NAME/tree holds the export of SHA")
    parser.add_argument("sha", metavar="SHA",
                        help="commit the export was made from; touched files are compared with it at the end")
    parser.add_argument("worktree", metavar="DIR", help="repository that holds SHA")
    parser.add_argument("mutants", metavar="FILE",
                        help="JSON list of mutants: {label, edits: [{path, old, new}], tests?: [...], kill_rule?}, paths "
                             "relative to the tree; a mutant's own tests and kill_rule replace --tests and --kill-rule "
                             "for it")
    parser.add_argument("--task", required=True, metavar="ID",
                        help="the task the scratch belongs to, for example ATC-0008; a scratch registered to another "
                             "task is refused")
    parser.add_argument("--python", metavar="PATH",
                        help="interpreter that runs pytest: a path, or a name on PATH (default: the copy's own .venv, "
                             "in the directory the scratch's registry line names, else in NAME/tree)")
    parser.add_argument("--tests", nargs="+", required=True, metavar="ARG",
                        help="pytest arguments naming the tests that judge a mutant")
    parser.add_argument("--lines", action="store_true",
                        help="record the lines each baseline test runs and judge each mutant by the tests that ran "
                             "the lines it edits; a mutant no baseline test runs is NOT_COVERED")
    parser.add_argument("--kill-rule", choices=(KILL_FAILURE, KILL_ASSERTION), default=KILL_FAILURE,
                        help="failure (default): any failed test kills; assertion: only a run whose every failure "
                             "is an assertion, with no test errored, kills")
    parser.add_argument("--verifier-argv", metavar="FILE",
                        help="the project's verifier argv file, which classifies the commit's input set: the baseline "
                             "is then keyed by the input digest, else by the commit")
    return parser


def _prepare(args: argparse.Namespace, environ: MutableMapping[str, str], stack: contextlib.ExitStack) -> Session:
    """Every check that can refuse, the scratch's claim and lock, then the isolation, in this order."""
    testrun.check_task(args.task)
    stages.export_stall(environ)
    worktree = os.path.abspath(args.worktree)
    verify_commit(worktree, args.sha)
    commit = (testrun.git_lines(worktree, "rev-parse", f"{args.sha}^{{commit}}") or [args.sha])[0]
    python = testrun.resolve_python(args.python) if args.python else None
    entries = read_mutants(args.mutants)
    root, place = testrun.locate_scratch(args.scratch, environ)
    tree = testrun.resolve_tree(str(place / "tree"))
    python = python or testrun.copy_interpreter(root, place)
    timing.resolve(environ)
    private = testrun.private_desktop(environ)
    testrun.claim_scratch(root, place, tree, args.task)
    tree = place / "tree"
    stack.enter_context(scratch.mutants_lock(place))
    testrun.check_pristine(tree, worktree, commit, [*testrun.touched_before(place),
                                                    *(edit["path"] for entry in entries for edit in entry["edits"])])
    if private:
        print(testrun.EXCLUSION_NOTE, flush=True)
    tests = testrun.distinct_tests([*args.tests, *(test for entry in entries for test in entry.get("tests", ()))])
    recording = lines.pristine(place, tree, entries) if args.lines else None
    testrun.isolate(tree, place, python, environ)
    child = testrun.child_environment(tree, place, environ)
    return Session(args, environ, root, place, tree, worktree, commit, python, entries, tests, private, recording,
                   child)


class _Runs:
    """The pytest runs of one session, numbered and timed: the last run's result and seconds are kept."""

    def __init__(self, session: Session):
        self.session = session
        self.attempts = 0
        self.result: testrun.Result | None = None
        self.seconds = 0.0
        self.clock = elapsed.Clock.create(session.args.task, session.args.sha, MUTANTS_COMMAND,
                                          stages.pool_directory(session.environ), session.environ, session.tree)
        self.clock.select(elapsed.EXPLICIT, f"{len(session.tests)} tests")

    def attempt(self, label: str, tests: Sequence[str], rule: str = KILL_FAILURE, stage: str = BASELINE_STAGE,
                recorded: lines.Prepared | None = None, options: Sequence[str] = ()) -> tuple[str, str]:
        """Run ``tests`` on the tree as it is and record the stage's time; the verdict and its summary."""
        session = self.session
        junit = None
        if rule == KILL_ASSERTION:
            reports = session.place / JUNIT
            reports.mkdir(exist_ok=True)
            junit = reports / f"{self.attempts:03d}-{testrun.LABEL_CHARACTERS.sub('_', label)[:40]}.xml"
            junit.unlink(missing_ok=True)
        self.attempts += 1
        tests = testrun.distinct_tests(tests)
        started = time.monotonic()
        result = execute(str(session.tree), str(session.place), session.python,
                         ["-x", *options, *lines.arguments(tests, session.place, f"{self.attempts:03d}")],
                         session.environ, task=session.args.task, timeout=MUTANT_SECONDS, junit=junit,
                         recording=recorded)
        verdict = _verdict(result, junit)
        word = verdict[0] if stage != BASELINE_STAGE else ("PASS" if verdict[0] == SURVIVED else "FAIL")
        self.result, self.seconds = result, time.monotonic() - started
        self.clock.stage(stage, self.seconds, testrun.run_workers([*options, *tests]), word, summary=verdict[1])
        return verdict


def _baseline(runs: _Runs, stored: Mapping | None, arguments: list[str],
              recording: lines.Prepared | None, boot: Path | None = None) -> str | None:
    """The baseline's summary, ``""`` for a reused record and ``None`` after ``BASELINE-RED``. A baseline that records
    runs with the boot at ``boot``, removed after it, or notes that its ``-I`` and ``-E`` children are not recorded."""
    if stored is not None:
        source = stored.get("reused_from")
        origin = f" from {source.get('scratch')}" if isinstance(source, dict) else ""
        print(f"BASELINE-OK reused{origin} {stored.get('time', '')} ({stored.get('seconds', 0):.1f}s, workers "
              f"{stored.get('workers', 1)}) {stored.get('summary', '')}", flush=True)
        return ""
    if testrun.run_workers(arguments) > 1 and not any(item.startswith("--dist") for item in arguments):
        arguments = [*arguments, "--dist", "loadgroup"]
    if recording is not None and boot is None:
        print(lines.NO_BOOT.format(python=runs.session.python), flush=True)
    try:
        if recording is not None and boot is not None:
            lines.install_boot(boot)
            recording.booted = lines.real(runs.session.python)
        verdict, summary = runs.attempt("baseline", arguments, recorded=recording)
    finally:
        if recording is not None and boot is not None:
            lines.remove_boot(boot)
    if verdict != SURVIVED:
        failed = failed_tests(runs.result)
        print(f"BASELINE-RED {summary}" + (f"; failed: {', '.join(failed)}" if failed else ""), flush=True)
        return None
    print(f"BASELINE-OK {summary}", flush=True)
    return summary


def _judge(runs: _Runs, choices: Mapping[str, lines.Choice], plan: Sequence[tuple[dict, int]],
           tokens: _Tokens) -> int:
    """Apply, run and restore each mutant of ``plan``, giving back before each the tokens that neither it nor a later
    one uses, then check every touched file against its object; the exit code."""
    session = runs.session
    args, place, tree, entries = session.args, session.place, session.tree, session.entries
    touched: set[str] = set()
    survivors: list[str] = []
    aborted = finished = 0
    try:
        for mutant, count in plan:
            originals: dict[Path, bytes] = {}
            try:
                choice = choices.get(mutant["label"])
                if choice is not None and choice.kind == lines.UNCOVERED:
                    print(f"{NOT_COVERED} {mutant['label']} -> {lines.uncovered(choice)}", flush=True)
                    finished += 1
                    survivors.append(mutant["label"])
                    continue
                tokens.keep(count)
                if choice is not None and choice.note:
                    print(f"NOTE {mutant['label']}: {choice.note}; judged by its file-level tests", flush=True)
                with (place / testrun.TOUCHED).open("a", encoding="utf-8") as listing:
                    listing.write("".join(edit["path"] + "\n" for edit in mutant["edits"]))
                _apply(tree, mutant, touched, originals)
                rule = mutant.get("kill_rule", args.kill_rule)
                if rule not in (KILL_FAILURE, KILL_ASSERTION):
                    raise Refusal("MUTANT_INVALID", f"{mutant['label']}: kill_rule {rule!r} is not "
                                                    f"{KILL_FAILURE} or {KILL_ASSERTION}")
                tests = choice.tests if choice is not None else mutant.get("tests") or args.tests
                own = testrun.worker_option(tests) is not None
                options = ["-n", str(count), "--dist", "loadgroup"] if count > 1 and not own else ()
                verdict, summary = runs.attempt(mutant["label"], tests, rule, f"{MUTANT_STAGE}{mutant['label']}",
                                                options=options)
                print(f"{verdict:<8} {mutant['label']} -> {summary}", flush=True)
                finished += 1
                if verdict == SURVIVED:
                    survivors.append(mutant["label"])
                elif verdict == INCONCLUSIVE:
                    aborted = 1
                    break
            finally:
                for target, data in originals.items():
                    _rewrite(target, data)
    except _Aborted as abort:
        print(str(abort), file=sys.stderr, flush=True)
        aborted = abort.code
    except Refusal as refusal:
        print(f"{refusal.token} {refusal.detail}", file=sys.stderr, flush=True)
        aborted = refusal.code
    except Exception as error:  # noqa: BLE001 - the restore check and the last line report every ending of the list
        print(f"{type(error).__name__}: {error}", file=sys.stderr, flush=True)
        aborted = 1

    mismatched = False
    for path in sorted(touched):
        same = (inputs.text_digest((tree / path).read_bytes())
                == inputs.text_digest(testrun.blob_at(session.worktree, args.sha, path)))
        mismatched |= not same
        print("restored-ok" if same else "RESTORE-MISMATCH", path, flush=True)
    counted = f"{finished} of {len(entries)}" if aborted else finished
    print(f"done: {counted} mutants, {len(survivors)} survived", *survivors, flush=True)
    return aborted or (1 if mismatched or survivors else 0)


def _run(args: argparse.Namespace, environ: MutableMapping[str, str],
         stack: contextlib.ExitStack) -> int:
    session = _prepare(args, environ, stack)
    tree_entries = mutant_baseline.commit_tree(session.worktree, session.commit)
    boot = lines.boot_place(session.python, session.place) if session.recording is not None else None
    key = mutant_baseline.record_key(session.commit, session.tests, bool(args.lines), session.recording,
                                     session.python, session.place, session.private, boot is not None)
    stored = mutant_baseline.reusable(session.place, key, session.recording, tree_entries)
    # A refusal of the pool comes after the reuse's NOTE and before the old record is deleted.
    budget = stages.open_budget(f"atc test --mutants {args.scratch}", environ, root=Path(session.worktree),
                                max_wait=MUTANT_SECONDS, quiet=True)
    recording = session.recording
    if stored is None:
        stored, recording = mutant_baseline.renew(session.root, session.place, session.tree, args.task, key,
                                                  session.commit, session.entries, recording, tree_entries)
    # One grant, sized for the baseline's tests, serves the baseline and, shrinking, every mutant: a mutant's tests are
    # among them.
    sizing = testrun.size_workers(session.tests, session.python, session.tree, session.place, session.child,
                                  session.private, environ, budget)
    try:
        grant = budget.acquire("mutants", sizing.want, sizing.floor)
    except KeyboardInterrupt:
        print(testrun.QUEUE_INTERRUPTED, flush=True)
        return testrun.INTERRUPTED_EXIT
    tokens = _Tokens(budget, grant)
    stack.callback(tokens.keep, 0)
    if budget.active:
        environ[host_workers.HELD] = budget.held_id()
    runs = _Runs(session)
    shared = grant.shared_line("mutants", sizing.want)
    if shared:
        print(shared, flush=True)
    arguments, workers_line = testrun.granted_arguments(sizing.arguments, grant, sizing.want, sizing.workers)
    if workers_line:
        print(workers_line, flush=True)
        budget.annotate(limit=workers_line)
    summary = _baseline(runs, stored, arguments, recording, boot)
    if stored is None:
        budget.record_stage(grant.count)
    if summary is None:
        return 1
    choices = _choices(session.entries, args.tests, session.tree, session.place, recording)
    plan = judging_order(session.entries, choices, args.tests, grant.count, sizing.xdist)
    tokens.keep(max(count for _, count in plan))
    if stored is None:
        classified = mutant_baseline.classified_inputs(session.tree, session.worktree, session.commit, tree_entries,
                                                       args.verifier_argv, session.child)
        mutant_baseline.keep_record(session.place, {
            **key, "inputs": classified or key["inputs"], "sha": session.commit, "recorded": bool(choices),
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "summary": summary,
            "seconds": round(runs.seconds, 1), "workers": testrun.run_workers(arguments)})
    return _judge(runs, choices, plan, tokens)


def judging_order(entries: Sequence[dict], choices: Mapping[str, lines.Choice], tests: Sequence[str], granted: int,
                  xdist: bool) -> list[tuple[dict, int]]:
    """Each mutant with the tokens it uses (``mutant_workers``): those no test runs first, with 0, then the most
    first, so the tokens a mutant does not use are used by none after it; in the file's order among equals."""
    def count(mutant: Mapping) -> int:
        choice = choices.get(mutant["label"])
        if choice is not None and choice.kind == lines.UNCOVERED:
            return 0
        own = choice.tests if choice is not None else mutant.get("tests") or tests
        return mutant_workers(own, choice, granted) if xdist else 1

    return sorted(((mutant, count(mutant)) for mutant in entries), key=lambda item: (item[1] > 0, -item[1]))


def mutant_workers(tests: Sequence[str], choice: lines.Choice | None, granted: int) -> int:
    """The tokens a mutant uses, within the command's grant: one per ``stages.ITEMS_PER_WORKER`` tests its line record
    names, the whole grant for file-level tests, the count of an ``-n`` among its own tests (the whole grant for one
    that is no number). It runs on that many workers, 1 in process, unless its own ``-n`` decides them."""
    option = testrun.worker_option(tests)
    if option is not None:
        return max(1, min(granted, int(option[2]) if option[2].isdigit() else granted))
    if choice is not None and choice.kind == lines.BY_LINES:
        named = sum(1 for test in tests if "::" in test and not test.startswith("-"))
        return max(1, min(granted, -(-named // stages.ITEMS_PER_WORKER)))
    return max(1, granted)


def names_no_tests(entry: Mapping) -> bool:
    """Whether a mutant names no ``tests`` of its own: none in its entry, or only those the selection filled in
    (``SELECTED``)."""
    return entry.get(SELECTED) is True or not entry.get("tests")


def _choices(entries: Sequence[Mapping], tests: Sequence[str], tree: Path, place: Path,
             recording: lines.Prepared | None) -> dict[str, lines.Choice]:
    """Each mutant's tests by the baseline's line record, written to ``<scratch>/mutants-covered.json``; none
    without a recording, and only a note when the recorder did not start."""
    if recording is None:
        return {}
    record = lines.read(recording.data)
    if record is None:
        print(lines.NOT_RECORDED, flush=True)
        return {}
    choices = {entry["label"]: lines.choose(entry, entry.get("tests") or tests, tree, recording, record,
                                            widen=names_no_tests(entry))
               for entry in entries}
    (place / lines.COVERED).write_text(json.dumps(
        [{"label": label, "judged_by": choice.kind, "lines": choice.lines, "tests": choice.tests,
          **({"note": choice.note} if choice.note else {}), **({"unreached": choice.unreached} if choice.unreached
                                                               else {})} for label, choice in choices.items()],
        indent=1), encoding="utf-8")
    unreached = place / lines.UNREACHED_LIST
    if record.unreached:
        print(lines.UNREACHED_NOTE.format(count=len(record.unreached)), flush=True)
        unreached.write_text(json.dumps(record.unreached, indent=1), encoding="utf-8")
    else:
        unreached.unlink(missing_ok=True)
    return choices
