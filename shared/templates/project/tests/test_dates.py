from datetime import date

import pytest

from my_project.dates import parse_date


@pytest.mark.unit
def test_parses_an_iso_date():
    assert parse_date("2026-01-31") == date(2026, 1, 31)
