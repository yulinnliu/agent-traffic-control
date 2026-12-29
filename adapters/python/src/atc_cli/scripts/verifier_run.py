"""One run of a project's verifier: its process tree, its clock and its log (docs/TESTKIT.md § Running and logging)."""
from __future__ import annotations

from collections.abc import Callable
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import tempfile
import time

from atc_testkit import cores, host, pace, stages, workers as host_workers
from integration_stop import Refused, program_hint

WAIT_GRACE = 30.0  # seconds past the verifier's own wait limit before its clock ends it
WAIT_POLL = 5.0
LEAST_WAIT = 0.05  # seconds: at a low pace a wait uses up a part of what is left, and the waits would shrink to 0
ECHO_POLL = 1.0  # seconds between looks at a running verifier's log when its lines are echoed
LOG_STDOUT, LOG_STDERR = "--- stdout ---", "--- stderr ---"
TAIL_LINES = 20
KEPT = "working directory kept: "  # the line `atc-testkit`'s verifier ends a refusal with
TOKEN_LINE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*")


class _ProcessTree:
    """Every process the verifier starts, tracked so all of them end together.

    Windows: a Job Object with KILL_ON_JOB_CLOSE, which follows processes
    through re-parenting. POSIX: the verifier's own session/process group.
    """

    FALLBACK_WARNING = (
        "verifier process tree is not isolated by a Job Object ({stage} failed); "
        "a descendant re-parented past the verifier may outlive the verification"
    )

    def __init__(self) -> None:
        self.job = None
        self.sweeper: cores.Sweeper | None = None
        self.warning: str | None = None
        self.pacer: pace.Pacer | None = None
        self.held: pace.Held | None = None
        if sys.platform == "win32":
            self.job = _create_kill_on_close_job()
            if self.job is None:
                self.warning = self.FALLBACK_WARNING.format(stage="job creation")

    def popen_kwargs(self) -> dict:
        if sys.platform == "win32":
            return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        return {"start_new_session": True}

    def adopt(self, process: subprocess.Popen) -> None:
        self._take_in(process)
        self.pacer = pace.current()
        if self.pacer is not None:
            self.held = self.pacer.add(None if self.job is None else int(self.job))

    def _take_in(self, process: subprocess.Popen) -> None:
        if self.job is None:
            return
        kernel32 = _kernel32()
        if not kernel32.AssignProcessToJobObject(self.job, int(process._handle)):
            kernel32.CloseHandle(self.job)
            self.job = None
            self.warning = self.FALLBACK_WARNING.format(stage="job assignment")
            return
        # every process of the tree runs where a foreground process would (docs/TESTKIT.md § Processor use)
        self.sweeper = cores.Sweeper(int(self.job))
        self.sweeper.start()

    def terminate(self, process: subprocess.Popen) -> None:
        if sys.platform == "win32":
            if self.job is not None:
                _kernel32().TerminateJobObject(self.job, 1)
            else:
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False,
                )
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.kill()
        process.wait()

    def close(self) -> None:
        if self.held is not None:
            self.pacer.remove(self.held)
            self.held = None
        if self.sweeper is not None:
            self.sweeper.stop()
            self.sweeper = None
        if self.job is not None:
            _kernel32().CloseHandle(self.job)
            self.job = None


_KERNEL32 = None


def _kernel32():
    """A private kernel32 binding with typed Job Object entry points."""
    global _KERNEL32
    if _KERNEL32 is None:
        import ctypes
        from ctypes import wintypes

        lib = ctypes.WinDLL("kernel32", use_last_error=True)
        lib.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        lib.CreateJobObjectW.restype = wintypes.HANDLE
        lib.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        lib.SetInformationJobObject.restype = wintypes.BOOL
        lib.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        lib.AssignProcessToJobObject.restype = wintypes.BOOL
        lib.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        lib.TerminateJobObject.restype = wintypes.BOOL
        lib.CloseHandle.argtypes = [wintypes.HANDLE]
        lib.CloseHandle.restype = wintypes.BOOL
        _KERNEL32 = lib
    return _KERNEL32


def _create_kill_on_close_job():
    import ctypes
    from ctypes import wintypes

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class BasicLimit(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimit), ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = _kernel32()
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    job_object_extended_limit_information = 9
    if not kernel32.SetInformationJobObject(
        job, job_object_extended_limit_information, ctypes.byref(info), ctypes.sizeof(info)
    ):
        kernel32.CloseHandle(job)
        return None
    return job


