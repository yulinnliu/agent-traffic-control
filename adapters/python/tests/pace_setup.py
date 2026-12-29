"""A pacer at a chosen pace for the tests of docs/WORKFLOW.md § Sharing the host; it moves no real Job."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from atc_testkit import cores, host, pace

MASKS = cores.Masks(full=0b1111_1111, low=0b1110_0000)  # three processors at ``low``


def following(monkeypatch: pytest.MonkeyPatch, directory: Path, chosen: str = pace.LOW,
              say: Callable[[str], None] = lambda line: None) -> pace.Pacer:
    """This process's pacer for the rest of the test, at ``chosen`` and with no look of its own; every tree it is
    given counts as moved."""
    monkeypatch.setattr(cores, "masks", lambda: MASKS)
    monkeypatch.setattr(cores, "own_mask", lambda: MASKS.full)
    monkeypatch.setattr(cores, "confine", lambda job, mask: True)
    pacer = pace.Pacer(directory, host.settings({"CI": "1"}), say)
    pacer.pace = pace.Pace(chosen)
    monkeypatch.setattr(pace, "_CURRENT", pacer)
    return pacer
