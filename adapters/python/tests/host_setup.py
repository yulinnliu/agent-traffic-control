"""Host settings and registered work for the tests of docs/WORKFLOW.md § Sharing the host."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

from atc_testkit import children, host, stages, workers as host_workers

GIB = 1024 ** 3
# Host settings under which work that never starts fails its test within a minute.
WAITS = "host_run_max_wait_minutes = 1\nhost_verification_max_wait_minutes = 1\n"


def stopped_clock() -> float:
    """The ``clock`` of a claim that asserts the time it waited or ran: a slow host then adds none."""
    return 0.0


def clock_the_waits_move() -> dict:
    """``clock`` and ``sleep`` of a claim that asserts how long it waited for its limit: only its sleeps pass time,
    0.3 s each."""
    seconds = [0.0]

    def sleep(_seconds: float) -> None:
        seconds[0] += 0.3
    return {"clock": lambda: seconds[0], "sleep": sleep}


def window_now() -> str:
    """A quiet window as the settings file writes it, from ten minutes ago to an hour from now."""
    return f"{host.clock_time(time.time() - 600)}-{host.clock_time(time.time() + 3600)}"


def quiet_host(tmp_path: Path, monkeypatch, *, workers: int = 1, pool: int = 4, cpus: int = 8) -> Path:
    """A host file with ``pool`` tokens whose quiet window is open now, as the host file of this process; a run that
    would wait for more than the window leaves it fails soon."""
    config = tmp_path / "quiet.toml"
    config.write_text(f'test_worker_pool = {pool}\nhost_quiet = ["{window_now()}"]\nhost_quiet_workers = {workers}\n',
                      encoding="utf-8")
    monkeypatch.setattr(stages, "host_config", lambda: config)
    monkeypatch.setattr(stages, "most_host_workers", lambda: cpus)
    monkeypatch.setenv(host_workers.MAX_WAIT, "20")
    return config


def need(kind: str = host.RUN, **values) -> host.Need:
    given = {"project": "alpha", "task": "ALPHA-0012", "memory": GIB, "processors": 1, "pooled": False,
             "gpu_memory": 0, "minutes": 10, **values}
    return host.Need(kind, **given)


def pooled(**values) -> host.Need:
    """A verification whose own test runner takes the tokens."""
    return need(host.VERIFICATION, **{"project": "beta", "task": "BETA-0040", "processors": 0, "pooled": True,
                                      **values})


REGISTERED = """
import json, subprocess, sys, time
from pathlib import Path
from atc_testkit import host, workers
directory, values, command = Path(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3:]
pool = workers.Pool(directory, 18)
claimed = host.Need(**values.pop("need"))
row = workers._OwnRow(directory / workers.ROWS, f"{claimed.name()} {claimed.kind}")
row.update(**{**host.entry(claimed), "granted_at": time.time(), **values})
print("REGISTERED", row.id, flush=True)
if command:
    done = subprocess.run(command, capture_output=True, text=True, timeout=120)
    print(json.dumps([done.returncode, done.stdout, done.stderr]), flush=True)
time.sleep(120)
"""


def end_registered(process: subprocess.Popen) -> None:
    """End a process of ``registered`` and wait until the registry no longer counts its row. The row's lock can outlast
    ``wait``: a virtual environment's interpreter is a launcher whose child holds it, and Windows frees the locks of
    an ended process with a delay."""
    process.kill()
    process.wait()
    deadline = time.monotonic() + 30
    while host_workers._row_alive(process.row, prune=False):
        assert time.monotonic() < deadline, "the row of an ended process stays locked"
        time.sleep(0.02)


@contextmanager
def registered(directory: Path, claimed: host.Need, *command: str, **values) -> Iterator[subprocess.Popen]:
    """A live process whose row in ``directory`` registers ``claimed``, running unless ``values`` say otherwise; it
    runs ``command`` and prints its code and output. The test's teardown ends what is left of its tree."""
    text = json.dumps({"need": {name: getattr(claimed, name) for name in claimed.__dataclass_fields__}, **values})
    process = children.start([sys.executable, "-c", REGISTERED, str(directory), text, *command],
                             stdout=subprocess.PIPE, text=True)
    try:
        word, row = process.stdout.readline().split()
        assert word == "REGISTERED"
        process.row = directory / host_workers.ROWS / f"{row}.json"
        yield process
        end_registered(process)
    finally:
        process.kill()
        process.wait()
        process.stdout.close()


def inside(directory: Path, claimed: host.Need, *command: str, **values) -> tuple[int, str, str]:
    """The exit code and the output of ``command``, run by a process that registered ``claimed``."""
    with registered(directory, claimed, *command, **values) as process:
        code, out, err = json.loads(process.stdout.readline())
        return code, out, err


CLAIM = """
import json, os, sys, time
from pathlib import Path
from atc_testkit import card, host, locations, workers
directory, config, go, claimed = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), json.loads(sys.argv[4])
said = lambda line: print(line, flush=True)
workers.POLL_SECONDS = 0.05
workers.available_memory = lambda: None  # as conftest.py sets it and the next line in the test's own process
card.present = lambda: False
try:
    with host.claim(host.Need(**claimed), {workers.POOL_DIRECTORY: directory}, say=said, config=config) as held:
        print("HELD", time.time(), os.getpid(), flush=True)
        while not go.exists():
            time.sleep(0.02)
        print("ENDED", time.time(), flush=True)
        held.finish(0)
except locations.Refusal as refusal:
    print("REFUSED", refusal.token, refusal.code, refusal.detail, flush=True)
"""


class Claimant:
    """A live process that claims ``claimed`` in ``directory`` and holds it until ``end``."""

    def __init__(self, directory: Path, config: Path, claimed: host.Need) -> None:
        self.go = directory.parent / f"go-{uuid.uuid4().hex}"
        text = json.dumps({name: getattr(claimed, name) for name in claimed.__dataclass_fields__})
        self.process = children.start([sys.executable, "-c", CLAIM, str(directory), str(config), str(self.go), text],
                                      stdout=subprocess.PIPE, text=True)

    def until(self, word: str) -> str:
        """The next line that starts with ``word``."""
        for line in self.process.stdout:
            if line.startswith(word):
                return line.strip()
        raise AssertionError(f"the claimant ended without a line {word}")

    def end(self) -> float:
        """End the claim; the time it says it ended."""
        self.go.write_text("x", encoding="utf-8")
        return float(self.until("ENDED").split()[1])


SERVER = """
import socket, sys
address = sys.argv[1]
listening = socket.create_server((address, 0), family=socket.AF_INET6 if ":" in address else socket.AF_INET)
print(listening.getsockname()[1], flush=True)
held = None
for line in sys.stdin:
    word, *size = line.split()
    held = b"x" * (int(size[0]) << 20) if word == "take" else None
    print("done", flush=True)
"""


@contextmanager
def serving(address: str = "127.0.0.1") -> Iterator[tuple[int, Callable[[str], None]]]:
    """A live server outside any command: its port, and what makes it hold ``take N`` MiB or ``free`` them."""
    process = children.start([sys.executable, "-c", SERVER, address], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             text=True)

    def ask(words: str) -> None:
        process.stdin.write(words + "\n")
        process.stdin.flush()
        assert process.stdout.readline() == "done\n"
    try:
        yield int(process.stdout.readline()), ask
    finally:
        process.kill()
        process.wait()
        process.stdin.close()
        process.stdout.close()