class _Follow:
    """The complete lines a running verifier has added to its live log since the last look, each passed to ``echo``."""

    def __init__(self, path: Path, offset: int, echo: Callable[[str], None]) -> None:
        self.path, self.offset, self.echo = path, offset, echo
        self.pending = b""

    def pump(self, final: bool = False) -> None:
        try:
            with self.path.open("rb") as handle:
                handle.seek(self.offset)
                data = handle.read()
        except OSError:
            return
        self.offset += len(data)
        *lines, self.pending = (self.pending + data).split(b"\n")
        if final and self.pending:
            lines, self.pending = [*lines, self.pending], b""
        for raw in lines:
            text = raw.decode("utf-8", errors="replace").rstrip("\r")
            if text.strip():
                self.echo(text)


class RunClock:
    """How long a verifier ran toward its ``timeout``: paced seconds, less the wall seconds it waited for host test
    workers, up to ``timeout`` of those. A second in the queue costs nothing at either pace."""

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self.spent = 0.0
        self._queued = self._pending = 0.0

    def step(self, wall: float, paced: float, queued: float) -> None:
        """``wall`` and ``paced`` seconds passed since the last step; ``queued`` is the total the verifier reports."""
        grown = max(0.0, min(queued, self.timeout) - self._queued)
        self._queued += grown
        self._pending += grown
        waited = min(self._pending, wall)
        self._pending -= waited
        if wall > 0:
            self.spent += paced * (1 - waited / wall)

    @property
    def left(self) -> float:
        """Seconds to the end at full pace."""
        return self.timeout + (WAIT_GRACE if self._queued else 0.0) - self.spent

    @property
    def over(self) -> bool:
        return self.left <= 0


def run_verifier(
    argv: list[str], cwd: Path, env: dict[str, str], timeout: float, captures: Path,
    wait_file: Path | None = None, live: Path | None = None, echo: Callable[[str], None] | None = None,
    program: str = "", claim: host.Claim | None = None,
) -> tuple[int | None, str, str, str | None]:
    """Run the verifier with a bounded clock (``RunClock``) and end its whole process tree. ``program``, when given, is
    the file started for ``argv[0]``. ``claim``, when given, samples the memory of that tree.

    Output goes to files rather than pipes so a descendant that outlives the verifier cannot hold the wait open past the
    timeout: stdout is appended to ``live``, the log `start_verifier_log` began, else to a temporary file in
    ``captures``, and stderr to a temporary file. ``echo`` receives each line the verifier writes to ``live`` as it
    lands. When the verifier returns or times out, every process it started is terminated. The time the verifier reports
    in ``wait_file`` as queued for host test workers does not count, up to ``timeout``, and a second at a low pace of
    the host counts as a quarter (docs/TESTKIT.md § Host worker budget). Returns the exit code (``None`` on timeout),
    both streams, and the weaker isolation the run had to fall back to, if any.
    """
    tree = _ProcessTree()
    with contextlib.ExitStack() as files:
        err = files.enter_context(tempfile.TemporaryFile(dir=captures))
        if live is not None:
            # The child writes through the inherited handle at its file position, so the position starts at the end.
            out = files.enter_context(live.open("r+b"))
            offset = out.seek(0, os.SEEK_END)
        else:
            out, offset = files.enter_context(tempfile.TemporaryFile(dir=captures)), 0
        follow = _Follow(live, offset, echo) if live is not None and echo is not None else None
        try:
            try:
                process = subprocess.Popen(
                    [program or argv[0], *argv[1:]], cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                    **tree.popen_kwargs(),
                )
            except OSError as exc:
                raise Refused("VERIFIER_NOT_STARTED", f"could not start candidate verifier {argv[0]}: {exc}",
                              hint=program_hint(argv[0])) from exc
            tree.adopt(process)
            if claim is not None:
                claim.watch(host.Tree(None if tree.job is None else int(tree.job), process.pid))
            clock, wall, paced = RunClock(timeout), time.monotonic(), pace.clock()
            returncode: int | None = None
            while True:
                now, now_paced = time.monotonic(), pace.clock()
                clock.step(now - wall, now_paced - paced,
                           0.0 if wait_file is None else host_workers.wait_total(wait_file))
                wall, paced = now, now_paced
                if clock.over:
                    break
                try:
                    returncode = process.wait(max(LEAST_WAIT, min(clock.left, ECHO_POLL if follow else WAIT_POLL)))
                    break
                except subprocess.TimeoutExpired:
                    if follow is not None:
                        follow.pump()
            tree.terminate(process)
        finally:
            if claim is not None:
                claim.unwatch()
            tree.close()
        if follow is not None:
            follow.pump(final=True)
        out.seek(offset)
        err.seek(0)
        # Text-mode writes on Windows end lines with CRLF; the log is written in text mode again.
        return (
            returncode,
            out.read().decode("utf-8", errors="replace").replace("\r\n", "\n"),
            err.read().decode("utf-8", errors="replace").replace("\r\n", "\n"),
            tree.warning,
        )


