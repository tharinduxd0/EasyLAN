"""Transfer job state and resumable file/directory operations."""
import os
import threading
import time
from pathlib import Path

from .core import CHUNK, AuthError, Cancelled, FatalError, safe_part, safe_rel, sha256_file, unique_path

# --------------------------------------------------------------------------- transfers
class Job:
    def __init__(self, kind, name):
        self.kind, self.name = kind, name
        self.total = 0
        self.base = 0
        self.cur = 0
        self.status = "Queued"
        self.cancel = threading.Event()
        self.finished = False
        self.speed = 0.0
        self.t0 = time.time()
        self.t_end = None
        self._lt, self._ld = time.time(), 0

    @property
    def done(self):
        return self.base + self.cur

    def tick(self):
        now = time.time()
        if self.finished:
            self.speed = self.done / max((self.t_end or now) - self.t0, 0.001)
            return
        dt = now - self._lt
        if dt >= 0.5:
            inst = max(0.0, (self.done - self._ld) / dt)
            self.speed = inst if self.speed == 0 else 0.6 * self.speed + 0.4 * inst
            self._lt, self._ld = now, self.done


def with_retry(job, fn, tries=6):
    for i in range(tries):
        try:
            return fn()
        except (Cancelled, FatalError, AuthError):
            raise
        except (OSError, EOFError, ValueError) as e:
            if i == tries - 1:
                raise
            job.status = f"Reconnecting ({i + 1}/{tries - 1})..."
            for _ in range(min(2 * (i + 1), 10) * 5):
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
        with_retry(job, lambda: client.upload_file(src, rel, lambda n: setattr(job, "cur", n), job.cancel))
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
        with_retry(job, lambda: client.download_file(vpath, dest, lambda n: setattr(job, "cur", n), job.cancel))
        job.base += size
        job.cur = 0


