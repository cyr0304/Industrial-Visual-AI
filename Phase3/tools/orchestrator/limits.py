"""Windows Job Object 限制、资源计量和进程树终止。"""

import ctypes as c
import subprocess
import time
from ctypes import wintypes as w

from config import Blocked, Cancelled, MAX_STAGE, launch_env

kernel = c.WinDLL("kernel32", use_last_error=True)
ntdll = c.WinDLL("ntdll")


class Basic(c.Structure):
    _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                ("minimum", c.c_size_t), ("maximum", c.c_size_t), ("active", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class IO(c.Structure):
    _fields_ = [(name, c.c_uint64) for name in ("reads", "writes", "other", "read_bytes", "write_bytes", "other_bytes")]


class Limits(c.Structure):
    _fields_ = [("basic", Basic), ("io", IO), ("process_memory", c.c_size_t), ("job_memory", c.c_size_t),
                ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]


class CpuRate(c.Structure):
    _fields_ = [("flags", w.DWORD), ("rate", w.DWORD)]


class Accounting(c.Structure):
    _fields_ = [(key, c.c_int64) for key in ("user", "kernel", "period_user", "period_kernel")] + [
        (key, w.DWORD) for key in ("faults", "processes", "active", "exited")]


kernel.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
kernel.CreateJobObjectW.restype = w.HANDLE
kernel.CloseHandle.argtypes = [w.HANDLE]
kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
kernel.QueryInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p]
kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
kernel.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
ntdll.NtResumeProcess.argtypes = [w.HANDLE]
ntdll.NtResumeProcess.restype = c.c_long


def size_tree(path):
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def run(command, work, log, cancel, metrics, timeout=240, browser=False, *,
        max_stage_bytes=MAX_STAGE, cpu_rate=None, below_normal=False,
        writer_started=None, writer_settled=None):
    """Run one bounded Windows child tree; overrides never mutate shared CAD defaults."""
    if type(max_stage_bytes) is not int or max_stage_bytes < 1:
        raise ValueError("Invalid stage byte limit")
    if cpu_rate is not None and (type(cpu_rate) is not int or not 1 <= cpu_rate <= 10000):
        raise ValueError("Invalid Windows Job CPU rate")
    tracked = writer_started is not None or writer_settled is not None
    if tracked and not (callable(writer_started) and callable(writer_settled)):
        raise ValueError("Writer proof requires both callbacks")
    temp = work / ".temp"
    temp.mkdir(exist_ok=True)
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    limit = Limits()
    limit.basic.flags = 0x2000 | 0x0200 | 0x0008  # 关闭时终止、任务内存上限、进程数上限。
    limit.basic.active = 36 if browser else 3
    limit.job_memory = (3 if browser else 2) * 1024**3
    if below_normal:
        limit.basic.flags |= 0x0020  # JOB_OBJECT_LIMIT_PRIORITY_CLASS
        limit.basic.priority = subprocess.BELOW_NORMAL_PRIORITY_CLASS
    started = time.monotonic()
    process = None
    registered = False
    try:
        if not kernel.SetInformationJobObject(job, 9, c.byref(limit), c.sizeof(limit)):
            raise c.WinError(c.get_last_error())
        if cpu_rate is not None:
            rate = CpuRate(0x1 | 0x4, cpu_rate)  # ENABLE | HARD_CAP
            if not kernel.SetInformationJobObject(job, 15, c.byref(rate), c.sizeof(rate)):
                raise Blocked(f"Windows could not enforce the video CPU cap ({c.get_last_error()}).")
        with log.open("ab") as stream:
            process = subprocess.Popen([str(part) for part in command], cwd=work, env=launch_env(temp),
                                       stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                       creationflags=0x00000004 | subprocess.CREATE_NO_WINDOW)
            if tracked:
                writer_started()
                registered = True
            if not kernel.AssignProcessToJobObject(job, int(process._handle)):
                raise Blocked(f"无法启用子进程资源限制。Windows 错误 {c.get_last_error()}。")
            if ntdll.NtResumeProcess(int(process._handle)) != 0:
                raise Blocked("无法启动已受限的子进程。")
            next_size = started
            while process.poll() is None:
                if cancel():
                    raise Cancelled("已取消生产任务。")
                if time.monotonic() - started > timeout:
                    raise TimeoutError(f"阶段子进程超过 {timeout} 秒。")
                if time.monotonic() >= next_size:
                    try:
                        disk_bytes = size_tree(work) + log.stat().st_size
                    except FileNotFoundError:
                        disk_bytes = log.stat().st_size
                    if disk_bytes > max_stage_bytes:
                        raise ValueError(f"阶段产物或日志超过 {max_stage_bytes // 1024**2} MiB。")
                    next_size = time.monotonic() + 0.6
                time.sleep(0.10)
        if size_tree(work) + log.stat().st_size > max_stage_bytes:
            raise ValueError(f"阶段产物或日志超过 {max_stage_bytes // 1024**2} MiB。")
        if process.returncode == 23:
            raise Blocked("处理条件超出支持范围。详细原因见阶段日志。")
        if process.returncode:
            raise RuntimeError(f"阶段子进程退出码 {process.returncode}，请查看阶段日志。")
    finally:
        try:
            if process is not None:
                if process.poll() is None:
                    kernel.TerminateJobObject(job, 1)
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=15)
                kernel.TerminateJobObject(job, 1)
                acct = Accounting()
                tree_exit_verified = False
                for _ in range(20):
                    queried = kernel.QueryInformationJobObject(job, 1, c.byref(acct), c.sizeof(acct), None)
                    if not acct.active and (queried or not tracked):
                        tree_exit_verified = bool(queried and process.returncode is not None)
                        break
                    time.sleep(0.05)
                kernel.QueryInformationJobObject(job, 9, c.byref(limit), c.sizeof(limit), None)
                metrics.append({"wall_seconds": round(time.monotonic() - started, 3),
                                "cpu_seconds": round((acct.user + acct.kernel) / 10_000_000, 3),
                                "peak_commit_bytes": limit.peak_job, "processes": acct.processes,
                                "remaining_descendants": acct.active, "exit_code": process.returncode,
                                "max_stage_bytes": max_stage_bytes, "cpu_rate_10000": cpu_rate,
                                "priority": "below-normal" if below_normal else "cap-unchanged"})
                if tracked:
                    metrics[-1]["writer_tree_exit_verified"] = tree_exit_verified
                    if tree_exit_verified and registered:
                        writer_settled()
                    elif registered:
                        raise RuntimeError("Could not verify Windows Job writer tree exited; lease remains charged")
        finally:
            kernel.CloseHandle(job)
