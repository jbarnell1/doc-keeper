"""Keeper worker process: runs queued jobs and the periodic schedule. Started and supervised by
the web process (ADR-010).

    python -m doc_keeper.worker

Threads: the job runner (main), a heartbeat for the status page, and the scheduler. Each thread
has its own SQLite connection.
"""

from __future__ import annotations

import json
import logging
import signal
import threading

from doc_keeper import log
from doc_keeper.ask import service as ask_service
from doc_keeper.clock import iso_now
from doc_keeper.db import settings as tunables
from doc_keeper.db import state
from doc_keeper.db.connection import connect
from doc_keeper.db.migrate import migrate
from doc_keeper.jobs.handlers import build_registry, build_scheduler
from doc_keeper.jobs.runner import GateStatus, Runner
from doc_keeper.llm import gpu_gate
from doc_keeper.services import Services

HEARTBEAT_S = 5
SCHEDULER_TICK_S = 10

logger = logging.getLogger("doc_keeper.worker")


def gpu_ready(svc: Services) -> GateStatus:
    """GPU gate for GPU jobs. Also applies the owner's keep-alive setting to the model client.
    Closed while an Ask answer is being written, so a reading never slips in between two of its
    steps (ADR-048)."""
    conn = svc.conn
    if ask_service.answering(conn):
        return GateStatus(False, "an Ask answer is being written")
    svc.ollama.keep_alive = f"{int(tunables.get(conn, 'model_keep_alive_min'))}m"
    model = str(tunables.get(conn, "vision_model"))
    loaded = any(
        name.split(":")[0] == model.split(":")[0] and name.endswith(model.split(":")[-1])
        for name in svc.ollama.loaded_models()
    )
    remote = svc.settings.gpu_status_url
    return gpu_gate.check(
        util_max=int(tunables.get(conn, "gpu_util_max")),
        free_min_mib=int(tunables.get(conn, "gpu_free_min_mib")),
        model_loaded=loaded,
        sampler=gpu_gate.gateway_sampler(remote) if remote else gpu_gate.nvidia_sample,
        unreadable_opens=not remote,
    )


def _heartbeat(runner: Runner[Services], stop: threading.Event) -> None:
    conn = connect()
    try:
        while not stop.is_set():
            state.put(
                conn, state.WORKER_HEARTBEAT, json.dumps({"at": iso_now(), **runner.status()})
            )
            stop.wait(HEARTBEAT_S)
    finally:
        conn.close()


def _schedule(stop: threading.Event) -> None:
    conn = connect()
    scheduler = build_scheduler()
    try:
        while not stop.is_set():
            try:
                scheduler.tick(conn)
            except Exception:
                logger.exception("scheduler tick failed")
            stop.wait(SCHEDULER_TICK_S)
    finally:
        conn.close()


def main() -> None:
    log.setup("worker")
    svc = Services.build()
    migrate(svc.conn)
    runner = Runner(build_registry(), svc.conn, svc, gpu_gate=lambda: gpu_ready(svc))
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    for target, args in ((_heartbeat, (runner, stop)), (_schedule, (stop,))):
        threading.Thread(target=target, args=args, daemon=True).start()
    logger.info("worker started (%s)", ", ".join(runner.registry.kinds()))
    try:
        runner.run_forever(stop)
    finally:
        svc.close()
        logger.info("worker stopped")


if __name__ == "__main__":
    main()
