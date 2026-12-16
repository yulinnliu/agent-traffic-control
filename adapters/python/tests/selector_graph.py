"""A selector graph of a small workspace, for the tests of what reads `select_tests.Graph`."""
from __future__ import annotations

import select_tests
from select_tests import ADAPTER


def small_graph(tmp_path, monkeypatch, files: dict[str, str]) -> select_tests.Graph:
    """A graph of a workspace holding only ``files``, given relative to the adapter."""
    monkeypatch.setattr(select_tests, "directory_readers", lambda workspace: {})
    for rel, text in {"atc-testkit/src/atc_testkit/plugin.py": "", **files}.items():
        (tmp_path / ADAPTER / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / ADAPTER / rel).write_text(text, encoding="utf-8")
    return select_tests.Graph(tmp_path)
