from __future__ import annotations

import sys
import time
from pathlib import Path

from doc_keeper.supervisor import Child, Supervisor


def _wait(predicate, timeout: float = 10) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_restarts_a_crashed_child_and_stops_cleanly(tmp_path: Path) -> None:
    crasher = Child(
        "crasher", [sys.executable, "-c", "import sys; sys.exit(3)"], tmp_path / "c.log"
    )
    sleeper = Child(
        "sleeper", [sys.executable, "-c", "import time; time.sleep(60)"], tmp_path / "s.log"
    )
    sup = Supervisor([crasher, sleeper], poll_s=0.05)
    sup.start()
    try:
        assert _wait(lambda: crasher.restarts >= 2)
        assert sleeper.running() and sleeper.restarts == 0
        status = {s["name"]: s for s in sup.status()}
        assert status["sleeper"]["running"] is True
    finally:
        sup.stop()
    assert not sleeper.running() and not crasher.running()


def test_manual_restart_replaces_the_process(tmp_path: Path) -> None:
    child = Child("w", [sys.executable, "-c", "import time; time.sleep(60)"], tmp_path / "w.log")
    sup = Supervisor([child], poll_s=0.05)
    sup.start()
    try:
        first = child.proc.pid
        sup.restart("w")
        assert child.running() and child.proc.pid != first and child.restarts == 1
    finally:
        sup.stop()
