"""Transfer job state and resumable file/directory operations."""
import os
import threading
import time
from pathlib import Path

from .core import (
    CHUNK, AuthError, Cancelled, FatalError, TransferPaused, safe_part, safe_rel,
    sha256_file, unique_path,
)

# --------------------------------------------------------------------------- transfers
class Job:
    QUEUED = "Queued"
    TRANSFERRING = "Transferring"
    PAUSED = "Paused"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"
    CANCELLING = "Cancelling"
    TERMINAL = {COMPLETED, FAILED, CANCELLED}

    def __init__(self, kind, name):
        self.kind, self.name = kind, name
        self.total = 0
        self.base = 0
        self.cur = 0
        self.status = "Preparing"
        self.state = self.QUEUED
        self.error = ""
        self.cancel = threading.Event()
        self.pause_requested = threading.Event()
        self.resume_event = threading.Event()
        self.resume_event.set()
        self._lock = threading.RLock()
        self.finished = False
        self.speed = 0.0
        self.t0 = time.time()
        self.t_end = None
        self._lt, self._ld = time.time(), 0
        self._started = False
        self._active_since = None
        self.active_time = 0.0

    @property
    def done(self):
        return self.base + self.cur

    def start(self):
        with self._lock:
            if self.state != self.QUEUED:
                return False
            now = time.time()
            self._started = True
            self.state = self.TRANSFERRING
            self.t0 = now
            self._active_since = now
            self._lt, self._ld = now, self.done
            return True

    def pause(self):
        with self._lock:
            if self.state not in (self.QUEUED, self.TRANSFERRING):
                return False
            if self._active_since is not None:
                self.active_time += time.time() - self._active_since
                self._active_since = None
            self.state = self.PAUSED
            self.speed = 0.0
            self.pause_requested.set()
            self.resume_event.clear()
            return True

    def resume(self):
        with self._lock:
            if self.state != self.PAUSED:
                return False
            self.pause_requested.clear()
            self.resume_event.set()
            now = time.time()
            self.state = self.TRANSFERRING if self._started else self.QUEUED
            if self._started:
                self._active_since = now
                self._lt, self._ld = now, self.done
            return True

    def checkpoint(self):
        if self.cancel.is_set():
            raise Cancelled()
        if self.pause_requested.is_set():
            raise TransferPaused()

    def wait_until_resumed(self):
        while self.pause_requested.is_set():
            if self.cancel.is_set():
                raise Cancelled()
            self.resume_event.wait(0.1)
        if self.cancel.is_set():
            raise Cancelled()

    def report_progress(self, current):
        self.cur = current

    def request_cancel(self):
        with self._lock:
            if self.state in self.TERMINAL or self.state == self.CANCELLING:
                return False
            self.cancel.set()
            self.resume_event.set()
            if not self._started:
                self.finish(self.CANCELLED)
            else:
                self.state = self.CANCELLING
            return True

    def finish(self, state, error=""):
        with self._lock:
            if self._active_since is not None:
                self.active_time += time.time() - self._active_since
                self._active_since = None
            self.state = state
            self.error = error
            self.finished = True
            self.t_end = time.time()
            self.pause_requested.clear()
            self.resume_event.set()

    def tick(self):
        now = time.time()
        if self.state in (self.QUEUED, self.PAUSED, self.CANCELLING, self.CANCELLED):
            self.speed = 0.0
            return
        if self.finished:
            self.speed = self.done / max(self.active_time, 0.001)
            return
        dt = now - self._lt
        if dt >= 0.5:
            inst = max(0.0, (self.done - self._ld) / dt)
            self.speed = inst if self.speed == 0 else 0.6 * self.speed + 0.4 * inst
            self._lt, self._ld = now, self.done


def with_retry(job, fn, tries=6):
    attempt = 0
    while attempt < tries:
        try:
            return fn()
        except TransferPaused:
            job.wait_until_resumed()
        except (Cancelled, FatalError, AuthError):
            raise
        except (OSError, EOFError, ValueError) as e:
            attempt += 1
            if attempt == tries:
                raise
            job.status = f"Reconnecting ({attempt}/{tries - 1})..."
            for _ in range(min(2 * attempt, 10) * 5):
                if job.cancel.is_set():
                    raise Cancelled()
                time.sleep(0.2)


def run_send(job, client, paths):
    plan = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            for root, _, fs in os.walk(p):
                for f in fs:
                    fp = Path(root) / f
                    plan.append((str(fp), (p.name + "/" + fp.relative_to(p).as_posix()), fp.stat().st_size))
        else:
            plan.append((str(p), p.name, p.stat().st_size))
    job.total = sum(x[2] for x in plan)
    for src, rel, size in plan:
        job.status = "Sending"

        def transfer():
            job.checkpoint()
            client.upload_file(src, rel, job.report_progress, job.cancel, job)

        with_retry(job, transfer)
        job.base += size
        job.cur = 0


def run_get(job, client, items, dest_dir):
    plan = []  # (vpath, dest, size)
    for name, vpath, is_dir, size in items:
        if is_dir:
            top = unique_path(Path(dest_dir) / safe_part(name))
            r = client.rpc(op="tree", path=vpath)
            for f in r["files"]:
                plan.append((vpath + "/" + f["rel"], top / safe_rel(f["rel"]), f["size"]))
            top.mkdir(parents=True, exist_ok=True)
        else:
            plan.append((vpath, unique_path(Path(dest_dir) / safe_part(name)), size))
    job.total = sum(x[2] for x in plan)
    for vpath, dest, size in plan:
        job.status = "Downloading"

        def transfer():
            job.checkpoint()
            client.download_file(vpath, dest, job.report_progress, job.cancel, job)

        with_retry(job, transfer)
        job.base += size
        job.cur = 0


