"""The start and the end of a verification as registered work of the host (docs/WORKFLOW.md § Sharing the host): what
it claims, from its project's last runs, and what it used."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
import contextlib
import json
import math
import os
from pathlib import Path
import sys

from atc_testkit import host, locations, stages, workers

from integration_stop import stop
from integration_target import Target

FIGURES = "verifications"
KEPT_RUNS = 10
FIRST_MEMORY = 5 * workers.GIB  # what a project's first verification claims
MARGIN = 1.25  # for a peak between two samples
TIMED_OUT = 124  # the exit code of a verifier its time limit ended


def _figures_file(environ: Mapping[str, str], project: str) -> Path:
    return stages.pool_directory(environ) / FIGURES / f"{project}.json"


def figures(environ: Mapping[str, str], project: str) -> list[dict]:
    """The peak and the length of ``project``'s last verifications, oldest first; none with no readable file."""
    try:
        runs = json.loads(_figures_file(environ, project).read_text(encoding="utf-8"))["runs"]
        return [{"peak": int(run["peak"]), "seconds": float(run["seconds"])} for run in runs]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _keep(environ: Mapping[str, str], project: str, peak: int, seconds: float) -> None:
    """Add one verification to ``project``'s figures; a file that cannot be written loses only this line."""
    path = _figures_file(environ, project)
    runs = [*figures(environ, project), {"peak": peak, "seconds": round(seconds, 1)}][-KEPT_RUNS:]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps({"runs": runs}), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass


def need(environ: Mapping[str, str], project: str, task: str, timeout: float) -> host.Need:
    """What a verification of ``project`` for ``task`` claims. Its processors are the ones ``host_outside_pool`` gives
    the project; without one its own test runner takes the tokens."""
    runs = figures(environ, project)
    memory = math.ceil(max(run["peak"] for run in runs) * MARGIN) if runs else FIRST_MEMORY
    seconds = max(run["seconds"] for run in runs) if runs else timeout
    outside = host.settings(environ).outside.get(project, 0)
    return host.Need(host.VERIFICATION, project, task, memory, outside, not outside, 0, max(1, math.ceil(seconds / 60)))


@contextlib.contextmanager
def claimed(t: Target, task: str, label: str, environ: Mapping[str, str]) -> Iterator[host.Claim]:
    """Hold the host's room for the verification of ``t`` for the block; ``label`` is the command that asks. Past the
    host's limit the wait stops with ``VERIFIER_TURN_TIMEOUT`` and exit 3."""
    with contextlib.ExitStack() as held:
        try:
            claim = held.enter_context(host.claim(need(environ, t.project, task, t.timeout), environ, say=say,
                                                  label=label))
        except locations.Refusal as refusal:
            if refusal.token != host.TURN_TIMEOUT:
                raise
            raise stop(host.TURN_TIMEOUT, f"the verification of {t.reviewed} {refusal.detail}; nothing was judged",
                       after_candidate=True) from None
        yield claim


def ended(claim: host.Claim, code: int | None, judged: bool, environ: Mapping[str, str]) -> None:
    """The verifier ended with ``code``, ``None`` past its time limit; one that ``judged`` its candidate, whatever it
    said, counts in its project's figures."""
    claim.finish(TIMED_OUT if code is None else code)
    if not claim.registered:
        return
    say(f"END host: {claim.summary()}")
    if judged and claim.peak is not None:
        _keep(environ, claim.need.project, claim.peak, claim.seconds or 0.0)


def say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)
