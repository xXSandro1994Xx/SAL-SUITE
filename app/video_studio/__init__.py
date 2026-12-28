"""SAL AI Video Studio – Modular local AI Video Suite package."""
from __future__ import annotations

import asyncio

from . import queue_worker, storage
from .router import router

_worker_task: asyncio.Task | None = None


def init() -> None:
    storage.init()


def start_worker() -> asyncio.Task:
    global _worker_task
    _worker_task = asyncio.create_task(queue_worker.worker_loop())
    queue_worker._wakeup.set()
    return _worker_task


def stop_worker() -> None:
    global _worker_task
    if _worker_task is not None:
        _worker_task.cancel()
        _worker_task = None


__all__ = ["init", "router", "start_worker", "stop_worker"]
