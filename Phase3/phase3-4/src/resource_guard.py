"""Machine-pressure admission, windowed volume trend and owned-tree observations.

This module never changes a host setting, removes an artifact or signals a process.
Caller may defer an unstarted job or fail at a private output quota boundary.
"""
import ctypes
import json
import math
import os
import shutil
import stat
import threading
import time
from collections import deque
from pathlib import Path

GIB = 1 << 30
DEFAULT = Path(__file__).with_name("resource-policy.json")
KEYS = set("""schema memory_warning_gib memory_warning_pct memory_critical_gib memory_critical_pct
disk_warning_gib disk_warning_pct disk_critical_gib disk_critical_pct forecast_hours
forecast_min_seconds forecast_window_seconds sample_seconds quota_poll_seconds
job_limit_gib work_limit_gib legacy_disk_floor_gib fail_debug_days max_active_heavy""".split())


def policy(path=None):
    cfg = json.loads(Path(path or os.environ.get("IVA_RESOURCE_POLICY") or DEFAULT).read_text(encoding="utf-8-sig"))
    if set(cfg) != KEYS or type(cfg["schema"]) is not int or cfg["schema"] != 1:
        raise ValueError("Unsupported or incomplete resource policy")
    for key, value in cfg.items():
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("Invalid positive resource setting: " + key)
        if key.endswith("_pct") and value >= 100:
            raise ValueError("Invalid percentage: " + key)
    if type(cfg["max_active_heavy"]) is not int or cfg["max_active_heavy"] not in (1,2):
        raise ValueError("Only one or two active heavy lanes are supported")
    for resource in ("memory", "disk"):
        for units in ("gib", "pct"):
            if cfg[f"{resource}_critical_{units}"] >= cfg[f"{resource}_warning_{units}"]:
                raise ValueError("Critical reserve must be smaller than warning reserve")
    if (cfg["forecast_window_seconds"] < cfg["forecast_min_seconds"] or
        cfg["forecast_window_seconds"]/cfg["sample_seconds"] > 4096 or
        cfg["job_limit_gib"] > cfg["work_limit_gib"]):
        raise ValueError("Resource policy windows or ceilings incoherent")
    return cfg


class _Memory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
        (k, ctypes.c_uint64) for k in ("total", "free", "page_total", "page_free",
                                        "virt_total", "virt_free", "ext_free")]


def capacity(work):
    """GlobalMemoryStatusEx and volume of the actual workspace, not process RSS/free C:."""
    memory = _Memory()
    memory.length = ctypes.sizeof(memory)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
        raise OSError("GlobalMemoryStatusEx failed")
    disk = shutil.disk_usage(work)
    return dict(memory_free=memory.free, memory_total=memory.total,
                disk_free=disk.free, disk_total=disk.total)


def level(free, total, cfg, key):
    if type(total) is not int or type(free) is not int or not 0 <= free <= total or not total:
        raise ValueError("Invalid capacity sample: " + key)
    for state in ("critical", "warning"):
        if free <= cfg[key+"_"+state+"_gib"] * GIB or 100*free <= cfg[key+"_"+state+"_pct"]*total:
            return state.upper()
    return "NORMAL"


class Monitor:
    def __init__(self, work, cfg=None, probe=capacity, clock=time.monotonic, emit=None):
        self.work, self.cfg, self.probe, self.clock, self.emit = work, cfg or policy(), probe, clock, emit
        self.lock = threading.RLock()
        self.rows = deque(maxlen=4098)
        self.last = self.updated = self.key = None

    def sample(self, *, force=False):
        with self.lock:
            now = self.clock()
            if not force and self.last is not None and now-self.updated < self.cfg["sample_seconds"]:
                return self.last.copy()
            c = self.cfg
            try:
                v = self.probe(self.work)
                ram = level(v["memory_free"], v["memory_total"], c, "memory")
                disk = level(v["disk_free"], v["disk_total"], c, "disk")
                while self.rows and now-self.rows[0][0] > c["forecast_window_seconds"]:
                    self.rows.popleft()
                if self.rows and (now < self.rows[-1][0] or v["disk_total"] != self.rows[-1][2]):
                    self.rows.clear()
                if not self.rows or now - self.rows[-1][0] >= c["sample_seconds"]:
                    self.rows.append((now, v["disk_free"], v["disk_total"]))
                span = now-self.rows[0][0]
                rate = None
                eta = None
                if len(self.rows)>=2 and span >= c["forecast_min_seconds"]:
                    rate = (self.rows[0][1]-v["disk_free"])/span
                    floor = max(c["disk_critical_gib"]*GIB, c["disk_critical_pct"]/100*v["disk_total"],
                                c["legacy_disk_floor_gib"]*GIB)
                    if rate > 0:
                        eta = max(0., v["disk_free"]-floor)/rate
                early = eta is not None and eta <= c["forecast_hours"]*3600
                # Preserve the pre-existing hard low-water refusal, while explaining it here.
                legacy_floor = v["disk_free"] < c["legacy_disk_floor_gib"]*GIB
                cad = "REJECT" if "CRITICAL" in (ram,disk) or legacy_floor else "ACCEPT"
                film = "REJECT" if cad=="REJECT" else ("DEFER" if "WARNING" in (ram,disk) or early else "ACCEPT")
                record = {**v, "memory":ram,"disk":disk,"early_warning":early,"legacy_floor":legacy_floor,
                    "trend_net_volume_bytes_per_sec":rate,"trend_window_seconds":span,
                    "trend_eta_sec_to_reserve":eta,"attribution":"entire volume, not IVA-specific",
                    "cad":cad,"video":film,"pressure_observed":True}
            except (OSError,ValueError,KeyError,AttributeError) as exc:
                self.rows.clear()
                record = {"memory":"UNKNOWN","disk":"UNKNOWN","cad":"REJECT","video":"REJECT",
                          "pressure_observed":False,"probe_error":type(exc).__name__}
            k = tuple(record.get(i) for i in ("memory","disk","early_warning","legacy_floor","cad","video"))
            self.last,self.updated=record,now
            if k != self.key:
                self.key=k
                if self.emit:
                    self.emit(record.copy())
            return record.copy()

    def permit(self,lane):
        return self.sample()[lane]=="ACCEPT"


