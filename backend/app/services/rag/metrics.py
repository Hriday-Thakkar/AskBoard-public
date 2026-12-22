"""
Timing and CPU measurement for the pipeline (docs/design-rag.md section 7.6).

`cpu_percent` is host-wide utilisation averaged over the request. The real work
happens in the Ollama and Infinity containers, so the backend process's own
CPU would be nearly flat; inside a container `psutil` reads the host's
`/proc/stat`, which covers them. It also includes unrelated load, so measure on
an otherwise idle stack.
"""

from __future__ import annotations

import asyncio
import time
from types import TracebackType

import psutil

SAMPLE_INTERVAL_SECONDS = 0.2


def elapsed_ms(start: float) -> int:
    return int(round((time.perf_counter() - start) * 1000))


class CpuSampler:
    """
    `async with CpuSampler() as cpu: ...` then `cpu.average`. Samples
    `psutil.cpu_percent` every ~200 ms in a background task, plus once at the
    end, so even a short request reports the utilisation over its duration.
    """

    def __init__(self) -> None:
        self._samples: list[float] = []
        self._task: asyncio.Task | None = None

    async def __aenter__(self) -> CpuSampler:
        psutil.cpu_percent(interval=None)  # prime: the next call measures from now
        self._task = asyncio.create_task(self._sample())
        return self

    async def _sample(self) -> None:
        while True:
            await asyncio.sleep(SAMPLE_INTERVAL_SECONDS)
            self._samples.append(psutil.cpu_percent(interval=None))

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._samples.append(psutil.cpu_percent(interval=None))

    @property
    def average(self) -> float:
        if not self._samples:
            return 0.0
        return round(sum(self._samples) / len(self._samples), 1)
