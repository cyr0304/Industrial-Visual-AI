"""Exclusive staging controller ownership and append-only scheduling telemetry."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
import msvcrt
import os
import threading
import time
from uuid import uuid4


class _HeldController:
    def __init__(self,work,handle):
        self.work=work.resolve();self.handle=handle;self.pid=os.getpid();self.active=False
    def matches(self,work):
        return self.active and self.pid==os.getpid() and not self.handle.closed and self.work==work.resolve()

@contextmanager
def controller_lock(work):
    """Prevent a second process recovering an active controller's receipts."""
    work.mkdir(parents=True, exist_ok=True)
    with (work / "upload-controller.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError("This work directory already has an upload controller") from error
        fence=_HeldController(work,lock);fence.active=True
        try:
            yield fence
        finally:
            fence.active=False
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


class Journal:
    def __init__(self, path):
        self.path = path
        self.boot_id = uuid4().hex
        self.lock = threading.Lock()

    def write(self, lane, event, *, job=None, attempt=None, status=None, **details):
        with self.lock:
            row = {
                "schema": 1, "boot_id": self.boot_id,
                "utc": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
                "monotonic_ns": time.monotonic_ns(), "pid": os.getpid(),
                "thread_id": threading.get_native_id(), "thread": threading.current_thread().name,
                "lane": lane, "event": event, "job": job, "attempt": attempt,
                "status": status, **details,
            }
            try:
                with self.path.open("a+b") as stream:
                    if stream.tell():
                        stream.seek(-1, os.SEEK_END)
                        if stream.read(1) != b"\n":
                            stream.write(b"\n")  # isolate a crash-torn trailing record
                    stream.write(json.dumps(row, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n")
                    stream.flush()
                    os.fsync(stream.fileno())
            except OSError:
                logging.getLogger(__name__).exception("Could not persist %s/%s telemetry", lane, event)