def _tails(stdout: str, stderr: str) -> list[str]:
    """The last lines of both verifier streams, for the lines after a refusal."""
    lines = []
    for name, text in (("stdout", stdout), ("stderr", stderr)):
        tail = text.rstrip().splitlines()[-TAIL_LINES:]
        if tail:
            lines += [f"verifier {name} (last {len(tail)} lines):", *(f"  {line}" for line in tail)]
    return lines


def verifier_log(candidate_dir: Path) -> Path:
    """The verifier's log beside its candidate and report; it outlives the candidate until a later `atc test` prunes it."""
    return candidate_dir.with_name(candidate_dir.name + ".verify.log")


def _log_header(argv: list[str], cwd: Path) -> list[str]:
    """`docs/TESTKIT.md` § Running and logging's header."""
    return [
        f"time: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"platform: {sys.platform} {platform.machine()}",
        f"working directory: {cwd}",
        f"command: {json.dumps(argv, ensure_ascii=False)}",
    ]


def start_verifier_log(path: Path, argv: list[str], cwd: Path) -> Path | None:
    """Begin the log the verifier's stdout goes to while it runs; ``None`` when it cannot be written."""
    try:
        path.write_text("\n".join([*_log_header(argv, cwd), LOG_STDOUT]) + "\n", encoding="utf-8")
    except OSError:
        return None
    return path


def write_verifier_log(
    path: Path, argv: list[str], cwd: Path, returncode: int | None, stdout: str, stderr: str,
) -> Path | None:
    """Write the whole log: the header, both streams and the exit last; ``None`` when it cannot be written."""
    text = "\n".join([*_log_header(argv, cwd), LOG_STDOUT, stdout.rstrip(), LOG_STDERR, stderr.rstrip(),
                      f"exit: {'timeout' if returncode is None else returncode}"]) + "\n"
    try:
        path.write_text(text, encoding="utf-8")
    except OSError:
        return None
    return path


def failure_extra(log: Path | None, stdout: str, stderr: str, slowed: str = "") -> list[str]:
    """The lines after a verifier stop: the log, how long it ran slowed (``pace.slowed_text``), the verifier's first
    stderr line (its refusal token, `docs/TESTKIT.md` § Integration verifier), each of the log's last twenty `FAILED` or
    `ERROR` lines once, and the working directory the verifier kept."""
    slow = [f"{slowed}; {pace.SHORT_LIMIT}"] if slowed else []
    if log is None:
        return [*slow, *_tails(stdout, stderr)]
    said = stderr.strip().splitlines()
    failures = dict.fromkeys(line for line in stages.failure_lines(log) if not line.startswith(KEPT))
    return [f"log {log}", *slow, *(f"verifier: {line}" for line in said[:1]), *(f"  {line}" for line in failures),
            *(f"{line}; a later test run removes it after seven days" for line in said if line.startswith(KEPT))]


def failure_reason(stdout: str, stderr: str) -> str:
    """What a failed verification's detail quotes: a ``STALL`` refusal's first two stderr lines, which name the
    stage and its log (docs/TESTKIT.md § Integration verifier); else the refusal token of stderr's first line and
    stderr's last line; without a token the last line of stderr, else stdout. The kept directory's line is neither."""
    said = [line for line in stderr.strip().splitlines() if not line.startswith(KEPT)]
    lines = said or stdout.strip().splitlines()
    if said and said[0].strip() == stages.STALL:
        return " ".join(line.strip() for line in said[:2])
    if said and TOKEN_LINE.fullmatch(said[0].strip()):
        return ": ".join([said[0].strip(), *said[1:][-1:]])
    return lines[-1] if lines else "no output"
