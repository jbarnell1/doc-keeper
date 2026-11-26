"""Logging setup shared by the web, worker and MCP processes."""

from __future__ import annotations

import logging
import os


def setup(process: str) -> None:
    level = os.environ.get("DK_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=level,
        format=f"%(asctime)s {process} %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # httpx logs every request at INFO, which drowns the job log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
