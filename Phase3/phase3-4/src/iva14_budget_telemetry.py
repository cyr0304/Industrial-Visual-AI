"""Read-only Windows measurements. No child process is spawned; unavailable is never zero."""
import ctypes as C
import os
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from production_gate_adapter import windows_host_sample
from production_memory_telemetry import sample_process_memory


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class Performance(C.Structure):
    _fields_ = [("cb", C.c_uint32)] + [(n, C.c_size_t) for n in (
        "commit", "limit", "peak", "physical", "available", "cache",
        "kernel", "paged", "nonpaged", "page")] + [
        (n, C.c_uint32) for n in ("handles", "processes", "threads")]


def system_commit():
    perf = Performance()
    api = C.WinDLL("kernel32", use_last_error=True).K32GetPerformanceInfo
    api.argtypes = [C.POINTER(Performance), C.c_uint32]
    perf.cb = C.sizeof(perf)
    if not api(C.byref(perf), perf.cb) or not 0 < perf.commit <= perf.limit or not perf.page:
        raise OSError("performance counters unavailable")
    return tuple(v * perf.page for v in (perf.commit, perf.limit, perf.limit-perf.commit))


class NvMem(C.Structure):
    _fields_ = [(k,C.c_uint64) for k in ("total","free","used")]


class NvUtil(C.Structure):
    _fields_ = [(k,C.c_uint32) for k in ("gpu","memory")]


class NvProc(C.Structure):
    _fields_ = [("pid",C.c_uint32),("used",C.c_uint64),
                ("instance",C.c_uint32),("compute_instance",C.c_uint32)]


@lru_cache(maxsize=1)
def nvml():
    if os.name != "nt":
        return None
    kernel=C.WinDLL("kernel32",use_last_error=True)
    out=C.create_unicode_buffer(32768)
    if not 0 < kernel.GetSystemDirectoryW(out,len(out)) < len(out):
        return None
    try:
        lib=C.WinDLL(str(Path(out.value)/"nvml.dll"), winmode=0x800)
        return lib if lib.nvmlInit_v2()==0 else None
    except (OSError,AttributeError):
        return None


def _pid_memory(api, handle):
    """v2 includes MIG IDs. WDDM's UINT64_MAX is explicitly not a measurement."""
    length=C.c_uint(0)
    rc=api(handle,C.byref(length),None)
    if rc not in (0,7) or length.value>4096:
        return None
    n=length.value+8
    arr=(NvProc*n)()
    length.value=n
    if api(handle,C.byref(length),arr)!=0 or length.value>n:
        return None
    result={}
    for p in arr[:length.value]:
        result[p.pid]=None if p.used==(1<<64)-1 else int(p.used)
    return result


def gpu_sample(blender_pids=()):
    # Stateful NVML init only loads driver user library; no configuration or clock changes.
    base={"sample_utc":utc(),"gpu_coverage":"UNKNOWN","devices":[],
          "gpu_free_bytes":None,"blender_gpu_bytes_by_pid":None}
    try:
        lib=nvml()
        n=C.c_uint()
        if lib is None or lib.nvmlDeviceGetCount_v2(C.byref(n)) or not 0<n.value<=32:
            return base
        for i in range(n.value):
            handle=C.c_void_p()
            if lib.nvmlDeviceGetHandleByIndex_v2(i,C.byref(handle)):
                return base
            mem=NvMem(); util=NvUtil(); temp=C.c_uint()
            memory=lib.nvmlDeviceGetMemoryInfo(handle,C.byref(mem))==0
            got_util=lib.nvmlDeviceGetUtilizationRates(handle,C.byref(util))==0
            got_temp=lib.nvmlDeviceGetTemperature(handle,0,C.byref(temp))==0
            base["devices"].append({"index":i,"total_bytes":mem.total if memory else None,
                "used_bytes":mem.used if memory else None,"free_bytes":mem.free if memory else None,
                "gpu_util_pct":util.gpu if got_util else None,"temperature_c":temp.value if got_temp else None})
            if n.value==1 and memory:
                base["gpu_free_bytes"]=mem.free
                # Never invent GPU attribution when device routing, one API, or WDDM accounting is unknown.
                if blender_pids:
                    a=_pid_memory(lib.nvmlDeviceGetComputeRunningProcesses_v2,handle)
                    b=_pid_memory(lib.nvmlDeviceGetGraphicsRunningProcesses_v2,handle)
                    if a is not None and b is not None:
                        pl={}
                        for pid in blender_pids:
                            vals=[d[pid] for d in (a,b) if pid in d]
                            pl[str(pid)]=max(vals) if vals and None not in vals else None
                        base["blender_gpu_bytes_by_pid"]=pl
        base["gpu_coverage"]="DEVICE_COUNTERS" if base["devices"] else "UNKNOWN"
    except (AttributeError,OSError,ValueError):
        pass
    return base


def host_sample():
    h=windows_host_sample()
    result={"sample_utc":utc(),"c_free":h.disk.c_free,"d_free":h.disk.d_free,
            "ram_free":h.ram_free,"ram_total":h.ram_total}
    try:
        commit,limit,headroom=system_commit()
    except (OSError,AttributeError):
        commit=limit=headroom=None
    result.update(commit_charge_bytes=commit,commit_limit_bytes=limit,commit_headroom_bytes=headroom)
    tree=sample_process_memory()
    rows=([tree["service"]] if tree.get("service") else [])+tree.get("descendants",[])
    fields=("pid","ppid","role","created_filetime","working_set_bytes","peak_working_set_bytes",
            "private_bytes","peak_process_commit_bytes")
    result.update(process_memory=[{k:r.get(k) for k in fields} for r in rows],
                  process_coverage=tree.get("memory_coverage"),process_sample_utc_ns=tree.get("sample_utc_ns"))
    result.update(gpu=gpu_sample([r["pid"] for r in rows if r["role"]=="blender"]))
    return result
