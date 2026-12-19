"""在冻结版 Windows Job Object 之外应用 3-4 阶段磁盘预算。"""

import os
import shutil
import time

from resource_guard import owned_quota, policy, tree_bytes
from production_gate_adapter import check_stage_boundary, require_worker_start

import limits
from config import Blocked

GIB = 1024**3
VIDEO_STAGE_CAP = 24 * GIB
VIDEO_MAX_THREADS = 8  # Preserve the existing Blender renderer's maximum.


def video_cpu_policy(logical=None, budget=VIDEO_MAX_THREADS):
    # Keep one logical processor's worth of headroom whenever the host allows
    # it. Never exceed the existing renderer/encoder thread budget.
    logical = logical or os.cpu_count() or 1
    if logical < 1 or budget < 1:
        raise ValueError("Invalid video CPU budget")
    threads = min(budget, max(1, logical - 1))
    return threads, max(1, threads * 10000 // logical) if logical > 1 else None


def allocated_logical_size(path):
    return tree_bytes(path)


def guard_local(work, target, work_limit=None, job_limit=None, *, cfg=None):
    """Task/workspace bounds, independent of global host pressure."""
    cfg = cfg or policy()
    if allocated_logical_size(target) >= (cfg["job_limit_gib"]*GIB if job_limit is None else job_limit):
        raise Blocked("任务存储达到上限。")
    if allocated_logical_size(work) >= (cfg["work_limit_gib"]*GIB if work_limit is None else work_limit):
        raise Blocked("工作目录存储达到上限。")


def guard_volume(work, target, floor=None, work_limit=None, job_limit=None, *, cfg=None):
    cfg = cfg or policy()
    if require_worker_start("cad", work, target) is not None:
        return guard_local(work, target, work_limit, job_limit, cfg=cfg)
    free = shutil.disk_usage(work)
    floor = cfg["legacy_disk_floor_gib"]*GIB if floor is None else floor
    critical = max(cfg["disk_critical_gib"]*GIB, cfg["disk_critical_pct"]/100*free.total)
    if free.free < floor or free.free <= critical:
        raise Blocked("工作卷已达到磁盘临界保留线。")
    return guard_local(work, target, work_limit, job_limit, cfg=cfg)


def writer_callbacks(active):
    if active is None:
        return {}
    return {"writer_started": active.writer_started, "writer_settled": active.writer_exited}


def run_video(command, folder, log, cancel, metrics, *, work, target, timeout, cpu_budget=VIDEO_MAX_THREADS):
    next_check = 0
    cfg=policy()
    quota=owned_quota(target,work,cfg,Blocked)
    active = require_worker_start("video", work, target)

    def check_storage():
        quota.check(force=True)
        if active is None:
            guard_volume(work, target, cfg=cfg)
        else:
            guard_local(work, target, cfg=cfg)

    def check():
        nonlocal next_check
        if cancel():
            return True
        if time.monotonic() >= next_check:
            check_storage()
            next_check = time.monotonic() + cfg["quota_poll_seconds"]
        return False

    check_storage()
    if active is not None:
        check_stage_boundary("video", work, target)
        # The pause may have lasted long enough for task-owned data to change.
        check_storage()
    _, cpu_rate = video_cpu_policy(budget=cpu_budget)
    try:
        result=limits.run(command, folder, log, check, metrics, timeout=timeout,
                          max_stage_bytes=min(VIDEO_STAGE_CAP,quota.limit), cpu_rate=cpu_rate, below_normal=True,
                          **writer_callbacks(active))
        quota.check(force=True)  # fast producer may terminate between samples
        return result
    finally:
        # Do not change legacy metrics shape; process metrics carry attributable disk observations.
        if metrics:
            metrics[-1]["task_disk"]=quota.evidence()
