"""Up to five jobs at once while RAM allows; the GPU is shared in turns (see gpu.py). Jobs are saved to disk."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
import time
import urllib.request
import uuid
from typing import Any, Callable

from . import gpu
from .common import COMFY_URL, JOBS_DIR, ROOT, WORKER_PYTHON, now, read_json, write_json
from .logs import log

MAX_PARALLEL = 5
MIN_FREE_RAM_GB = 8.0  # needed to start another job while one is already running


def free_ram_gb() -> float:
    if os.name != "nt":
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1024**3

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong)
            for name in ("total", "available", "total_page", "free_page", "total_virtual", "free_virtual", "extended")
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.available / 1024**3


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, kind: str, title: str, run: Callable[["Job"], dict[str, Any] | None]) -> None:
        self.id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        self.folder = JOBS_DIR / self.id
        self.run = run
        self.cancel_requested = False
        self._saving = threading.Lock()
        self._before_wait = "Starting..."
        self.process: subprocess.Popen | None = None
        self._clock = time.perf_counter()
        self.data: dict[str, Any] = {
            "id": self.id, "kind": kind, "title": title, "state": "queued", "message": "Waiting in the queue...",
            "progress": None, "created_at": now(), "seconds": None, "log": [], "metrics": {}, "result": None, "error": None,
        }
        self.save()

    def save(self) -> None:
        with self._saving:
            write_json(self.folder / "job.json", self.data)

    def wait_for_gpu(self) -> None:
        if self.cancel_requested:
            raise Cancelled
        if self.data["message"] != "Waiting for the GPU...":
            self._before_wait = self.data["message"]
            self.update("Waiting for the GPU...")

    def got_gpu(self) -> None:
        self.update(self._before_wait)

    def update(self, message: str | None = None, progress: float | None = None, metrics: dict | None = None) -> None:
        if self.cancel_requested:
            raise Cancelled
        if message:
            self.data["message"] = message
            elapsed = round(time.perf_counter() - self._clock, 1)
            self.data["log"] = (self.data["log"] + [{"at": elapsed, "text": message}])[-200:]
        if progress is not None:
            self.data["progress"] = round(progress, 3)
        if metrics:
            self.data["metrics"].update(metrics)
        self.save()

    def worker(self, script: str, *arguments: str) -> None:
        """Run a GPU script with the ComfyUI Python and follow its progress."""
        if not WORKER_PYTHON.is_file():
            raise RuntimeError("The ComfyUI environment is missing. Run setup.ps1 first.")
        self.folder.mkdir(parents=True, exist_ok=True)
        error = None
        tail: list[str] = []
        with (self.folder / "worker.log").open("a", encoding="utf-8") as log:
            self.process = subprocess.Popen(
                [str(WORKER_PYTHON), "-u", str(ROOT / "workers" / script), *arguments],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                env=_worker_environment(),
            )
            try:
                for line in self.process.stdout:
                    log.write(line)
                    if not line.startswith("@@"):
                        tail = (tail + [line.strip()])[-8:]
                        continue
                    event = json.loads(line[2:])
                    error = event.pop("error", error)
                    self.update(**event)
                code = self.process.wait()
            finally:
                if self.process.poll() is None:
                    self.process.kill()
                self.process = None
        if self.cancel_requested:
            raise Cancelled
        if code != 0:
            raise RuntimeError(error or f"{script} stopped unexpectedly: " + " | ".join(tail)[-800:])


def _worker_environment() -> dict[str, str]:
    return {**os.environ, "PYTHONIOENCODING": "utf-8", "HF_HUB_OFFLINE": "1", "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"}


class JobQueue:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.waiting: list[Job] = []
        self.running: set[str] = set()
        self.changed = threading.Condition()
        # Jobs left over from a previous run of the server can never finish.
        for path in JOBS_DIR.glob("*/job.json"):
            data = read_json(path)
            if data and data["state"] in ("queued", "running"):
                data.update(state="error", error="The studio was restarted while this job was waiting or running.")
                log.warning("Job lost in a restart: %s '%s' [%s]", data["kind"], data["title"], data["id"])
                write_json(path, data)
        threading.Thread(target=self._dispatch, daemon=True).start()

    def submit(self, kind: str, title: str, run: Callable[[Job], dict[str, Any] | None]) -> Job:
        job = Job(kind, title, run)
        with self.changed:
            self.jobs[job.id] = job
            self.waiting.append(job)
            self.changed.notify()
        return job

    def _blocked(self) -> str | None:
        """Why the next job cannot start yet. The first job always may."""
        if len(self.running) >= MAX_PARALLEL:
            return f"Queued: {MAX_PARALLEL} jobs are already running."
        free = free_ram_gb()
        if self.running and free < MIN_FREE_RAM_GB:
            return f"Queued: not enough free RAM ({free:.1f} GB free, {MIN_FREE_RAM_GB:.0f} GB needed)."
        return None

    def _dispatch(self) -> None:
        while True:
            with self.changed:
                try:
                    self._start_next()
                except Exception:  # this thread must survive, or no job would ever start again
                    log.exception("The next job could not be started")
                self.changed.wait(timeout=3)  # one start per tick, so RAM use shows before the next

    def _start_next(self) -> None:
        if not self.waiting:
            return
        job = self.waiting[0]
        reason = self._blocked()
        if reason:
            if job.data["message"] != reason:
                job.data["message"] = reason
                job.save()
            return
        self.waiting.pop(0)
        self.running.add(job.id)
        job.data.update(state="running", message="Starting...")
        threading.Thread(target=self._run, args=(job,), daemon=True).start()

    def _run(self, job: Job) -> None:
        gpu.current.job_id, gpu.current.on_wait, gpu.current.on_ready = job.id, job.wait_for_gpu, job.got_gpu
        log.info("Job started: %s '%s' [%s]", job.data["kind"], job.data["title"], job.id)
        started = time.perf_counter()
        job._clock = started
        try:
            job.save()
            result = job.run(job)
            job.data.update(state="done", result=result, progress=1.0)
        except Cancelled:
            job.data.update(state="cancelled", message="Cancelled.")
        except Exception as exc:  # the page must always learn why a job stopped
            if job.cancel_requested:
                job.data.update(state="cancelled", message="Cancelled.")
            else:
                job.data.update(state="error", error=str(exc))
                log.exception("Job failed: %s '%s' [%s]", job.data["kind"], job.data["title"], job.id)
        job.data["seconds"] = round(time.perf_counter() - started, 1)
        if job.data["state"] != "error":
            log.info("Job %s: %s '%s' [%s] after %s s", job.data["state"], job.data["kind"], job.data["title"], job.id, job.data["seconds"])
        try:
            job.save()
        finally:  # a full disk or locked file must not occupy a slot forever
            with self.changed:
                self.running.discard(job.id)
                self.changed.notify()

    def cancel(self, job_id: str) -> None:
        with self.changed:
            job = self.jobs.get(job_id)
            if not job or job.data["state"] not in ("queued", "running"):
                raise ValueError("That job is not running.")
            job.cancel_requested = True
            if job in self.waiting:
                self.waiting.remove(job)
                job.data.update(state="cancelled", message="Cancelled.")
                job.save()
                log.info("Job cancelled in the queue: %s '%s' [%s]", job.data["kind"], job.data["title"], job.id)
                return
        if job.process:
            job.process.kill()
        elif gpu.owner == job.id:
            # Stop the shot ComfyUI is rendering, but only if the GPU is really this job's right now.
            try:
                urllib.request.urlopen(urllib.request.Request(f"{COMFY_URL}/interrupt", b"{}"), timeout=10).close()
            except OSError:
                pass

    def busy_with(self, key: str) -> bool:
        return any(j.data["state"] in ("queued", "running") and key in j.data["title"] for j in list(self.jobs.values()))

    def recent(self, limit: int = 40) -> list[dict[str, Any]]:
        found = []
        for folder in sorted(JOBS_DIR.glob("*"), reverse=True)[:limit]:
            data = read_json(folder / "job.json")
            if data:
                found.append({**data, "log": data["log"][-1:]})
        return found

    def get(self, job_id: str) -> dict[str, Any] | None:
        return read_json(JOBS_DIR / job_id / "job.json")
