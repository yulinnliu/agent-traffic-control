#!/usr/bin/env python3
"""`atc run`: a command for a task, started when the host has room for it (docs/WORKFLOW.md § Sharing the host)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

from atc_testkit import cores, host, locations, workers

import cli_conventions
import managed_worktree as hw
import task_records
from cli_conventions import Refusal

ROOT = hw.ROOT
POLL_SECONDS = 0.5  # Windows delivers Ctrl+C between two waits, not inside one
END_SECONDS = 10.0  # what an interrupted command gets to end by itself
INTERRUPTED_EXIT = 130


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atc run", allow_abbrev=False, **cli_conventions.form(
        "Run a command for a task when the host has room for it.",
        "atc run ID --memory GIB --minutes N [--processors N] [--gpu-memory GIB] [--server PORT]\n"
        "           [--finish-by HH:MM] -- COMMAND\n\n"
        "It registers what the command needs, waits for it, runs the command in this directory and ends every\n"
        "process the command started. WAIT, START and END lines on stderr say what it waits for and what it\n"
        "used. Claim the peak the last END line gave. Nothing that waits for the host by itself starts inside\n"
        "it: atc test, atc integrate and another atc run stop with HOST_NESTED.",
        exit="the command's code; before it starts: 1 STOP; 2 ERROR; 9 a refusal of the host's settings or worker\n"
             "pool; 130 interrupted",
        see="docs/WORKFLOW.md § Sharing the host"))
    parser.add_argument("task", metavar="ID", help="the task the work is for")
    parser.add_argument("--memory", type=cli_conventions.gib, required=True, metavar="GIB",
                        help="the memory the command's processes use at most, together, and what a --server takes for them")
    parser.add_argument("--minutes", type=cli_conventions.whole_number, required=True, metavar="N",
                        help="how long it runs, as expected")
    parser.add_argument("--processors", type=cli_conventions.whole_number, default=1, metavar="N",
                        help="the processors it keeps busy (default 1); from 3 on it takes the host's test workers")
    parser.add_argument("--gpu-memory", type=cli_conventions.gib, default=0, metavar="GIB",
                        help="the graphics memory it uses; without it, none")
    parser.add_argument("--server", type=cli_conventions.port, metavar="PORT",
                        help="a server the command uses and does not start, by the port it listens on: what it grows by "
                             "counts as the command's memory, and work that names the same port waits")
    parser.add_argument("--finish-by", type=cli_conventions.clock_time, metavar="HH:MM",
                        help="it must end by this time, so it goes first and stops when it cannot")
    return parser


def next_time(clock: tuple[int, int], now: float) -> float:
    """The next moment the local clock shows ``clock``."""
    day = time.localtime(now)
    today, tomorrow = (time.mktime((day.tm_year, day.tm_mon, day.tm_mday + days, *clock, 0, 0, 0, -1)) for days in (0, 1))
    return today if today > now else tomorrow


def check_size(parser: argparse.ArgumentParser, args: argparse.Namespace, settings: host.Settings) -> None:
    """A usage error for a claim this machine can never give."""
    machine = workers.total_memory()
    if args.processors > settings.pool:
        parser.error(f"--processors {args.processors} is more than the host's {settings.pool} test workers")
    if machine is not None and args.memory > machine:
        parser.error(f"--memory {host.gib(args.memory)} is more than the machine's {host.gib(machine)} GiB")
    if settings.graphics is not None and args.gpu_memory > settings.graphics:
        parser.error(f"--gpu-memory {host.gib(args.gpu_memory)} is more than the {host.gib(settings.graphics)} GiB of "
                     f"{host.GRAPHICS_KEY}")


def program(name: str, environ: dict[str, str]) -> str:
    found = shutil.which(name, path=environ.get("PATH"))
    if found is None:
        raise Refusal("COMMAND_NOT_FOUND", f"{name} is no program on PATH", "name a program on PATH; a shell's own "
                      'command needs its shell: pwsh -Command "..."', cli_conventions.ERROR)
    return os.path.abspath(found)


def passed_on(code: int) -> int:
    """``code`` as this process can exit with it: Windows codes above 31 bits as signed, a POSIX signal as a shell does."""
    if os.name == "nt":
        return code - (1 << 32) if code >= 1 << 31 else code
    return 128 - code if code < 0 else code


def run_command(command: list[str], environ: dict[str, str], claim: host.Claim) -> int:
    """Run ``command`` with this process's streams and end its whole tree; an interrupt ends it too and passes on."""
    options = {"creationflags": cores.below_normal()} if os.name == "nt" else {"start_new_session": True}
    process = subprocess.Popen(command, env=environ, **options)
    job = workers.StageJob(process)
    code = None
    try:
        claim.watch(host.Tree(job.handle, process.pid))
        while code is None:
            try:
                code = process.wait(POLL_SECONDS)
            except subprocess.TimeoutExpired:
                continue
        return code
    except KeyboardInterrupt:
        interrupt(process)
        raise
    finally:
        claim.unwatch()
        end_tree(process, job)
        claim.finish(process.returncode if code is None else code)


def interrupt(process: subprocess.Popen) -> None:
    """Give an interrupted command time to end: on Windows the console told it, elsewhere this does."""
    if os.name != "nt":
        signal_group(process.pid, signal.SIGINT)
    try:
        process.wait(END_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def end_tree(process: subprocess.Popen, job: workers.StageJob) -> None:
    job.terminate()
    if os.name != "nt":
        signal_group(process.pid, signal.SIGKILL)
    elif job.handle is None and process.poll() is None:
        process.kill()
    process.wait()
    job.close()


def signal_group(group: int, number: int) -> None:
    try:
        os.killpg(group, number)
    except (ProcessLookupError, PermissionError):  # its last process ended
        pass


def say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def run(args: argparse.Namespace, command: list[str], parser: argparse.ArgumentParser, root: Path,
        environ: dict[str, str]) -> int:
    project = task_records.project_of_task(hw.workspace(root), args.task)
    check_size(parser, args, host.settings(environ))
    started = [program(command[0], environ), *command[1:]]
    need = host.Need(host.RUN, project.name, args.task, args.memory, args.processors, False, args.gpu_memory,
                     args.minutes, None if args.finish_by is None else next_time(args.finish_by, time.time()),
                     args.server)
    claim = None
    try:
        with host.claim(need, environ, say=say) as claim:
            try:
                code = run_command(started, environ, claim)
            except OSError as error:
                raise Refusal("COMMAND_NOT_FOUND", f"{command[0]} cannot be started: {error.strerror or error}",
                              "name a program this system can start", cli_conventions.ERROR) from error
            finally:
                if claim.seconds is not None:
                    say(f"END host: {claim.summary()}")
        return passed_on(code)
    except KeyboardInterrupt:
        what = "the command was ended" if claim is not None else "the command did not start"
        raise Refusal("INTERRUPTED", what, "run it again", INTERRUPTED_EXIT) from None


def main(argv: list[str] | None = None, root: Path = ROOT, environ: dict[str, str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command: list[str] = []
    if "--" in argv:
        at = argv.index("--")
        argv, command = argv[:at], argv[at + 1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    if not command:
        parser.error("a command is required after --")
    try:
        return run(args, command, parser, root, dict(os.environ) if environ is None else environ)
    except Refusal as refusal:
        return cli_conventions.refuse(refusal)
    except locations.Refusal as refusal:
        return cli_conventions.refuse(cli_conventions.from_testkit(refusal))


if __name__ == "__main__":
    sys.exit(main())
