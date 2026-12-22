"""Jobs run side by side, but the 4 GB GPU is used by one of them at a time. Standard library only."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

_LOCK = threading.RLock()
current = threading.local()  # set by the job runner: current.job_id, on_wait() and on_ready()
owner: str | None = None  # id of the job that has the GPU now


@contextmanager
def gpu_turn() -> Iterator[None]:
    """Hold the GPU for one stage. Outside a job (command line, tests) it simply takes the lock."""
    global owner
    waited = False
    while not _LOCK.acquire(timeout=1):
        waited = True
        on_wait = getattr(current, "on_wait", None)
        if on_wait:
            on_wait()  # reports the wait, and raises if the job was cancelled
    previous = owner
    owner = getattr(current, "job_id", None)
    try:
        on_ready = getattr(current, "on_ready", None)
        if waited and on_ready:
            on_ready()
        yield
    finally:
        owner = previous
        _LOCK.release()
