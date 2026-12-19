"""Phase 3-4 本地有界串行队列。保留请求、终态与重试记录。"""

import argparse
import json
import msvcrt
import os
import re
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

from video_job import PROFILES, WORK, load, now, render_lock, run_job, save
from production_gate_adapter import WorkerGateRequired, production_profile_required

QUEUE = WORK / "queue"
CAPACITY = 8
ID_PATTERN = re.compile(r"q-[a-f0-9]{16}")


@contextmanager
def lock(name):
    # This independent queue has no controller-owned dual-volume reservation.
    # In the experimental profile it stays list-only, even within another writer context.
    if production_profile_required(WORK):
        raise WorkerGateRequired("Use the lease-owning HTTP controller for production-profile writes")
    QUEUE.mkdir(parents=True, exist_ok=True)
    with (QUEUE / name).open("a+b") as stream:
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def requests():
    return sorted((load(file) for file in QUEUE.glob("q-*.json")), key=lambda row: (row["submitted"], row["id"]))


def submit(cad, config, profile):
    source = cad.resolve()
    if not source.is_relative_to(WORK / "cad") or not (source / "state.json").is_file():
        raise ValueError("输入须为独立 CAD 任务目录。")
    payload = load(config)
    if not isinstance(payload, dict):
        raise ValueError("配置必须是 JSON 对象。")
    with lock("requests.lock"):
        if sum(row["status"] == "QUEUED" for row in requests()) >= CAPACITY:
            raise ValueError("等待队列已满，上限为 8。")
        job = "q-" + uuid.uuid4().hex[:16]
        row = {"id": job, "submitted": now(), "cad": str(source), "config": payload, "profile": profile,
               "status": "QUEUED", "attempts": []}
        save(QUEUE / f"{job}.json", row)
    return row


def get(job):
    if not ID_PATTERN.fullmatch(job):
        raise ValueError("队列任务编号无效。")
    path = QUEUE / f"{job}.json"
    return path, load(path)


def alter(job, action):
    with lock("requests.lock"):
        path, row = get(job)
        if action == "cancel" and row["status"] in {"QUEUED", "RUNNING"}:
            if row["status"] == "RUNNING":
                target = WORK / "jobs" / job
                target.mkdir(parents=True, exist_ok=True)
                (target / "cancel").touch()
                row["cancel_requested"] = True
            else:
                row.update(status="CANCELLED", ended=now())
        elif action == "retry" and row["status"] in {"FAIL", "BLOCKED", "CANCELLED"}:
            if sum(item["status"] == "QUEUED" for item in requests()) >= CAPACITY:
                raise ValueError("等待队列已满，上限为 8。")
            (WORK / "jobs" / job / "cancel").unlink(missing_ok=True)
            row.update(status="QUEUED", submitted=now(), cancel_requested=False)
        else:
            raise ValueError("当前状态不支持此操作。")
        save(path, row)
    return row


def run_once():
    with lock("worker.lock"), render_lock():
        with lock("requests.lock"):
            pending = [item for item in requests() if item["status"] in {"QUEUED", "RUNNING"}]
            if not pending:
                return None
            chosen = next((item for item in pending if item["status"] == "RUNNING"), pending[0])
            path, row = get(chosen["id"])
            job = row["id"]
            if row["status"] == "RUNNING":
                row["attempts"][-1].update(status="INTERRUPTED", ended=now())
            row.update(status="RUNNING", worker_pid=os.getpid())
            attempt = {"number": len(row["attempts"]) + 1, "started": now()}
            row["attempts"].append(attempt)
            save(path, row)
        target = WORK / "jobs" / job
        target.mkdir(parents=True, exist_ok=True)
        observed = run_job(Path(row["cad"]), row["config"], row["profile"], job)
        log = target / f"queue-attempt-{attempt['number']:03}.json"
        save(log, observed)
        with lock("requests.lock"):
            path, row = get(job)
            status = observed["status"]
            row["attempts"][-1].update(ended=now(), status=status,
                                      log=str(log.relative_to(WORK)))
            row.update(status=status, ended=now())
            save(path, row)
        return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    submission = commands.add_parser("submit", help="登记待运行任务。")
    submission.add_argument("cad", type=Path)
    submission.add_argument("config", type=Path)
    submission.add_argument("profile", choices=PROFILES)
    for action in ("cancel", "retry"):
        commands.add_parser(action).add_argument("job")
    commands.add_parser("list", help="查看队列。")
    commands.add_parser("run", help="顺序处理待运行任务。")
    args = parser.parse_args()
    try:
        if args.action == "submit":
            print(json.dumps(submit(args.cad, args.config, args.profile), ensure_ascii=False))
        elif args.action in {"cancel", "retry"}:
            print(json.dumps(alter(args.job, args.action), ensure_ascii=False))
        elif args.action == "list":
            print(json.dumps(requests(), ensure_ascii=False))
        else:
            while row := run_once():
                print(json.dumps(row, ensure_ascii=False), flush=True)
    except (OSError, ValueError, WorkerGateRequired) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
