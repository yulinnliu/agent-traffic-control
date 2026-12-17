"""docs/TESTKIT.md § Processor use."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from atc_testkit import cores

windows = pytest.mark.skipif(os.name != "nt", reason="only Windows holds a process to the efficiency cores")
BELOW_NORMAL, IDLE, ABOVE_NORMAL = 0x4000, 0x40, 0x8000
OPTED_OUT = [1, 0]
"""``ControlMask`` and ``StateMask`` of a process that opted out; both are 0 in one that made no call."""
STATE = """
import ctypes
from ctypes import wintypes
kernel = ctypes.WinDLL("kernel32")
kernel.GetCurrentProcess.restype = wintypes.HANDLE
kernel.GetPriorityClass.argtypes = [wintypes.HANDLE]
kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel.GetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]

def state():
    process = kernel.GetCurrentProcess()
    throttling = (wintypes.ULONG * 3)(1, 0, 0)
    assert kernel.GetProcessInformation(process, 4, throttling, ctypes.sizeof(throttling))
    return [kernel.GetPriorityClass(process), [throttling[1], throttling[2]]]
"""
PROJECT_CONFTEST = STATE + """
import json, os, pathlib
pytest_plugins = ("atc_testkit.plugin",)

def pytest_sessionfinish(session):
    name = os.environ.get("PYTEST_XDIST_WORKER", "controller")
    (pathlib.Path(__file__).parent / f"{name}.json").write_text(json.dumps(state()), encoding="utf-8")
"""
CLAIM_AT = STATE + """
import json, sys
from atc_testkit import cores
kernel.SetPriorityClass(kernel.GetCurrentProcess(), int(sys.argv[1]))
before = state()
print(json.dumps([before, cores.claim(), state()]))
"""


@windows
@pytest.mark.integration
def test_a_pytest_process_and_its_workers_opt_out(tmp_path: Path, atc_tmp: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "fixture-project"\nversion = "1"\n', encoding="utf-8")
    (tmp_path / "conftest.py").write_text(PROJECT_CONFTEST, encoding="utf-8")
    (tmp_path / "test_a.py").write_text("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    pass\n", encoding="utf-8")
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    run = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-n", "2"], cwd=tmp_path,
                         env=environment, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                         creationflags=subprocess.NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW)
    assert run.returncode == 0, run.stdout + run.stderr
    states = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.glob("*.json")}
    assert states == dict.fromkeys(("controller", "gw0", "gw1"), [BELOW_NORMAL, OPTED_OUT])


@windows
@pytest.mark.integration
@pytest.mark.parametrize("priority", [IDLE, ABOVE_NORMAL])
def test_a_priority_other_than_normal_stays(priority: int) -> None:
    """The child raises or lowers itself: a class above ``Normal`` does not pass a virtual environment's launcher."""
    run = subprocess.run([sys.executable, "-c", CLAIM_AT, str(priority)], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == [[priority, [0, 0]], True, [priority, OPTED_OUT]]


@windows
@pytest.mark.unit
def test_a_missing_call_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    lowered = []
    kernel = SimpleNamespace(GetCurrentProcess=lambda: -1, GetPriorityClass=lambda _process: cores.NORMAL,
                             SetPriorityClass=lambda *call: lowered.append(call))
    monkeypatch.setattr(cores.ctypes, "WinDLL", lambda _name: kernel)
    assert cores.claim() is False
    assert lowered == []


@pytest.mark.unit
def test_other_systems_make_no_call(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = []
    with monkeypatch.context() as patch:
        patch.setattr(cores.os, "name", "posix")
        patch.setattr(cores.ctypes, "WinDLL", loaded.append, raising=False)
        claimed = cores.claim()
    assert claimed is False
    assert loaded == []
