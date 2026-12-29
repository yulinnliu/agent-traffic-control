"""Whether another program uses the graphics card (docs/WORKFLOW.md § Sharing the host).

``nvidia-smi`` gives the card's use as a whole. Every user of it that is not registered work counts, so only readings
made while no registered graphics work runs say anything.
"""
from __future__ import annotations

from collections.abc import Sequence
import shutil
import subprocess

from .workers import MIB

TAKEN, FREE, UNREAD = "taken", "free", "unread"
BUSY, REST = 50.0, 30.0  # per cent of the whole card
RISE, FALL = 4, 12  # readings in the two means
READ, CALL = 5.0, 5.0  # seconds: the least between two readings; the longest a call may take
FAILURES = 3  # calls in a row that fail before the claims alone decide
TOOL = "nvidia-smi"
QUERY = ("--query-gpu=utilization.gpu,memory.free", "--format=csv,noheader,nounits")


def state(readings: Sequence[float], taken: bool) -> str:
    """The card by its last readings, in per cent, oldest first: ``TAKEN`` from a mean of ``BUSY`` over the last
    ``RISE``, and while it was ``taken`` until that mean is lower and the mean of the last ``FALL`` is below ``REST``;
    ``UNREAD`` with fewer than ``RISE``."""
    if taken and (len(readings) < FALL or _mean(readings[-FALL:]) >= REST):
        return TAKEN
    if len(readings) < RISE:
        return UNREAD
    return TAKEN if _mean(readings[-RISE:]) >= BUSY else FREE


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def present() -> bool:
    return shutil.which(TOOL) is not None


def read() -> tuple[float, int] | None:
    """The use of the card in per cent and its free bytes, of several cards the busiest use and the least free;
    ``None`` when the call fails or takes over ``CALL`` seconds."""
    try:
        done = subprocess.run([shutil.which(TOOL) or TOOL, *QUERY], capture_output=True, text=True, timeout=CALL,
                              stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        cards = [tuple(map(float, line.split(","))) for line in done.stdout.splitlines() if line.strip()]
        return (max(use for use, _ in cards), int(min(free for _, free in cards)) * MIB) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


class Card:
    """One waiting drawing's view of the card."""

    def __init__(self) -> None:
        self.present = present()
        self.readings: list[float] = []
        self.free: int | None = None  # bytes, by the last reading that counts
        self.taken = False
        self.idle = False  # no reading is due: registered graphics work runs, or the pace is full by hand
        self._skip = False  # the next reading can still show registered work that has just ended
        self._failed = 0
        self._last: float | None = None

    @property
    def unreadable(self) -> bool:
        return not self.present or self._failed >= FAILURES

    def look(self, now: float) -> None:
        """Take a reading when one is due."""
        if not self.present or self.idle or self._last is not None and now - self._last < READ:
            return
        self._last = now
        found = read()
        if found is None:
            self._failed += 1
            if self.unreadable:
                self._drop()
            return
        self._failed = 0
        if self._skip:
            self._skip = False
            return
        self.readings = [*self.readings, found[0]][-FALL:]
        self.free = found[1]

    def judge(self, ours: bool, by_hand: bool) -> str | None:
        """The card's state for the start rules; ``None``, the claims alone decide, while registered graphics work
        runs (``ours``), with the pace ``full`` by hand, and when the card cannot be read."""
        self.idle = ours or by_hand
        if self.idle:
            self._drop()
            self._skip = self._skip or ours
        if self.idle or self.unreadable:
            return None
        found = state(self.readings, self.taken)
        self.taken = found == TAKEN
        return found

    def _drop(self) -> None:
        self.readings, self.free, self.taken = [], None, False
