"""持久化串行队列和经哈希核对的阶段提交。"""

import copy
import msvcrt
import re
import shutil
import threading
import time
import traceback
import uuid

from baseline import verify
from config import (MAX_JOBS, MAX_STAGE, MAX_STORE, OUTPUT, SETTINGS, STAGES,
                    Blocked, Cancelled, digest, inventory, load, now, save, signature)
from inputs import check
from limits import run, size_tree
from stages import DEPENDENCIES, execute, fingerprint, toolchain

JOB_PATTERN = re.compile(r"job-[0-9a-f]{20}")
RETRYABLE = {"FAILED", "BLOCKED", "CANCELLED"}


class Engine:
    def __init__(self, root=OUTPUT, channels=("chrome", "msedge"), workers=1, fault=None):
        self.root = root.resolve()
        if not self.root.is_relative_to(OUTPUT.resolve()):
            raise ValueError("生产目录须位于 Phase 3-3 的独立目录内。")
        if workers != 1:
            raise ValueError("当前已验证的并发上限为 1。")
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs = self.root / "jobs"
        self.jobs.mkdir(exist_ok=True)
        self.lockfile = (self.root / ".队列.lock").open("a+b")
        self.lockfile.seek(0)
        try:
            msvcrt.locking(self.lockfile.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            self.lockfile.close()
            raise Blocked("已有生产引擎正在使用此目录。") from error
        try:
            checked = verify()
            if checked["status"] != "PASS":
                raise Blocked("冻结的上游校验未通过，请查看正式清单。")
            self.tools = toolchain(channels)
            self.condition = threading.Condition(threading.RLock())
            self.stop = False
            self.fault = fault
            self.state = {}
            for folder in sorted(self.jobs.iterdir()):
                if not folder.is_dir() or not JOB_PATTERN.fullmatch(folder.name):
                    continue
                row = load(folder / "state.json")
                interrupted = row["status"] == "RUNNING"
                if interrupted:
                    row["status"] = "FAILED"
                    row["error"] = "后台进程上次意外退出，可从有效阶段继续。"
                    row["ended"] = now()
                running = [step for step in row["stages"].values() if step["status"] == "RUNNING"]
                if interrupted or running:
                    for step in running:
                        step.update(status="FAILED", ended=row["ended"], error=row["error"])
                    save(folder / "state.json", row)
                self.state[row["id"]] = row
            self.thread = threading.Thread(target=self._loop, name="本地生产队列", daemon=True)
            self.thread.start()
        except BaseException:
            self.lockfile.close()
            raise

    def close(self):
        with self.condition:
            self.stop = True
            self.condition.notify_all()
        self.thread.join()
        self.lockfile.close()

    def _save(self, row):
        save(self.jobs / row["id"] / "state.json", row)
        self.condition.notify_all()

    def list(self):
        with self.condition:
            return copy.deepcopy(sorted(self.state.values(), key=lambda row: row["created"], reverse=True))

    def get(self, job_id):
        with self.condition:
            if not JOB_PATTERN.fullmatch(job_id) or job_id not in self.state:
                raise KeyError("未找到此任务。")
            return copy.deepcopy(self.state[job_id])

    def submit(self, name, data, *, settings=None, repeat=False):
        meta = check(name, data)
        settings = dict(SETTINGS if settings is None else settings)
        if (set(settings) != set(SETTINGS) or settings["version"] != SETTINGS["version"]
                or not 0.01 <= settings["linear_mm"] <= 2 or not 0.02 <= settings["angular_rad"] <= 1):
            raise ValueError("转换配置超出支持范围。")
        signatures = {key: fingerprint(key, {"settings": settings, "toolchain": self.tools}) for key in STAGES}
        key = signature([meta["sha256"], settings, self.tools, signatures])
        with self.condition:
            if not repeat:
                for row in reversed(self.state.values()):
                    if row["dedup_key"] == key and row["status"] not in RETRYABLE:
                        folder = self.jobs / row["id"]
                        source = folder / "input/input.step"
                        valid_input = source.is_file() and digest(source) == meta["sha256"]
                        valid_delivery = row["status"] != "COMPLETED" or self._valid(folder, "delivery", row["stages"]["delivery"])
                        if valid_input and valid_delivery:
                            return copy.deepcopy(row), True
            if len(self.state) >= MAX_JOBS or size_tree(self.jobs) + len(data) >= MAX_STORE:
                raise Blocked("任务存储达到上限，请清理缓存。")
            if shutil.disk_usage(self.jobs).free < 2 * 1024**3:
                raise Blocked("本机剩余磁盘空间不足 2 GiB。")
            job_id = "job-" + uuid.uuid4().hex[:20]
            pending = self.jobs / (".new-" + job_id)
            pending.mkdir()
            try:
                for name in ("input", "stages", "logs", "work"):
                    (pending / name).mkdir()
                (pending / "input/input.step").write_bytes(data)
                row = {"id": job_id, "input": meta, "dedup_key": key, "settings": settings,
                       "toolchain": self.tools, "status": "QUEUED", "created": now(), "started": None,
                       "ended": None, "current": None, "error": None, "attempts": 0,
                       "stages": {key: {"status": "QUEUED", "attempts": 0} for key in STAGES}}
                save(pending / "state.json", row)
                pending.rename(self.jobs / job_id)
            finally:
                if pending.exists():
                    shutil.rmtree(pending)
            self.state[job_id] = row
            self.condition.notify_all()
            return copy.deepcopy(row), False

    def retry(self, job_id, *, settings=None):
        with self.condition:
            current = self.get(job_id)
            if current["status"] not in RETRYABLE and current["status"] != "COMPLETED":
                raise ValueError("当前状态不能重新执行。")
            row = self.state[job_id]
            if settings is not None:
                if not 0.01 <= settings["linear_mm"] <= 2 or not 0.02 <= settings["angular_rad"] <= 1:
                    raise ValueError("转换配置超出支持范围。")
                row["settings"] = dict(settings)
            signatures = {key: fingerprint(key, {"settings": row["settings"], "toolchain": self.tools}) for key in STAGES}
            row.update(status="QUEUED", ended=None, error=None, toolchain=self.tools,
                       dedup_key=signature([row["input"]["sha256"], row["settings"], self.tools, signatures]))
            self._save(row)
            return copy.deepcopy(row)

    def cancel(self, job_id):
        with self.condition:
            current = self.get(job_id)
            row = self.state[job_id]
            if current["status"] == "QUEUED":
                row.update(status="CANCELLED", ended=now(), error="已取消排队。")
            elif current["status"] == "RUNNING":
                row["cancel_requested"] = True
            else:
                raise ValueError("当前任务已经结束。")
            self._save(row)
            return copy.deepcopy(row)

    def wait(self, job_id, timeout=1200):
        with self.condition:
            if not self.condition.wait_for(lambda: self.state[job_id]["status"] not in {"QUEUED", "RUNNING"}, timeout):
                raise TimeoutError(job_id)
            return self.get(job_id)

    def _loop(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.stop or any(row["status"] == "QUEUED" for row in self.state.values()))
                if self.stop:
                    return
                row = min((row for row in self.state.values() if row["status"] == "QUEUED"), key=lambda row: row["created"])
                row.update(status="RUNNING", started=now(), ended=None, cancel_requested=False, attempts=row["attempts"] + 1)
                self._save(row)
            try:
                self._produce(row)
            except Exception as error:
                folder = self.jobs / row["id"]
                try:
                    (folder / "logs/队列异常.log").write_text(traceback.format_exc(), encoding="utf-8")
                except OSError:
                    pass  # 状态文件仍记录失败原因。
                with self.condition:
                    ended = now()
                    message = f"任务持久化或调度异常。{error}"
                    for step in row["stages"].values():
                        if step["status"] == "RUNNING":
                            step.update(status="FAILED", ended=ended, error=message)
                    row.update(status="FAILED", ended=ended, error=message)
                    self._save(row)

    @staticmethod
    def _valid(folder, key, step):
        path = folder / "stages" / key
        return step["status"] == "PASSED" and path.is_dir() and inventory(path) == step.get("outputs")

    def _produce(self, row):
        folder = self.jobs / row["id"]
        stages = row["stages"]

        def cancelled():
            with self.condition:
                return row.get("cancel_requested", False) or self.stop

        invalidated = set()
        for key in STAGES:
            deps = {dep: stages[dep].get("outputs") for dep in DEPENDENCIES[key]}
            input_path = folder / "input/input.step"
            inputs = {"config": fingerprint(key, row), "dependencies": deps}
            if key == "receive":
                inputs["input_sha256"] = digest(input_path) if input_path.is_file() else None
                inputs["expected_sha256"] = row["input"]["sha256"]
            token = signature(inputs)
            step = stages[key]
            if cancelled():
                with self.condition:
                    row.update(status="CANCELLED", ended=now(), error="任务已取消。")
                    self._save(row)
                return
            if (not invalidated.intersection(DEPENDENCIES[key])
                    and step.get("signature") == token and self._valid(folder, key, step)):
                continue
            invalidated.add(key)
            with self.condition:
                # 下游旧结果保留为可识别的历史缓存，直到对应阶段重新提交。
                for pending in STAGES:
                    if pending != key and key in self._ancestors(pending) and stages[pending]["status"] == "PASSED":
                        stages[pending]["status"] = "QUEUED"
                attempt = step["attempts"] + 1
                log = folder / "logs" / f"{key}-{attempt:03}.log"
                step.clear()
                step.update(status="RUNNING", started=now(), attempts=attempt, signature=token, inputs=inputs,
                            log=log.name, resources=[])
                row["current"] = key
                self._save(row)
            started = time.monotonic()
            work = folder / "work" / key
            published = folder / "stages" / key
            result = "PASSED"
            error_message = None
            cleanup_error = None
            try:
                self._remove(work, folder / "work")
                work.mkdir()
                log.write_text(f"{now()} {STAGES[key]} 开始。\n", encoding="utf-8")
                if size_tree(self.jobs) > MAX_STORE or shutil.disk_usage(folder).free < 2 * 1024**3:
                    raise Blocked("磁盘空间不足或达到任务存储上限。")
                if self.fault:
                    self.fault(row["id"], key, work)
                execute(key, folder, work, row,
                        lambda cmd, **kwargs: run(cmd, work, log, cancelled, step["resources"], **kwargs))
                self._remove(work / ".temp", work)
                if size_tree(work) > MAX_STAGE:
                    raise ValueError("阶段产物超过 512 MiB。")
                outputs = inventory(work)
                if not outputs:
                    raise ValueError("阶段没有生成可核验的产物。")
                with self.condition:
                    if cancelled():
                        raise Cancelled("任务已取消。")
                    self._remove(published, folder / "stages")
                    work.rename(published)
                    step["outputs"] = outputs
            except Exception as error:
                result = "CANCELLED" if isinstance(error, Cancelled) else "BLOCKED" if isinstance(error, Blocked) else "FAILED"
                error_message = str(error)
                if key == "audit" and (work / "audit.json").is_file():
                    shutil.copyfile(work / "audit.json", folder / "logs" / f"audit-{attempt:03}-诊断.json")
                with log.open("a", encoding="utf-8") as stream:
                    stream.write(traceback.format_exc())
            finally:
                try:
                    self._remove(work, folder / "work")
                except (OSError, ValueError) as error:
                    cleanup_error = f"阶段临时目录清理失败，重试或清理缓存时可再次处理。{error}"
                    if result == "PASSED":
                        result = "FAILED"
                    error_message = f"{error_message}\n{cleanup_error}" if error_message else cleanup_error
                    try:
                        with log.open("a", encoding="utf-8") as stream:
                            stream.write(f"{now()} {cleanup_error}\n")
                    except OSError:
                        pass  # 清理原因也记录在任务和阶段状态中。
                with self.condition:
                    ended = now()
                    step.update(status=result, ended=ended, seconds=round(time.monotonic() - started, 3), error=error_message)
                    if cleanup_error:
                        step["cleanup_error"] = cleanup_error
                    if result != "PASSED":
                        row.update(status=result, ended=ended, error=error_message)
                    if key == "delivery" and result == "PASSED":
                        row.update(status="COMPLETED", ended=ended)
                    self._save(row)
            if result != "PASSED":
                return
        with self.condition:
            if row["status"] != "COMPLETED":
                row.update(status="COMPLETED", ended=now(), current="delivery")
                self._save(row)

    @staticmethod
    def _ancestors(key):
        parents = set(DEPENDENCIES[key])
        for parent in DEPENDENCIES[key]:
            parents.update(Engine._ancestors(parent))
        return parents

    @staticmethod
    def _remove(path, root):
        if path.exists():
            actual = path.resolve()
            if actual == root.resolve() or not actual.is_relative_to(root.resolve()):
                raise ValueError("临时目录超出生产范围。")
            for attempt in range(4):
                try:
                    shutil.rmtree(actual)
                    return
                except PermissionError as error:
                    if error.winerror not in {5, 32, 33} or attempt == 3:
                        raise
                    time.sleep(0.1 * (attempt + 1))

    def clean(self):
        removed = 0
        with self.condition:
            if any(row["status"] in ("QUEUED", "RUNNING") for row in self.state.values()):
                raise ValueError("清理前请等待队列结束。")
            for row in self.state.values():
                folder = self.jobs / row["id"]
                work = folder / "work"
                removed += size_tree(work)
                self._remove(work, folder)
                work.mkdir()
                if row["status"] != "COMPLETED":
                    continue
                for name in ("geometry", "blender", "export", "viewer", "browser"):
                    path = folder / "stages" / name
                    removed += size_tree(path)
                    self._remove(path, folder / "stages")
                row["cache_cleaned"] = now()
                self._save(row)
            for folder in self.jobs.glob(".new-job-*"):
                removed += size_tree(folder)
                self._remove(folder, self.jobs)
        return removed
