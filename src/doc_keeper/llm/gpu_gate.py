"""Should GPU work start now? (ADR-013; same idea as Listener's gpu_gate, ADR-015 there.)

The card is shared with gaming and with Listener. Utilization is the real "something is using the
GPU" signal; free VRAM only guards against loading our model next to a game. When our model is
already resident, the VRAM floor is skipped (our own model is what is using it).

Two ways to read the card. Locally, nvidia-smi; if it can't be read the gate opens, because a
broken gate must never stall the archive. In production (lab), the GPU gateway's /gpu on gpu-desktop
(ADR-046); if that can't be read the gate closes, because gpu-desktop is off or unreachable and
the job would fail, so it waits in the queue instead.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable

import httpx

from doc_keeper.jobs.runner import GateStatus

_SMI = ("/usr/lib/wsl/lib/nvidia-smi", "nvidia-smi")  # WSL-native first (no Windows interop)
Sampler = Callable[[], tuple[int, int]]


def nvidia_sample() -> tuple[int, int]:
    """(free MiB, utilization %) from nvidia-smi. Raises RuntimeError if unavailable."""
    for exe in _SMI:
        try:
            out = subprocess.run(
                [exe, "--query-gpu=memory.free,utilization.gpu", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except OSError:
            continue
        if out.returncode == 0 and out.stdout.strip():
            free, util = out.stdout.strip().splitlines()[0].split(",")
            return int(free), int(util)
    raise RuntimeError("nvidia-smi not available")


def gateway_sampler(url: str, timeout_s: float = 5.0) -> Sampler:
    """Sampler that reads (free MiB, utilization %) from the GPU gateway's /gpu JSON."""

    def sample() -> tuple[int, int]:
        try:
            body = httpx.get(url, timeout=timeout_s).raise_for_status().json()
            return int(body["memory_free_mib"]), int(body["utilization_pct"])
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(f"GPU gateway unreachable: {exc}") from exc

    return sample


def check(
    *,
    util_max: int,
    free_min_mib: int,
    model_loaded: bool,
    sampler: Sampler = nvidia_sample,
    samples: int = 2,
    gap_s: float = 1.0,
    unreadable_opens: bool = True,
) -> GateStatus:
    try:
        readings = []
        for i in range(samples):
            readings.append(sampler())
            if i < samples - 1:
                time.sleep(gap_s)
    except (RuntimeError, ValueError) as exc:
        if unreadable_opens:
            return GateStatus(True, f"GPU unreadable ({exc}); proceeding")
        return GateStatus(False, f"GPU unreadable ({exc}); waiting")
    free = min(r[0] for r in readings)
    util = max(r[1] for r in readings)
    if util > util_max:
        return GateStatus(False, f"GPU busy ({util}% > {util_max}%)")
    if not model_loaded and free < free_min_mib:
        return GateStatus(False, f"only {free} MiB free (< {free_min_mib})")
    return GateStatus(True, f"util {util}%, {free} MiB free")
