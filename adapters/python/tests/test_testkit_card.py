"""The graphics card as other programs use it (docs/WORKFLOW.md § Sharing the host)."""
from __future__ import annotations

from collections.abc import Iterable
import subprocess
from types import SimpleNamespace

import pytest

from atc_testkit import card
from atc_testkit.card import BUSY, FALL, FREE, READ, REST, RISE, TAKEN, UNREAD

pytestmark = pytest.mark.unit
GIB = 1024 ** 3


def seen(monkeypatch: pytest.MonkeyPatch, answers: Iterable[float | None], present: bool = True) -> card.Card:
    """A card whose readings are ``answers`` in turn, the last one repeated; ``None`` is a failed call."""
    left = list(answers)
    monkeypatch.setattr(card, "present", lambda: present)

    def read() -> tuple[float, int] | None:
        answer = left.pop(0) if len(left) > 1 else left[0]
        return None if answer is None else (answer, 6 * GIB)
    monkeypatch.setattr(card, "read", read)
    return card.Card()


def states(one: card.Card, passes: int, step: float = READ, start: float = 0.0) -> list[str | None]:
    found = []
    for index in range(passes):
        one.look(start + index * step)
        found.append(one.judge(False, False))
    return found


def test_the_card_is_taken_at_50_and_free_below_30_per_cent(monkeypatch: pytest.MonkeyPatch) -> None:
    assert card.state([BUSY] * (RISE - 1), False) == UNREAD
    assert card.state([BUSY] * RISE, False) == TAKEN
    assert card.state([BUSY - 0.1] * RISE, False) == FREE
    assert card.state([0.0] * RISE + [BUSY] * RISE, False) == TAKEN  # the last four decide
    assert card.state([REST - 0.1] * (FALL - 1), True) == TAKEN
    assert card.state([REST - 0.1] * FALL, True) == FREE
    assert card.state([REST] * FALL, True) == TAKEN
    # through a loop that passes every 1.1 s, so two readings are 5.5 s apart
    found = states(seen(monkeypatch, [10.0]), 20, 1.1)
    assert found == [UNREAD] * 15 + [FREE] * 5


def test_a_taken_card_is_free_only_after_the_long_mean_falls(monkeypatch: pytest.MonkeyPatch) -> None:
    found = states(seen(monkeypatch, [100.0] * RISE + [0.0]), 20)
    # the mean of twelve readings, four of them at 100, is 33.3; with three it is 25
    assert found.index(TAKEN) == RISE - 1 and found.index(FREE) == FALL


def test_a_taken_card_in_use_again_is_not_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """At the last 10 the mean of twelve is 29.2 and that of four 62.5; one reading later 20.8 and 42.5."""
    found = states(seen(monkeypatch, [100.0] * 4 + [0.0] * 7 + [80.0] * 3 + [10.0, 0.0]), 16)
    assert found == [UNREAD] * 3 + [TAKEN] * 12 + [FREE]


def test_readings_are_five_seconds_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    one = seen(monkeypatch, [10.0])
    for now, count in ((0.0, 1), (READ - 0.1, 1), (READ, 2), (READ * 2 - 0.1, 2)):
        one.look(now)
        assert len(one.readings) == count


def test_card_readings_beside_our_own_drawing_are_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    one = seen(monkeypatch, [90.0])
    assert states(one, 4)[-1] == TAKEN and one.free == 6 * GIB
    assert one.judge(True, False) is None and (one.readings, one.free) == ([], None)
    one.look(100.0)
    assert one.readings == []  # none is taken meanwhile
    assert one.judge(False, False) == UNREAD
    one.look(105.0)
    assert one.readings == []  # it can still show the end of our own
    one.look(110.0)
    assert one.readings == [90.0]


def test_by_hand_the_card_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    one = seen(monkeypatch, [90.0])
    states(one, 4)
    assert one.judge(False, True) is None and one.readings == []
    one.look(100.0)
    assert one.readings == []
    assert one.judge(False, False) == UNREAD
    one.look(105.0)
    assert one.readings == [90.0]


def test_the_claims_alone_decide_without_the_tool_and_after_the_third_failed_call(monkeypatch: pytest.MonkeyPatch) -> None:
    absent = seen(monkeypatch, [90.0], present=False)
    assert states(absent, 5) == [None] * 5 and absent.unreadable and absent.readings == []
    one = seen(monkeypatch, [90.0] * 4 + [None, None, 90.0, None, None, None, 90.0])
    assert states(one, 11) == [UNREAD] * 3 + [TAKEN] * 6 + [None] + [UNREAD]


@pytest.mark.parametrize(("answer", "expected"), [
    (SimpleNamespace(returncode=0, stdout="37, 6144\n"), (37.0, 6 * GIB)),
    (SimpleNamespace(returncode=0, stdout="5, 6144\n80, 1024\n"), (80.0, GIB)),
    (SimpleNamespace(returncode=9, stdout="37, 6144\n"), None),
    (SimpleNamespace(returncode=0, stdout=""), None),
    (SimpleNamespace(returncode=0, stdout="[N/A], 6144\n"), None),
    (subprocess.TimeoutExpired("nvidia-smi", 5), None),
    (OSError("gone"), None),
])
def test_what_the_tool_says(monkeypatch: pytest.MonkeyPatch, answer, expected: tuple[float, int] | None) -> None:
    def run(argv: list[str], **options) -> SimpleNamespace:
        assert options["timeout"] == card.CALL
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(card.subprocess, "run", run)
    assert card.read() == expected
