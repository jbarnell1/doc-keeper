"""Keep Keeper's child processes (worker, MCP server) running (ADR-010).

The web process owns a ``Supervisor``. It starts each child, restarts one that exits with a
backoff that resets after a minute of healthy running, and stops them all on shutdown. One launch
path (keeper.sh -> web -> children) means nothing else ever starts these processes.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

log = logging.getLogger(__name__)

HEALTHY_AFTER_S = 60
MAX_BACKOFF_S = 60


@dataclass
class Child:
    name: str
    argv: list[str]
    log_path: Path
    proc: subprocess.Popen[bytes] | None = None
    started_at: float = 0.0
    restarts: int = 0
    backoff_s: float = 1.0
    _log: IO[bytes] | None = field(default=None, repr=False)

    @classmethod
    def python_module(cls, name: str, module: str, log_dir: Path) -> Child:
        return cls(name, [sys.executable, "-m", module], log_dir / f"{name}.log")

    def start(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = self.log_path.open("ab")
        self.proc = subprocess.Popen(self.argv, stdout=self._log, stderr=subprocess.STDOUT)
        self.started_at = time.monotonic()
        log.info("started %s (pid %s)", self.name, self.proc.pid)

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self, timeout: float = 15) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        if self._log:
            self._log.close()
            self._log = None

    def status(self) -> dict[str, object]:
        return {
            "name": self.name,
            "running": self.running(),
            "pid": self.proc.pid if self.proc else None,
            "restarts": self.restarts,
            "uptime_s": int(time.monotonic() - self.started_at) if self.running() else 0,
        }


class Supervisor:
    def __init__(self, children: list[Child], poll_s: float = 1.0) -> None:
        self.children = {c.name: c for c in children}
        self.poll_s = poll_s
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        for child in self.children.values():
            child.start()
        self._thread = threading.Thread(target=self._watch, name="supervisor", daemon=True)
        self._thread.start()

    def _watch(self) -> None:
        while not self._stop.wait(self.poll_s):
            with self._lock:
                for child in self.children.values():
                    if child.running():
                        if time.monotonic() - child.started_at > HEALTHY_AFTER_S:
                            child.backoff_s = 1.0
                        continue
                    if time.monotonic() - child.started_at < child.backoff_s:
                        continue
                    code = child.proc.returncode if child.proc else None
                    log.warning("%s exited (code %s); restarting", child.name, code)
                    child.stop()
                    child.restarts += 1
                    child.backoff_s = min(child.backoff_s * 2, MAX_BACKOFF_S)
                    child.start()

    def restart(self, name: str) -> None:
        with self._lock:
            child = self.children[name]
            child.stop()
            child.restarts += 1
            child.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(5)
        with self._lock:
            for child in self.children.values():
                child.stop()

    def status(self) -> list[dict[str, object]]:
        with self._lock:
            return [c.status() for c in self.children.values()]
