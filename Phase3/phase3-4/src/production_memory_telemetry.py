"""Read-only Windows telemetry for the running IVA interpreter and its live descendants."""
from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass
from functools import lru_cache
import os
import re
import time


_LIMITED_QUERY = 0x1000
_SNAP_PROCESS = 0x2
_NO_MORE_FILES = 18
_MAX_DESCENDANTS = 64
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_LEASES = frozenset({"ACQUIRED", "ACTIVE", "HELD", "IDLE", "RELEASED", "STOPPED",
                     "WAITING", "PAUSED", "NONE", "UNKNOWN", "RUNNING"})
_OCCUPANTS = ("service", "blender", "ffmpeg", "ffprobe", "python_or_ocp", "other_descendant")
_SIZE = ctypes.c_size_t


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("default_heap", _SIZE),
        ("module", w.DWORD), ("threads", w.DWORD), ("ppid", w.DWORD),
        ("priority", w.LONG), ("flags", w.DWORD), ("exe", w.WCHAR * 260),
    ]


class _MemoryCounters(ctypes.Structure):
    _fields_ = [
        ("size", w.DWORD), ("faults", w.DWORD),
        ("peak_working_set", _SIZE), ("working_set", _SIZE),
        ("quota_peak_paged", _SIZE), ("quota_paged", _SIZE),
        ("quota_peak_nonpaged", _SIZE), ("quota_nonpaged", _SIZE),
        ("commit", _SIZE), ("peak_commit", _SIZE), ("private", _SIZE),
    ]


@dataclass(frozen=True)
class _Row:
    """Snapshot metadata, never emitted as raw executable names."""
    pid: int
    ppid: int
    exe: str


def _filetime(x):
    return (int(x.dwHighDateTime) << 32) | int(x.dwLowDateTime)


def _api(dll, name, return_type, *arguments):
    fn = getattr(dll, name)
    fn.restype = return_type
    fn.argtypes = list(arguments)
    return fn