def tree_bytes(root):
    """Logical bytes once per hardlink in this tree; never walk symlinks/junctions."""
    root=Path(root)
    def special(st):
        return bool(getattr(st,"st_file_attributes",0)&0x400) or stat.S_ISLNK(st.st_mode)
    try:
        first=root.lstat()
    except FileNotFoundError:
        return 0
    if special(first):
        raise ValueError("Refusing reparse root for quota measurement")
    found=set()
    pending=[root]
    total=0
    while pending:
        folder=pending.pop()
        with os.scandir(folder) as children:
            for child in children:
                try:
                    s=child.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if special(s):
                    continue
                if stat.S_ISDIR(s.st_mode):
                    pending.append(child.path)
                elif stat.S_ISREG(s.st_mode):
                    # On Windows cached DirEntry.stat() omits inode data. Get the real file
                    # identity without following reparse points, not the count of linked names.
                    if not s.st_ino:
                        try:s=os.stat(child.path,follow_symlinks=False)
                        except FileNotFoundError:continue
                        if special(s) or not stat.S_ISREG(s.st_mode):continue
                    key=(s.st_dev,s.st_ino) if s.st_ino else child.path
                    if key not in found:
                        total+=s.st_size
                        found.add(key)
    return total


class Quota:
    """Private job/attempt disk budget sampled during work; not an OS filesystem quota."""
    def __init__(self,root,cfg=None,clock=time.monotonic,measure=tree_bytes,limit_error=ValueError):
        self.root,self.cfg,self.clock,self.measure,self.limit_error=root,cfg or policy(),clock,measure,limit_error
        self.next=0.
        self.peak=self.samples=0
        self.limit=int(self.cfg["job_limit_gib"]*GIB)
    def check(self,force=False):
        now=self.clock()
        if force or now>=self.next:
            size=self.measure(self.root)
            self.samples+=1
            self.peak=max(self.peak,size)
            self.next=now+self.cfg["quota_poll_seconds"]
            if size>=self.limit:
                raise self.limit_error(f"Private task disk limit reached: {size} >= {self.limit} bytes")
        return False
    def evidence(self):
        return {"observed_peak_bytes":self.peak,"task_limit_bytes":self.limit,
                "samples":self.samples,"poll_seconds":self.cfg["quota_poll_seconds"],
                "kind":"logical_tree_budget_not_filesystem_hard_quota"}


class AdmissionPaused(Exception):
    def __init__(self,info):
        self.info=info
        super().__init__(info["message"])


def owned_footprint(work,job):
    """Read-only snapshot; only exact job folders and validated attempt-id syntax are attributed."""
    import re
    if not re.fullmatch(r"upload-[0-9a-f]{16}",job):
        raise ValueError("Unknown upload job ID")
    cad=re.compile(re.escape(job)+r"(?:-incomplete-[0-9a-f]{12})?")
    videos=re.compile(re.escape(job)+r"(?:-(?:unified|showcase|turntable|exploded)-[0-9a-f]{12})?")
    measured={"upload":tree_bytes(work/"upload"/job),"cad":0,"video":0}
    for name,rx,key in (("cad",cad,"cad"),("jobs",videos,"video")):
        top=work/name
        if top.exists():
            for folder in top.iterdir():
                if rx.fullmatch(folder.name):
                    measured[key]+=tree_bytes(folder)
    return {**measured,"total_bytes":sum(measured.values()),"method":"logical bytes; hardlinks deduplicated within each directory"}


def owned_quota(root,work,cfg,limit_error):
    import re
    match=re.fullmatch(r"(upload-[0-9a-f]{16})(?:-(?:unified|showcase|turntable|exploded)-[0-9a-f]{12})?",root.name)
    if match:
        return Quota(root,cfg=cfg,measure=lambda _:owned_footprint(work,match[1])["total_bytes"],limit_error=limit_error)
    return Quota(root,cfg=cfg,limit_error=limit_error)
