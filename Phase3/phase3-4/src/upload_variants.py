"""On-demand local review films. No variant changes the upload receipt or default movie."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import queue
import re
import json
from hashlib import sha256
import secrets
import threading
import time

from config import Blocked, digest, load, now, save

UPLOAD_ID = r"upload-[0-9a-f]{16}"
SPECS = {"unified": ("全面展示", 36), "turntable": ("360° 环绕", 8), "exploded": ("几何展开与复原", 15),
         "showcase": ("多角度展示", 20)}
DISPLAY_PLANS = {"unified": ("unified",), "standard": ("showcase",), "complete": ("exploded", "turntable", "showcase")}
AUTO_RESTART_ATTEMPTS = 2
ERRORS = (OSError, ValueError, TypeError, KeyError)


class RenderBusy(Blocked):
    """The shared GPU remained busy; retry the automatic plan at most once."""


def save_retry(path, value):
    # Windows readers can briefly hold the destination while its atomic replace runs.
    for _ in range(5):
        try:
            return save(path, value)
        except PermissionError:
            time.sleep(.02)
    return save(path, value)


def confined(base, *parts):
    base = base.resolve()
    path = base.joinpath(*parts).resolve()
    if path == base or not path.is_relative_to(base):
        raise ValueError("路径不在任务目录内。")
    return path


def renderable(manifest):
    nodes = manifest["nodes"]
    rows = [n for n in nodes if n.get("mesh_id") and n.get("solid_id")
            and n.get("id") and type(n.get("glb_mesh_index")) is int and n["glb_mesh_index"] >= 0]
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("实体实例编号不唯一。")
    assembly = (any(n.get("kind") == "assembly" for n in nodes)
                and bool(manifest.get("step_occurrence_count")))
    return len(rows), assembly


@lru_cache(maxsize=48)
def _digest(path, device, inode, size, modified, changed):
    return digest(path)


def _fingerprint(path):
    st = path.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


@lru_cache(maxsize=64)
def _parsed_artifact(path, expected, fingerprint, kind):
    """Cache only immutable facts parsed from these exact, verified bytes."""
    payload = path.read_bytes()
    if not payload or sha256(payload).hexdigest() != expected:
        raise ValueError("文件校验不通过。")
    obj = json.loads(payload.decode("utf-8-sig"))
    if kind == "manifest":
        return obj["input_sha256"], *renderable(obj)
    return obj["status"]


def verified_artifact_summary(path, expected, kind):
    fingerprint = _fingerprint(path)
    value = _parsed_artifact(path, expected, fingerprint, kind)
    if _fingerprint(path) != fingerprint:
        raise ValueError("校验时文件已变更。")
    return value


def matches(path, expected):
    fingerprint = _fingerprint(path)
    return (fingerprint[2] > 0 and _digest(path, *fingerprint) == expected
            and _fingerprint(path) == fingerprint)


@dataclass(frozen=True)
class Variant:
    job: str
    template: str
    attempt: str


class Variants:
    def __init__(self, work, jobs, render):
        self.work = work.resolve()
        self.jobs = jobs
        self.render = render
        self.lock = threading.RLock()
        self.live = set()  # Only entries owned by this worker survive as QUEUED/RUNNING.

    def paths(self, job):
        if not re.fullmatch(UPLOAD_ID, job):
            raise ValueError("任务编号不合法。")
        return confined(confined(self.work, "upload"), job), confined(confined(self.work, "cad"), job)

    def record_path(self, job, template):
        if template not in SPECS:
            raise ValueError("未知模板。")
        folder, _ = self.paths(job)
        return confined(folder, "video-variants", template + ".json")

    def eligibility(self, job, *, require_viewer=True):
        folder, cad = self.paths(job)
        receipt = load(confined(folder, "receipt.json"))
        if receipt.get("id") != job:
            raise ValueError("任务与上传记录不匹配。")
        try:
            from iva14_cad_adoption import effective
            rt=getattr(self,'runtime14',None)
            recovered=receipt.get("viewer")=="FAIL" and receipt.get("display_mode")=="unified" and effective(rt.store if rt else None,job,"unified")
            if receipt.get("local_processing") is not True or (require_viewer and receipt.get("viewer") != "PASS" and not recovered):
                raise ValueError()
            state = load(confined(cad, "state.json"))
            row = state["artifacts"]["manifest"]
            path = confined(cad, row["path"])
            qa_row = state["artifacts"]["glb_qa"]
            qa_path = confined(cad, qa_row["path"])
            if ((state.get("status") != "PASS" and not recovered) or state["input_sha256"] != receipt["input_sha256"]
                    or verified_artifact_summary(qa_path, qa_row["sha256"], "qa") != "PASS"):
                raise ValueError()
            manifest_source, count, assembly = verified_artifact_summary(path, row["sha256"], "manifest")
            if manifest_source != receipt["input_sha256"]:
                raise ValueError()
        except ERRORS:
            count, assembly = 0, False
        return receipt, count, assembly

    @staticmethod
    def valid_attempt(job, template, attempt):
        return isinstance(attempt, str) and re.fullmatch(
            re.escape(job + "-" + template + "-") + "[0-9a-f]{12}", attempt) is not None

    def media(self, job, template, attempt, source, *, recovering=False):
        if not self.valid_attempt(job, template, attempt):
            return None
        from iva14_cad_adoption import JOB as reconciled_owner,effective
        if job==reconciled_owner:
            rt=getattr(self,'runtime14',None)
            if not effective(rt.store if rt else None,job,template,attempt=attempt):return None
        try:
            base = confined(confined(self.work, "jobs"), attempt)
            state = load(confined(base, "state.json"))
            cfg, qa = state["config"], state["media_qa"]
            _, cad = self.paths(job)
            current = load(confined(cad, "state.json"))["artifacts"]
            bindings = {"scene_manifest_sha256": "manifest", "glb_sha256": "glb",
                        "blend_sha256": "blend", "glb_qa_sha256": "glb_qa"}
            path = confined(base, state["candidate"])
            finalized = (state["status"] == "PASS" or
                         (recovering and state["status"] == "RUNNING" and state.get("publish_pending") is True))
            if template=="unified":
                from showcase_structure import verified_duration
                if cfg.get("viewer_layout") is not None:
                    actual_qa=confined(path.parent,"media-qa.json")
                    if actual_qa.stat().st_size>2*1024*1024 or load(actual_qa)!=qa:return None
                manifest=confined(cad,current["manifest"]["path"])
                if (state.get("quality_class")!="PRODUCTION_SHOWCASE" or (qa.get("width"),qa.get("height"),qa.get("fps"))!=(1920,1080,30)
                    or not matches(manifest,current["manifest"]["sha256"]) or not verified_duration(cfg,qa,load(manifest))):return None
            if (state["job"] == attempt and finalized and qa["status"] == "PASS"
                    and cfg["template"] == template and cfg["product_id"] == job
                    and cfg["input_sha256"] == source and qa.get("full_decode") is True
                    and all(cfg[field] == current[key]["sha256"] for field, key in bindings.items())
                    and path.suffix.lower() == ".mp4" and not path.name.lower().endswith(".part.mp4")
                    and matches(path, qa["video_sha256"])):
                return path
        except ERRORS:
            pass
        return None

    def _archive(self, job, template, record):
        attempt = record.get("attempt")
        if not self.valid_attempt(job, template, attempt):
            return
        folder, _ = self.paths(job)
        history = confined(folder, "video-variants", "attempts")
        history.mkdir(exist_ok=True)
        save_retry(confined(history, attempt + ".json"), record)

    def _recover_job_state(self, job, template, attempt, source, *, active_record):
        base = confined(confined(self.work, "jobs"), attempt)
        state_path = confined(base, "state.json")
        try:
            state = load(state_path)
        except FileNotFoundError:
            return False, "never_started"
        except ERRORS:
            return False, "unreadable_job_state"
        if not isinstance(state, dict) or state.get("job") != attempt:
            return False, "mismatched_job_id"
        status = state.get("status")
        ok = bool(self.media(job, template, attempt, source, recovering=active_record))
        if ok and status == "RUNNING":  # renamed and completely verified before the crash
            save_retry(state_path, {**state, "status": "PASS", "publish_pending": False,
                                   "ended": now(), "recovery": "verified_final_media"})
        elif status in {"QUEUED", "RUNNING"}:
            stages = state.get("stages")
            if isinstance(stages, dict):
                for value in stages.values():
                    if isinstance(value, dict) and value.get("status") in {"RUNNING", "QUEUED"}:
                        value.update(status="FAIL", ended=now(), reason="controller_interrupted")
            save_retry(state_path, {**state, "status": "FAIL", "publish_pending": False,
                                   "ended": now(), "reason": "controller_interrupted"})
        return ok, "verified_final_media" if ok else (
            "render_blocked" if status == "BLOCKED" else
            "interrupted" if status in {"QUEUED", "RUNNING"} or state.get("reason") == "controller_interrupted"
            else "no_verified_final_media")

    def recover_interrupted(self):
        """Close stale durable attempts at exclusive startup, before workers.

        Manual requests become explicitly retryable failures, rather than
        invisibly enqueuing extra compute or leaving zombie jobs. Automatic
        plans are bounded by the durable automatic_count on each variant.
        """
        recovered = []
        with self.lock:
            if self.live:
                raise RuntimeError("Video startup recovery cannot run with live attempts.")
            uploads = confined(self.work, "upload")
            for folder in sorted(uploads.glob("upload-*")):
                job = folder.name
                if not re.fullmatch(UPLOAD_ID, job):
                    continue
                try:
                    receipt = load(confined(self.paths(job)[0], "receipt.json"))
                    if receipt["id"] != job:
                        continue
                    source = receipt["input_sha256"]
                except ERRORS:
                    continue
                for template in SPECS:
                    path = self.record_path(job, template)
                    try:
                        record = load(path)
                        attempt, status = record["attempt"], record["status"]
                    except ERRORS:
                        continue
                    if not self.valid_attempt(job, template, attempt) or status not in {"QUEUED", "RUNNING", "PASS"}:
                        continue
                    ok, reason = self._recover_job_state(job, template, attempt, source,
                                                          active_record=status in {"QUEUED", "RUNNING"})
                    if status == "PASS" and ok:
                        continue
                    count = record.get("automatic_count", 0)
                    restart = (not ok and type(count) is int and 0 < count < AUTO_RESTART_ATTEMPTS
                               and reason in {"interrupted", "never_started"}
                               and not receipt.get("done") and receipt.get("viewer") == "PASS"
                               and template in DISPLAY_PLANS.get(receipt.get("display_mode"), ()))
                    closed = {**record, "status": "PASS" if ok else "BLOCKED" if reason == "render_blocked" else "FAIL",
                              "ended": now(), "recovery": reason, "retry_automatic": restart}
                    self._archive(job, template, closed)
                    save_retry(path, closed)
                    recovered.append({"job": job, "template": template, **closed})
        return recovered

    def describe(self, job, *, only=None):
        """Only queue summaries select one template; results and actions keep the full plan."""
        with self.lock:
            receipt, count, assembly = self.eligibility(job)
            plan = DISPLAY_PLANS.get(receipt.get("display_mode"), ())
            auto_pending = bool(plan and not receipt.get("done"))
            variants = []
            for template, (label, _) in SPECS.items():
                if (receipt.get("display_mode")=="unified") != (template=="unified"):
                    continue
                if only is not None and template != only:
                    continue
                enabled = count > 0 and (template != "exploded" or count >= 2)
                reason = None
                if not count:
                    reason = "等待通过 CAD 质检且含可渲染实体的模型。"
                elif template == "exploded":
                    if count < 2:
                        reason = "只有一个可渲染实体，无法展开。"
                    else:
                        label = "装配结构展开与复原" if assembly else label
                        reason = (f"按源装配结构展示 {count} 个实体；不代表实际拆装顺序。" if assembly else
                                  f"按 {count} 个几何实体作示意展开；未确认原厂装配关系。")
                scheduled = enabled and auto_pending and template in plan
                status, url = ("QUEUED" if scheduled else "IDLE" if enabled else "BLOCKED"), None
                record_path = self.record_path(job, template)
                if enabled and record_path.is_file():
                    try:
                        rec = load(record_path)
                        status, attempt = rec["status"], rec["attempt"]
                        if status not in {"QUEUED", "RUNNING", "PASS", "FAIL", "BLOCKED"}:
                            raise ValueError()
                        if status == "PASS" or (status in {"QUEUED", "RUNNING"} and attempt not in self.live):
                            if self.media(job, template, attempt, receipt["input_sha256"]):
                                job_state=load(confined(confined(self.work,"jobs"),attempt)/"state.json")
                                if job_state.get("quality_class")=="INTERNAL_SMOKE" or job_state.get("config",{}).get("seconds")==1:
                                    status,reason="PASS","内部烟测，不属于可播放的正式产品影片。"
                                    variants.append(dict(template=template,label="内部功能检查",enabled=False,reason=reason,status=status,video_url=None))
                                    continue
                                status, url = "PASS", f"/tasks/{job}/video-variants/{template}.mp4"
                            elif (status != "PASS" and scheduled
                                  and rec.get("automatic_count", 0) < AUTO_RESTART_ATTEMPTS):
                                status = "QUEUED"
                            else:
                                status, reason = "FAIL", "上次处理未完成或成片未通过校验，可重试。"
                        elif status == "FAIL" and scheduled and rec.get("retry_automatic") is True:
                            status = "QUEUED"
                        elif status in {"FAIL", "BLOCKED"}:
                            reason = "本次渲染未完成，可重试；原有影片未改动。"
                    except ERRORS:
                        status, reason = "FAIL", "模板记录不可用，可重试。"
                variants.append(dict(template=template, label=label, enabled=enabled,
                                     reason=reason, status=status, video_url=url))
            return {"variants": variants, **({"auto_pending": auto_pending} if plan else {})}

    def reserve(self, job, template, automatic_count=0, enqueue=False, *, hint=None):
        # Caller holds lock. An uncommitted queue entry is ignored by process().
        path = self.record_path(job, template)
        path.parent.mkdir(exist_ok=True)
        if hint is not None and (not re.fullmatch(re.escape(job+"-"+template+"-")+r"[0-9a-f]{12}",hint)
                or (self.work/"jobs"/hint).exists() or hint in self.live):
            raise ValueError("invalid or previously consumed candidate attempt")
        item = Variant(job, template, hint or job + "-" + template + "-" + secrets.token_hex(6))
        if enqueue:
            self.jobs.put_nowait(item)
        if path.is_file():
            try:
                previous = load(path)
            except (OSError, ValueError):
                previous = None  # unusable pointer; prior attempt output directories remain intact
            if isinstance(previous, dict):
                self._archive(job, template, previous)
        record = {"status": "QUEUED", "attempt": item.attempt, "created": now()}
        if automatic_count:
            record["automatic_count"] = automatic_count
        save_retry(path, record)
        self.live.add(item.attempt)
        return item

    def next_automatic(self, job, *, preview=False,hint=None):
        """Claim one planned render without enqueuing it in the interactive queue."""
        with self.lock:
            state, _, _ = self.eligibility(job)
            if state.get("done") or state.get("viewer") != "PASS":
                return None
            rows = {row["template"]: row for row in self.describe(job)["variants"]}
            for template in DISPLAY_PLANS.get(state.get("display_mode"), ()):
                if rows[template]["status"] != "QUEUED":
                    continue
                path = self.record_path(job, template)
                record = load(path) if path.is_file() else {}
                if record.get("attempt") in self.live:
                    return None
                if preview:return template
                if hint is not None and not hint.startswith(job+"-"+template+"-"):return None
                return self.reserve(job, template, automatic_count=record.get("automatic_count", 0) + 1,hint=hint)
            return None

    def submit(self, job, template):
        with self.lock:
            snapshot = self.describe(job)
            row = next((r for r in snapshot["variants"] if r["template"] == template), None)
            if row is None: return {**snapshot,"message":"此任务不提供该影片类型。"},409
            if not row["enabled"]:
                return {**snapshot, "message": row["reason"]}, 409
            if row["status"] in {"QUEUED", "RUNNING", "PASS"}:
                return snapshot, 200
            try:
                from iva14_cad_adoption import JOB,video_attempt,effective
                if job==JOB:
                    rt=getattr(self,'runtime14',None)
                    if not rt or not effective(rt.store,job,template):return snapshot,409
                    hint=video_attempt(rt.scope);path=self.record_path(job,template)
                    if path.exists() or (self.work/"jobs"/hint).exists() or rt.store.read("attempt",(job,hint)):
                        return snapshot,409
                    self.reserve(job,template,enqueue=True,hint=hint)
                else:self.reserve(job, template, enqueue=True)
            except queue.Full:
                return {**snapshot, "message": "等待队列已满，请稍后重试。"}, 503
            return self.describe(job), 202

    def process(self, item):
        from iva14_5in_versions import binds,pending
        path = pending(self.work) if binds(item.job,item.attempt) else self.record_path(item.job, item.template)
        record = None
        try:
            with self.lock:
                if item.attempt not in self.live:
                    return
                queued = load(path)
                if queued.get("attempt") != item.attempt:
                    return None
                record = {**queued, "status": "RUNNING", "started": now()}
                save_retry(path, record)
            state, count, _ = self.eligibility(item.job)
            if count < (2 if item.template == "exploded" else 1):
                raise Blocked("CAD 资料不满足此模板。")
            _, cad = self.paths(item.job)
            result = self.render(cad, load(cad / "state.json"), item.job, item.template, item.attempt)
            record["status"] = "PASS" if self.media(item.job, item.template, item.attempt, state["input_sha256"]) else (
                "BLOCKED" if result.get("status") == "BLOCKED" else "FAIL")
        except RenderBusy:
            if record is not None:
                record["status"] = ("QUEUED" if 0 < record.get("automatic_count", 0) < AUTO_RESTART_ATTEMPTS
                                    else "BLOCKED")
        except Blocked:
            if record is not None:
                record["status"] = "BLOCKED"
        except Exception:
            if record is not None:
                record["status"] = "FAIL"
        finally:
            with self.lock:
                if item.attempt in self.live:
                    try:
                        if record is not None:
                            record["ended"] = now()
                            self._archive(item.job, item.template, record)
                            save_retry(path, record)
                    finally:
                        self.live.discard(item.attempt)
        return record["status"] if record is not None else None

    def verified_smoke(self, job, template):
        """Management process only; no HTTP route or public UI. Keep a fully verified proof playable off-line."""
        with self.lock:
            try:
                active=getattr(self,'runtime14',None)
                receipt,_,_=self.eligibility(job)
                rec=load(self.record_path(job,template));a=rec['attempt']
                if active is None or not self.valid_attempt(job,template,a) or rec['status']!='PASS' or not active.public_allowed(job,a):return None
                st=load(confined(confined(self.work,'jobs'),a)/'state.json')
                if st['config'].get('seconds')!=1 or st['media_qa'].get('frames')!=30 or (st['media_qa'].get('width'),st['media_qa'].get('height'))!=(320,180):return None
                return self.media(job,template,a,receipt['input_sha256'])
            except ERRORS:return None

    def video(self, job, template):
        from iva14_5in_versions import OWNER,view
        if job==OWNER and template=='unified' and getattr(self,'runtime14',None):
            from showcase_history import FAILURES
            try:return view(self)[1]
            except FAILURES:return None
        with self.lock:
            import iva14_cad_adoption as recovered
            if job==recovered.JOB:
                from iva14_reconciled_publication import published_only
                return published_only(self,job,template,contract=recovered)
            row = next((r for r in self.describe(job)["variants"] if r["template"] == template), None)
            if row is None:return None
            if row["video_url"]:
                # Smoke remains accessible to internal proof machinery (media), never to the default public player.
                rec=load(self.record_path(job,template))
                st=load(confined(confined(self.work,"jobs"),rec["attempt"])/"state.json")
                if st.get("quality_class")=="INTERNAL_SMOKE" or st.get("config",{}).get("seconds")==1:return None
                folder, _ = self.paths(job)
                attempt=load(self.record_path(job, template))["attempt"]
                active14=getattr(self,'runtime14',None)
                if active14 and not active14.public_allowed(job,attempt):
                    return None
                source=load(confined(folder,"receipt.json"))["input_sha256"]
                if template=="unified" and (st.get("config",{}).get("showcase_plan") is not None or st["config"].get("seconds",0)<35):
                    from showcase_history import native_target,FAILURES
                    try:
                        # Short/adaptive public movies never use the legacy SHADOW exemption.
                        key,path=native_target(self,job,attempt,source,st["media_qa"]["video_sha256"])
                        return path
                    except FAILURES:return None
                return self.media(job,template,attempt,source)
