"""Job runner: claims jobs, dispatches to registered handlers, applies retry rules.

Handlers are plain functions ``fn(ctx, job)``. They signal outcomes with exceptions:
- return normally: done
- ``RetryLater(seconds)``: postpone without spending an attempt (dependency not ready yet)
- ``PermanentError``: fail now, no retry (bad input that will never succeed)
- any other exception: retry with backoff until ``max_attempts``

GPU handlers are only started when the gate says the GPU is free (ADR-013); otherwise the job is
deferred and non-GPU work keeps flowing.
"""

from __future__ import annotations

import logging
import os
import socket
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from doc_keeper.jobs import queue
from doc_keeper.jobs.queue import Job

log = logging.getLogger(__name__)


class RetryLater(Exception):
    def __init__(self, seconds: float, reason: str = "") -> None:
        super().__init__(reason or f"retry in {seconds}s")
        self.seconds = seconds
        self.reason = reason


class PermanentError(Exception):
    """The job can never succeed as queued; fail without retrying."""


@dataclass(frozen=True)
class GateStatus:
    clear: bool
    reason: str = ""


@dataclass(frozen=True)
class HandlerSpec[C]:
    kind: str
    fn: Callable[[C, Job], None]
    needs_gpu: bool = False


class Registry[C]:
    def __init__(self) -> None:
        self._specs: dict[str, HandlerSpec[C]] = {}

    def register(
        self, kind: str, *, needs_gpu: bool = False
    ) -> Callable[[Callable[[C, Job], None]], Callable[[C, Job], None]]:
        def deco(fn: Callable[[C, Job], None]) -> Callable[[C, Job], None]:
            if kind in self._specs:
                raise ValueError(f"handler for {kind!r} already registered")
            self._specs[kind] = HandlerSpec(kind, fn, needs_gpu)
            return fn

        return deco

    def get(self, kind: str) -> HandlerSpec[C] | None:
        return self._specs.get(kind)

    def kinds(self) -> list[str]:
        return sorted(self._specs)


class Runner[C]:
    def __init__(
        self,
        registry: Registry[C],
        conn: sqlite3.Connection,
        context: C,
        *,
        gpu_gate: Callable[[], GateStatus] | None = None,
        gpu_retry_s: float = 60,
        stale_after_s: float = 1800,
        idle_sleep_s: float = 1.0,
    ) -> None:
        self.registry = registry
        self.conn = conn
        self.context = context
        self.gpu_gate = gpu_gate
        self.gpu_retry_s = gpu_retry_s
        self.stale_after_s = stale_after_s
        self.idle_sleep_s = idle_sleep_s
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self.current: Job | None = None

    def run_once(self) -> bool:
        """Process at most one job. Returns True if a job was handled (done, retried or failed)."""
        job = queue.claim(self.conn, self.worker_id, self.registry.kinds())
        if job is None:
            return False
        spec = self.registry.get(job.kind)
        if spec is None:  # claim() only asks for registered kinds; guard anyway
            queue.fail(self.conn, job, f"no handler for {job.kind}", permanent=True)
            return True
        if spec.needs_gpu and self.gpu_gate is not None:
            gate = self.gpu_gate()
            if not gate.clear:
                queue.defer(self.conn, job, self.gpu_retry_s, f"waiting for GPU: {gate.reason}")
                return False
        self.current = job
        started = time.monotonic()
        try:
            spec.fn(self.context, job)
        except RetryLater as exc:
            queue.defer(self.conn, job, exc.seconds, exc.reason)
            log.info("job %s %s deferred %.0fs: %s", job.id, job.kind, exc.seconds, exc.reason)
        except PermanentError as exc:
            queue.fail(self.conn, job, str(exc), permanent=True)
            log.warning("job %s %s failed permanently: %s", job.id, job.kind, exc)
        except Exception as exc:
            status = queue.fail(self.conn, job, f"{type(exc).__name__}: {exc}")
            log.exception("job %s %s error (now %s)", job.id, job.kind, status)
        else:
            queue.complete(self.conn, job.id)
            log.info("job %s %s done in %.1fs", job.id, job.kind, time.monotonic() - started)
        finally:
            self.current = None
        return True

    def run_forever(self, stop: threading.Event) -> None:
        last_recovery = 0.0
        while not stop.is_set():
            if time.monotonic() - last_recovery > 60:
                recovered = queue.recover_stale(self.conn, self.stale_after_s)
                if recovered:
                    log.warning("returned %d stale running jobs to the queue", recovered)
                last_recovery = time.monotonic()
            try:
                busy = self.run_once()
            except sqlite3.OperationalError:
                log.exception("database busy; backing off")
                busy = False
            if not busy:
                stop.wait(self.idle_sleep_s)

    def status(self) -> dict[str, Any]:
        job = self.current
        return {"worker_id": self.worker_id, "current": job.kind if job else None}
