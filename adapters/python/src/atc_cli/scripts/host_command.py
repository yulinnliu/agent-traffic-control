#!/usr/bin/env python3
"""`atc host`: what runs and what waits on this host, and what goes first (docs/WORKFLOW.md § Sharing the host)."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
import contextlib
import json
import os
from pathlib import Path
import sys
import time

from atc_testkit import cores, host, locations, pace, stages, workers

import cli_conventions
import managed_worktree as hw
import task_records
from cli_conventions import Refusal
from run_command import next_time

ROOT = hw.ROOT
AUTO = "auto"
LACKS = {host.MEMORY: "memory", host.PROCESSORS: "processors", host.GRAPHICS: "the graphics card",
         host.CARD: "the graphics card, used by another program or not read yet", host.SERVER: "its server",
         host.QUIET: "the end of a quiet window", host.ORDER: "a place kept before it"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atc host", allow_abbrev=False, **cli_conventions.form(
        "Show what runs and waits on this host, or change the order or the pace.",
        "It lists the work registered by atc run and by verifications; the test runs that hold workers are in\n"
        "atc doctor -v. --first covers what waits under the name and what arrives later the same day; the last\n"
        "call wins, and running work is never stopped. --pace sets how far running work gives way to other\n"
        "programs; running work follows within 5 seconds.",
        exit="0 OK; 1 STOP; 2 ERROR; 9 a refusal of the host's settings or worker pool",
        see="docs/WORKFLOW.md § Sharing the host"))
    order = parser.add_mutually_exclusive_group()
    order.add_argument("--first", metavar="NAME", help="this task or project goes first until midnight")
    order.add_argument("--clear", action="store_true", help="back to the normal order")
    order.add_argument("--pace", choices=(pace.LOW, pace.FULL, AUTO),
                       help="give way now, take the whole host, or go by the settings again")
    parser.add_argument("--until", type=cli_conventions.clock_time, metavar="HH:MM",
                        help="when --pace low or full ends; 3 hours from now when absent")
    cli_conventions.add_json(parser)
    return parser


def named(root: Path, name: str) -> str:
    """``name`` when it is a task of a registered repository or a registered project; else the refusal."""
    ws = hw.workspace(root)
    if task_records.RECORD_ID.fullmatch(name):
        task_records.project_of_task(ws, name)
        return name
    return hw.project(ws, name).name


def reading(environ: dict[str, str], now: float) -> dict:
    """The registered work, the running and the waiting in their order, as `--json` prints it."""
    settings = host.settings(environ)
    found = host.look(environ, settings)
    directory = stages.pool_directory(environ)
    paced, read = pace.look(directory, settings, now)
    verdicts = host.startable(found, settings, now, paced.pace == pace.LOW)
    first = host.named_first(directory, now)

    def shown(work: host.Work) -> dict:
        need = work.need
        return {"project": need.project, "task_id": need.task, "kind": need.kind, "pid": work.pid,
                "memory": need.memory, "used": work.used, "processors": need.processors,
                "gpu_memory": need.gpu_memory, "server": need.server, "minutes": need.minutes,
                "seconds": round(max(0, now - work.since))}
    return {"running": [shown(work) for work in sorted(found.running, key=lambda work: work.since)],
            "waiting": [{**shown(work), "place": place, "lacks": sorted(verdicts[work.id].lacks),
                         "kept": host.is_kept(work, found, settings, now)}
                        for place, work in enumerate(host.in_order(found, settings, now), 1)],
            "first": None if first is None else {"name": first[0], "until": first[1]},
            "pace": {"pace": paced.pace, "cause": paced.cause, "entry": paced.entry, "until": paced.until,
                     "moves": cores.movable(), "read": read}}


def pace_line(found: dict) -> str:
    """``low: quiet window to 09:30`` of the field ``pace``."""
    shown = found["pace"]
    line = pace.text(pace.Pace(shown["pace"], shown["cause"], shown["until"], shown["entry"]))
    if shown["cause"] is None and not shown["read"]:
        line += "; the running programs were not read"
    if shown["pace"] == pace.LOW and not shown["moves"]:
        line += "; running work is not moved"
    return line


def running_line(work: dict) -> str:
    memory = f"memory {host.gib(work['used'])} of" if work["used"] is not None else "memory not measured, claims"
    line = (f"  runs   {work['project']} {work['task_id']} {work['kind']}, {workers._minutes(work['seconds'])} of about "
            f"{work['minutes']}m, {memory} {host.gib(work['memory'])} GiB")
    if work["processors"]:
        line += f", {work['processors']} processors"
    if work["gpu_memory"]:
        line += f", graphics memory {host.gib(work['gpu_memory'])} GiB"
    if work["server"] is not None:
        line += f", server on port {work['server']}"
    return line


def waiting_line(work: dict) -> str:
    lacks = f"for {' and '.join(LACKS[lack] for lack in work['lacks'])}" if work["lacks"] else "about to start"
    return (f"  wait {work['place']} {work['project']} {work['task_id']} {work['kind']}, "
            f"{workers._minutes(work['seconds'])}, {lacks}" + ("; its place is kept" if work["kept"] else ""))


def lines(found: dict) -> list[str]:
    first = found["first"]
    return [f"OK host: {len(found['running'])} runs, {len(found['waiting'])} wait; "
            f"first: {first['name'] if first else 'none'}", f"  pace   {pace_line(found)}",
            *map(running_line, found["running"]), *map(waiting_line, found["waiting"])]


def change(directory: Path, first: str | None, size: int) -> None:
    """Name ``first`` as what goes first; with ``None``, nothing."""
    pool = workers.Pool(directory, size)
    with _writing(pool.directory / host.FIRST_FILE):
        if first is None:
            host.clear_first(pool.directory)
        else:
            host.put_first(pool.directory, first, time.time())


def set_pace(directory: Path, chosen: str, until: float | None, size: int) -> tuple[str, str]:
    """Set the pace by hand to ``until``, or go back to the settings with ``auto``; the verdict and its line."""
    pool = workers.Pool(directory, size)
    with _writing(pool.directory / pace.HAND_FILE):
        pace.put_hand(pool.directory, None if chosen == AUTO else chosen, until)
    if chosen == AUTO:
        return "RESET", "RESET host pace"
    return "UPDATED", f"UPDATED host pace: {chosen} until {host.clock_time(until)}"


@contextlib.contextmanager
def _writing(path: Path) -> Iterator[None]:
    try:
        yield
    except OSError as error:
        raise Refusal("WRITE_FAILED", f"{path}: {error.strerror or error}",
                      "make the file writable, then run it again", cli_conventions.ERROR) from error


def main(argv: list[str] | None = None, root: Path = ROOT, environ: dict[str, str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.until is not None and args.pace not in (pace.LOW, pace.FULL):
        parser.error("--until goes with --pace low or --pace full")
    environ = dict(os.environ) if environ is None else environ
    try:
        verdict, said = "OK", None
        if args.first is not None or args.clear:
            name = None if args.clear else named(root, args.first)
            change(stages.pool_directory(environ), name, host.settings(environ).pool)
            verdict, said = (("RESET", "RESET host order") if name is None
                             else ("UPDATED", f"UPDATED host order: {name} first until midnight"))
        if args.pace is not None:
            now = time.time()
            verdict, said = set_pace(stages.pool_directory(environ), args.pace,
                                     now + pace.HAND_SECONDS if args.until is None else next_time(args.until, now),
                                     host.settings(environ).pool)
        if args.json:
            print(json.dumps({"verdict": verdict, **reading(environ, time.time())}, indent=2))
        else:
            print(said or "\n".join(lines(reading(environ, time.time()))))
        return cli_conventions.OK
    except Refusal as refusal:
        return cli_conventions.refuse(refusal, args.json)
    except locations.Refusal as refusal:
        return cli_conventions.refuse(cli_conventions.from_testkit(refusal), args.json)


if __name__ == "__main__":
    sys.exit(main())