class _Native:
    def __init__(self):
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.snapshot = _api(k, "CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
        entry = ctypes.POINTER(_ProcessEntry)
        self.first = _api(k, "Process32FirstW", w.BOOL, w.HANDLE, entry)
        self.next = _api(k, "Process32NextW", w.BOOL, w.HANDLE, entry)
        self.open = _api(k, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        self.close = _api(k, "CloseHandle", w.BOOL, w.HANDLE)
        self.system_time = _api(k, "GetSystemTimeAsFileTime", None, ctypes.POINTER(w.FILETIME))
        self.times = _api(k, "GetProcessTimes", w.BOOL, w.HANDLE, *[ctypes.POINTER(w.FILETIME)] * 4)
        self.count_handles = _api(k, "GetProcessHandleCount", w.BOOL, w.HANDLE, ctypes.POINTER(w.DWORD))
        self.memory = _api(k, "K32GetProcessMemoryInfo", w.BOOL, w.HANDLE,
                           ctypes.POINTER(_MemoryCounters), w.DWORD)

    def list_processes(self):
        mark = w.FILETIME()
        self.system_time(ctypes.byref(mark))
        snapshot = self.snapshot(_SNAP_PROCESS, 0)
        if not snapshot or snapshot == _INVALID_HANDLE:
            raise OSError("snapshot_unavailable")
        records = []
        try:
            entry = _ProcessEntry()
            entry.size = ctypes.sizeof(entry)
            if not self.first(snapshot, ctypes.byref(entry)):
                raise OSError("snapshot_empty")
            while True:
                records.append(_Row(int(entry.pid), int(entry.ppid), str(entry.exe)))
                if not self.next(snapshot, ctypes.byref(entry)):
                    if ctypes.get_last_error() != _NO_MORE_FILES:
                        raise OSError("snapshot_incomplete")
                    break
        finally:
            self.close(snapshot)
        # Reject any PID created after the snapshot started, since it may be a reuse.
        return records, _filetime(mark)

    def metrics(self, pid):
        h = self.open(_LIMITED_QUERY, False, pid)
        if not h:
            return None
        try:
            birth, end, kernel, user = (w.FILETIME() for _ in range(4))
            if not self.times(h, ctypes.byref(birth), ctypes.byref(end), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            if _filetime(end):
                return None
            q = _MemoryCounters()
            q.size = ctypes.sizeof(q)
            got = self.memory(h, ctypes.byref(q), q.size)
            hand = w.DWORD()
            got_handles = self.count_handles(h, ctypes.byref(hand))
            if not got:
                return {"created_filetime": _filetime(birth), "cpu_100ns": _filetime(kernel) + _filetime(user),
                        "handle_count": int(hand.value) if got_handles else None,
                        "private_bytes": None, "working_set_bytes": None, "peak_working_set_bytes": None,
                        "peak_process_commit_bytes": None}
            return {"created_filetime": _filetime(birth), "cpu_100ns": _filetime(kernel) + _filetime(user),
                    "handle_count": int(hand.value) if got_handles else None,
                    "private_bytes": int(q.private), "working_set_bytes": int(q.working_set),
                    "peak_working_set_bytes": int(q.peak_working_set),
                    "peak_process_commit_bytes": int(q.peak_commit)}
        finally:
            self.close(h)


@lru_cache(maxsize=1)
def _native():
    return _Native()


def _classify(exe):
    name = exe.casefold()
    for role in ("blender", "ffmpeg", "ffprobe"):
        if name == f"{role}.exe":
            return role
    if re.fullmatch(r"python(?:w|(?:3(?:\.\d+)?))?\.exe", name):
        # OCP is loaded within Python by CAD, not an independent executable.
        # No module or command-line reads: this is a Python/OCP candidate, not proof of OCP/lane.
        return "python_or_ocp"
    return "other_descendant"


def _lanes(lanes):
    result = {}
    for lane in ("cad", "video"):
        meta = lanes.get(lane) if isinstance(lanes, Mapping) else None
        thread = meta.get("thread") if isinstance(meta, Mapping) else None
        lease = meta.get("lease") if isinstance(meta, Mapping) else None
        safe_lease = lease if type(lease) is bool else (
            lease.upper() if type(lease) is str and lease.upper() in _LEASES else None)
        alive = bool(thread.is_alive()) if thread is not None else None
        native_id = getattr(thread, "native_id", None)
        result[lane] = {"thread_alive": alive, "thread_native_id": native_id if type(native_id) is int else None,
                        "lease": safe_lease, "memory_scope": "shared_service_process"}
    return result


def _collect(native, self_pid):
    snapshot, latest_creation = native.list_processes()
    parent_map = defaultdict(list)
    root = None
    for row in snapshot:
        if row.pid == self_pid:
            root = row
        elif row.pid > 0 and row.ppid != row.pid:
            parent_map[row.ppid].append(row)
    if root is None:
        raise OSError("service_not_in_snapshot")
    todo = deque([(root, None)])
    handled = set()
    result = []
    unavailable = 0
    truncated = False
    while todo:
        row, parent_created = todo.popleft()
        if row.pid in handled:
            continue
        if len(handled) >= _MAX_DESCENDANTS + 1:
            truncated = True
            break
        handled.add(row.pid)
        q = native.metrics(row.pid)
        created = q.get("created_filetime") if q is not None else None
        if not created or created > latest_creation or (parent_created is not None and created < parent_created):
            # An unreadable/dead/reused ancestor must not grant access to unrelated processes.
            unavailable += 1
            continue
        role = "service" if row.pid == self_pid else _classify(row.exe)
        if q.get("private_bytes") is None or q.get("handle_count") is None:
            unavailable += 1
        result.append({"pid": row.pid, "ppid": row.ppid, "role": role, **q})
        todo.extend((c, created) for c in parent_map[row.pid])
    return result, unavailable, truncated


def sample_process_memory(lanes=None):
    """Collect once. Caller rate-limits/persists, and owns host-level free-memory sampling."""
    start = time.perf_counter()
    result = {
        "schema": 1, "sample_utc_ns": time.time_ns(), "service_pid": os.getpid(),
        "memory_coverage": "unavailable", "missing_observations": 0, "descendants_truncated": False,
        "scope": "service_and_live_parent_linked_descendants",
        "limitations": ["between_sample_processes_not_observed", "no_thread_memory_attribution",
                        "python_ocp_module_presence_not_probed", "gpu_not_sampled",
                        "browser_only_if_descendant", "reparented_orphans_not_captured"],
        "lanes": _lanes(lanes), "service": None, "descendants": [],
    }
    if os.name != "nt":
        result["unavailable_reason"] = "windows_only"
    else:
        try:
            rows, unavailable, truncated = _collect(_native(), result["service_pid"])
            root = next((q for q in rows if q["role"] == "service"), None)
            status = "unavailable" if root is None else ("partial" if unavailable or truncated else "sampled")
            result.update(service=root, memory_coverage=status, missing_observations=unavailable,
                          descendants=[q for q in rows if q is not root], descendants_truncated=truncated)
            if root is None:
                result["unavailable_reason"] = "service_identity_or_memory_unavailable"
        except (OSError, AttributeError):
            result["unavailable_reason"] = "windows_process_counters_unavailable"
    result["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 3)
    return result
