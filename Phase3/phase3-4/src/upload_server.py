"""独立回环工作台，一次 STEP 上传生成查看器与产品展示审核片。"""

import argparse
import json
import logging
import os
from math import hypot, isfinite
import queue
import re
import secrets
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Event, RLock, Thread
from contextlib import contextmanager
from urllib.parse import parse_qs, unquote, urlsplit

from cad_batch import convert
from video_job import WORK, digest, load, render_lock, run_job
from config import Blocked, MAX_INPUT, now
from inputs import check
from process_limits import guard_volume
from upload_variants import DISPLAY_PLANS, SPECS, RenderBusy, Variants, confined, matches, save_retry

from worker_scheduler import Journal, controller_lock
from resource_guard import Monitor, AdmissionPaused, owned_footprint, DEFAULT as RESOURCE_DEFAULT, policy
from production_gate_adapter import (ActiveLease, ProductionGate, ProductionRuntime, RamLimits,
                                     StagePressureHold, WorkerGateRequired, active_stage_gate,
                                     production_profile_required, verify_isolated_runtime, verify_production_runtime)
from dual_disk_budget import Admission, Bytes, GIB, Lane
from project_history import History, classify
from iva14_facts import FactError
from iva14_cleanup_native import Hold as NativeHistoryHold

ROOT = Path(__file__).resolve().parent
VIEWER_BUILD = ROOT / "viewer" / "dist"
B2_ROUTE = "/examples/bv02-b2/"
RESULTS_BUILD = ROOT.parent / "work/results-view"
RESULTS_HTML = RESULTS_BUILD / "b2-demo/index.html"
SINGLE_GUIDE = ROOT / "viewer/b2-demo/single-solid.json"
B2_GUIDE = ROOT / "viewer/b2-demo/b2-guide.json"
B2_ASSETS = ROOT.parents[2] / "BV-02/phase2/phase2-5-web/phase2-5.5/app/public"
B2_FILES = frozenset({
    "models/bv02-b2.glb", "models/bv02-b2-section.glb",
    "products/concept-b2-part-mapping.json", "products/concept-b2-explosion.json",
    "products/concept-b2-motion.json", "products/concept-b2-section.json",
    "videos/b2-operation.mp4", "captions/b2-operation.vtt",
})
UPLOAD = WORK / "upload"
ACTIVE_CAD_STAGES = {}
ID = r"upload-[a-f0-9]{16}"
LABELS = {"QUEUED": "等待中", "RUNNING": "生成中", "RETRYING": "重试中", "PASS": "已生成",
          "BLOCKED": "无法生成", "FAIL": "生成失败", "PARTIAL":"部分成果",
          "REJECTED":"已拒绝","CANCELLED":"已取消","CANCELED":"已取消"}
CAD_STAGE_LABELS = {"receive": "读取 STEP", "audit": "核对源文件", "geometry": "提取几何实体",
                    "blender": "生成三维场景", "export": "导出 GLB", "qa": "检查 GLB"}
QA_CHECK_LABELS = {"glb_binary_and_accessors": "GLB 二进制与访问器", "hierarchy_and_source_ids": "层级与来源编号",
                   "triangles_and_materials": "三角面与材质", "local_and_world_transforms": "局部与全局变换",
                   "normal_direction": "表面法线方向", "per_solid_bounds": "逐实体包围盒"}
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".glb": "model/gltf-binary", ".mp4": "video/mp4",
        ".json": "application/json; charset=utf-8", ".vtt": "text/vtt; charset=utf-8"}


def receipt(job):
    return UPLOAD / job / "receipt.json"


def update(job, state, **changes):
    state.update(changes)
    save_retry(receipt(job), state)


def upload_receipts():
    for folder in UPLOAD.iterdir():
        if re.fullmatch(ID, folder.name):
            try:
                state = load(receipt(folder.name))
                if state.get("id") == folder.name:
                    yield state
            except (FileNotFoundError, ValueError, AttributeError):
                continue


def primary_template(state):
    return "unified" if state.get("display_mode")=="unified" else "showcase"

def current_video(state, variants):
    if state.get("display_mode") not in DISPLAY_PLANS:
        return state["video"], f"/tasks/{state['id']}/video.mp4" if state["video"] == "PASS" else None
    if state["viewer"] != "PASS":
        return state["video"], None
    row = variants.describe(state["id"], only=primary_template(state))["variants"][0]
    return (row["status"] if row["status"] != "IDLE" else state["video"]), row["video_url"]


def legacy_video_file(state):
    """Verify a historical default independently of the new Standard film's state."""
    job = state.get("id")
    opted_in = state.get("legacy_video_preserved") is True and state.get("display_mode") in DISPLAY_PLANS
    if not isinstance(job, str) or not re.fullmatch(ID, job) or not (
            opted_in or ("display_mode" not in state and state.get("video") == "PASS")):
        return None
    try:
        base = confined(confined(WORK, "jobs"), job)
        video = load(confined(base, "state.json"))
        cfg, qa = video["config"], video["media_qa"]
        path = confined(base, video["candidate"])
        if (video["job"] == cfg["product_id"] == job and cfg["template"] == "showcase"
                and cfg["input_sha256"] == state["input_sha256"] and video["status"] == qa["status"] == "PASS"
                and qa.get("full_decode") is True and path.suffix.lower() == ".mp4"
                and matches(path, qa["video_sha256"])):
            return path, qa["video_sha256"]
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def configured_result(state):
    if state["viewer"] != "PASS":
        return None
    try:
        guide = load(SINGLE_GUIDE)
    except (OSError, ValueError):
        return None
    source = state.get("input_sha256")
    if (source and isinstance(guide, dict) and guide.get("schemaVersion") == 1
            and guide.get("taskId") == state["id"] and guide.get("inputSha256") == source):
        return guide
    return None


def cad_status(state):
    """读取转换器已有记录，供工作台展示阶段和检查结果。"""
    labels = (dict(CAD_STAGE_LABELS, receive="读取已核验的 B2 设计 GLB", audit="核对原始模型", geometry="核验模型几何") if state.get("source_kind")=="AUTHORED_CATALOG_GLB" else CAD_STAGE_LABELS)
    if state["viewer"] == "QUEUED":
        return {"stages": {}, "checks": []}
    if state["viewer"] == "RUNNING":
        active = ACTIVE_CAD_STAGES.get(state["id"], {})
        return {"stages": {name: {"label": labels[name], "state": status}
                           for name, status in active.items()}, "checks": []}
    cad = WORK / "cad" / state["id"]
    try:
        report = load(cad / "state.json")
    except (OSError, ValueError):
        report = {}
    recorded = report.get("stages", {})
    stages = {name: {"state": recorded[name]["status"], "label": label}
              for name, label in labels.items() if name in recorded}
    failure = next((entry for entry in recorded.values() if entry.get("status") in {"FAIL", "BLOCKED"}), {})
    reason = failure.get("reason") or report.get("reason")
    checks = []
    if stages.get("qa", {}).get("state") in {"PASS", "FAIL", "BLOCKED"}:
        try:
            qa = load(cad / "qa/glb-qa.json")
            checked = qa.get("checks", {})
            checks = [{"label": label, "state": checked[name]} for name, label in QA_CHECK_LABELS.items()
                      if checked.get(name) in {"PASS", "FAIL", "BLOCKED"}]
            bounds = qa.get("bounds", {}).get("status")
            if bounds in {"PASS", "FAIL", "BLOCKED"}:
                checks.append({"label": "整体包围盒", "state": bounds})
        except (OSError, ValueError, KeyError, TypeError):
            pass
    details = {"stages": stages, "checks": checks, "reason": reason}
    if report.get("publish_authorized") is False:
        details["publish_authorized"]=False
    for key,value in (("failure_code", failure.get("failure_code") or report.get("failure_code")),
                      ("assembly_compatibility", report.get("assembly_compatibility"))):
        if isinstance(value, str):
            details[key] = value
    return details


def task_summary(state, variants):
    video, url = current_video(state, variants)
    extra = {"video_url": url} if "display_mode" in state else {}
    if extra and video == "PASS":
        extra["message"] = None
    elif extra and state.get("viewer") == "PASS" and "video_message" in state:
        extra["message"] = state["video_message"]
    return {**state, "video": video, **extra,
            "viewer_label": LABELS[state["viewer"]], "video_label": LABELS[video],
            "results_view": RESULTS_HTML.is_file(), "cad": cad_status(state)}


def make_video(cad, state, job, template="showcase", attempt=None):
    artifacts = state["artifacts"]
    config = {"product_id": job, "product_revision": 1, "template": template,
              "template_version": "1.0", "seconds": SPECS[template][1],
              "title": SPECS[template][0] if attempt else "产品外观",
              "authorization_id": (f"已验证B2资产-{job}" if state.get("source_kind")=="AUTHORED_CATALOG_GLB" else f"本机上传-{job}"), "input_sha256": state["input_sha256"],
              "scene_manifest_sha256": artifacts["manifest"]["sha256"],
              "blend_sha256": artifacts["blend"]["sha256"], "glb_sha256": artifacts["glb"]["sha256"],
              "glb_qa_sha256": artifacts["glb_qa"]["sha256"]}
    if template=="unified":
        from showcase_parity import create_plan
        verified=confined(cad,artifacts["manifest"]["path"])
        if not matches(verified,artifacts["manifest"]["sha256"]): raise Blocked("结构清单已变更。")
        plan,layout=create_plan(verified,confined(cad,artifacts["glb"]["path"]),config["glb_sha256"],config["scene_manifest_sha256"]);config.update(seconds=plan["seconds"],showcase_plan=plan)
        if layout is not None: config["viewer_layout"]=layout
    for _ in range(120):
        try:
            with render_lock():
                from iva14_runtime import tiny,life
                profile="1080" if template=="unified" else "720"
                if tiny(job):config["seconds"]=1
                if life() is not None:return run_job(cad,config,profile,attempt,local_upload=True,iva14_lifecycle=life())
                return run_job(cad, config, profile, attempt or job, local_upload=True)
        except OSError as error:
            if error.errno != 13:
                raise
            time.sleep(1)
    raise RenderBusy("视频执行器正在忙，请稍后重试。")


class UploadScheduler:
    """One CAD thread, one film thread, durable receipts, separate admissions."""

    MAX_CAD_PENDING = 8   # includes the active CAD, never includes film-only backlog
    MAX_CAD_STARTS = 2    # one automatic restart per submitted/retried CAD cycle
    MAX_MANUAL_RETRIES = 1

    def __init__(self, variants, *, cad_only=False, resources=None,
                 dual_gate=None, dual_owner=None, test_forecasts=None, production=None):
        self.variants = variants
        self.video_jobs = variants.jobs
        self.cad_only = cad_only
        self.cad_jobs = queue.Queue()  # CAD capacity enforced against pending ids, including active
        self.cad_pending = set()
        self.films = {}  # Ordered set; rebuilt solely from persisted receipts on boot.
        self.lock = RLock()
        self.wake_video = Event()
        self.stop = Event()
        self.journal = Journal(WORK / "queue-events.jsonl")
        self.dual_gate, self.dual_owner = dual_gate, dual_owner
        self.production = production
        self.runtime14 = None
        self.autonomy12 = None
        self.production_threads = {}
        self.memory_telemetry = None
        if production is not None and (dual_gate is None or cad_only or test_forecasts is not None):
            raise WorkerGateRequired("Production requires the pinned full-lane resource configuration")
        if dual_gate is not None and dual_owner is None:
            raise WorkerGateRequired("No controller owner for selected dual-volume work")
        if test_forecasts is not None and dual_gate is None:
            raise ValueError("Test forecasts require an explicitly constructed injected gate")
        self.forecasts = test_forecasts if test_forecasts is not None else {
            "cad": Bytes(d=24*GIB), "video": Bytes(d=24*GIB)}
        self._resource_notes = {}
        self._resource_note_lock = RLock()
        if dual_gate is not None:
            self.resources = self.heavy_slots = None
        else:
            self.resources = resources if resources is not None else Monitor(
                WORK, emit=lambda state: self.journal.write("resource", "pressure_change", **state))
            self.heavy_slots = BoundedSemaphore(self.resources.cfg["max_active_heavy"])

    def _note_gate_hold(self,lane,job,reason):
        key=(lane,job)
        with self._resource_note_lock:
            if self._resource_notes.get(key)==reason:return
            self._resource_notes[key]=reason
            self.journal.write(lane,"resource_hold",job=job,status="QUEUED",reason=reason)

    @contextmanager
    def start_slot(self, lane, job=None, *, blocking=True, attempt12=None):
        if self.dual_gate is not None:
            if not isinstance(job,str) or not re.fullmatch(ID,job):
                raise WorkerGateRequired("Heavy lease must belong to a canonical upload job")
            if self.runtime14 is not None:
                with self.runtime14.slot(self,lane,job,attempt12,blocking) as permitted:
                    yield permitted
                return
            if self.autonomy12 is not None:
                from candidate_runtime12 import candidate_slot
                with candidate_slot(self,WORK,job,lane,attempt12,blocking) as run:
                    yield run
                return
            while not self.stop.is_set():
                result=self.dual_gate.try_start(job,Lane(lane.upper()),self.forecasts[lane],
                                                owner_token=self.dual_owner)
                if result.permit is not None:
                    active=ActiveLease(self.dual_gate,result.permit,WORK,self.stop)
                    decision=active.before_stage()
                    if decision.allow_new_stage and not self.stop.is_set():
                        with self._resource_note_lock:self._resource_notes.pop((lane,job),None)
                        token=active_stage_gate.set(active)
                        try:
                            yield True
                        finally:
                            active_stage_gate.reset(token)
                            if active.writers_exited():
                                self.dual_gate.release(result.permit,writers_exited=True)
                            else:
                                # A true native writer must prove its whole Job tree exited.
                                # Keeping this lease charged blocks a later writer in this lane.
                                save_retry(WORK/"dual-volume-writer-hold.json",
                                           {"schema":1,"job":job,"lane":lane,"requires_writer_reconciliation":True})
                                self.journal.write(lane,"writer_not_settled",job=job,status="HOLD")
                        return
                    self.dual_gate.release(result.permit,writers_exited=True)
                    self._note_gate_hold(lane,job,decision.reason)
                else:
                    self._note_gate_hold(lane,job,result.reason)
                if not blocking:break
                self.stop.wait(.25)
            yield False
            return
        # No controller/variant lock while waiting. Both fixed worker lanes share the cap.
        while not self.stop.is_set():
            if not self.resources.permit(lane):
                self.stop.wait(.25)
                continue
            if self.heavy_slots.acquire(timeout=.25):
                if self.resources.permit(lane) and not self.stop.is_set():
                    try:
                        yield True
                    finally:
                        self.heavy_slots.release()
                    return
                self.heavy_slots.release()
        yield False

    @staticmethod
    def _frozen_error():
        return {"code":"PRODUCTION_FROZEN","message":"工作台正在冻结接单；现有任务仍可查看或继续完成。",
                "retryable":True}

    def _frozen(self):
        return self.production is not None and self.production.frozen()

    def _public_closed(self):
        from iva14_window import present
        return self._frozen() or (self.runtime14 is not None and present(self.runtime14.control))

    def _check_new_mutation(self):
        from iva14_window import present,permitted
        if self._frozen() or self.runtime14 is not None and present(self.runtime14.control) and not permitted(self.runtime14,self):
            raise AdmissionPaused(self._frozen_error())

    def production_state(self):
        summary=self.production.summary("ready")
        summary["public_intake_closed"]=bool(self._public_closed())
        # Lock ordering matches controller admission (CAD before variants before
        # the common in-memory budget). No lock stays held across shutdown().
        with self.lock,self.variants.lock:
            counts=self.dual_gate.lifecycle_counts()
            counts.update(cad_pending=len(self.cad_pending),video_plans=len(self.films),
                          video_live=len(self.variants.live),cad_unfinished=self.cad_jobs.unfinished_tasks,
                          video_unfinished=self.video_jobs.unfinished_tasks)
        try:(WORK/"dual-volume-writer-hold.json").lstat()
        except FileNotFoundError:hold=False
        except OSError:hold=True
        else:hold=True
        if self.runtime14 is not None:summary["iva14"]=self.runtime14.summary()
        return {**summary,**counts,"writer_handoff_hold":hold,
                "drained":summary["frozen"] and not hold and not any(counts.values()),
                "draining":self.production.draining,"memory_telemetry":self.memory_telemetry}

    def production_shutdown_loop(self,shutdown):
        while not self.stop.is_set():
            if self.production.observe_drain() and self.production_state()["drained"]:
                self.journal.write("system","production_drained",status="STOPPING")
                shutdown()
                return
            self.stop.wait(.25)

    def resource_snapshot(self):
        state=self.dual_gate.public_status() if self.dual_gate is not None else self.resources.sample()
        if self.production is not None:
            state={**state,"frozen":self._frozen()}
        if self.autonomy12 is not None:
            from candidate_runtime12 import admission_hold
            hold=admission_hold(self,"video")
            state={**state,"scope":"IVA12_ISOLATED_CANDIDATE","autonomy12":"ACTIVE","mixed":False,"auto_cleanup":False,
                   "task_preflight":hold["reason"] if hold else "READY"}
            if hold:state.update(cad="REJECT",video="REJECT")
        return state

    def dual_pressure_loop(self):
        # No subprocess cancellation channel. All values are observed only;
        # admission and stage boundaries make their own synchronous fresh check.
        prior=None
        next_process_sample=0.
        while not self.stop.is_set():
            snapshot=self.resource_snapshot()
            if self.production is not None and time.monotonic()>=next_process_sample:
                try:
                    from production_memory_telemetry import sample_process_memory
                    lanes=self.dual_gate.lifecycle_counts()
                    self.memory_telemetry=sample_process_memory({
                        name:{"thread":thread,"lease":"ACTIVE" if lanes.get(name+"_lease") else "IDLE"}
                        for name,thread in self.production_threads.items()})
                except (ImportError,OSError,ValueError,TypeError):
                    self.memory_telemetry={"memory_coverage":"UNKNOWN"}
                next_process_sample=time.monotonic()+4.
            key=tuple(snapshot.get(k) for k in ("memory","disk_c","disk_d","c_falling","cad","video","frozen"))
            if key!=prior:
                self.journal.write("resource","dual_volume_pressure_change",**snapshot)
                prior=key
            self.stop.wait(2)

    @staticmethod
    def _dual_rejection(lane,finding):
        return {"code":finding.code.value,"lane":lane,"reason":finding.reason,
                "message":"当前资源不足，任务未启动；资源恢复后可重试。",
                "projected_d_bytes":finding.projected_d,"retryable":True}

    def admission(self, lane):
        if self.autonomy12 is not None:
            from candidate_runtime12 import admission_hold
            if hold:=admission_hold(self,lane):return hold
        if self.dual_gate is not None:
            finding=self.dual_gate.preview(Lane(lane.upper()))
            return (None if finding.code is Admission.ACCEPT else self._dual_rejection(lane,finding))
        snap = self.resources.sample()
        if snap[lane] != "ACCEPT":
            return {"code": "RESOURCE_" + snap[lane], "lane": lane,
                    "message": ("当前资源紧张，暂缓新影片。" if lane == "video" else "当前资源不足，暂停接收新的 CAD 任务。"),
                    "resource": snap, "retryable": True}
        return None

    @contextmanager
    def ingress(self,count):
        self._check_new_mutation()
        if self.dual_gate is None:
            yield None
            return
        permit,finding=self.dual_gate.try_ingress(count,owner_token=self.dual_owner)
        if permit is None:raise AdmissionPaused(self._dual_rejection("cad",finding))
        try:
            self._check_new_mutation()
            yield permit
        finally:
            # Only the handling Python thread writes the ingress file and receipt.
            # File handles have closed synchronously before unwinding this envelope.
            self.dual_gate.close_ingress(permit)

    def enqueue_cad(self, state, reason):
        """Requires lock; called only after authoritative receipt commit."""
        job = state["id"]
        if job in self.cad_pending:
            return
        self.cad_pending.add(job)
        self.journal.write("cad", "enqueue", job=job, attempt=state.get("cad_attempt", 0) + 1,
                           status="QUEUED", reason=reason)
        self.cad_jobs.put_nowait(job)

    def enqueue_film(self, state, reason):
        """Requires lock. Video sees only already committed viewer PASS."""
        job = state["id"]
        if self.cad_only or job in self.films:
            return
        self.films[job] = None
        for template in DISPLAY_PLANS[state["display_mode"]]:
            self.journal.write("video", "plan_enqueue", job=job, status="QUEUED",
                               reason=reason, template=template)
        self.wake_video.set()

    def submit(self, name, data, source_hash, display_mode, *, ingress=None, internal_probe=None):
        if self.dual_gate is not None and ingress is None:
            with self.ingress(len(data)) as held:
                return self.submit(name,data,source_hash,display_mode,ingress=held,internal_probe=internal_probe)
        with self.lock:
            self._check_new_mutation()
            if self.dual_gate is not None:
                finding=self.dual_gate.check_ingress(ingress,len(data))
                if finding.code is not Admission.ACCEPT:
                    raise AdmissionPaused(self._dual_rejection("cad",finding))
            elif reason := self.admission("cad"):
                raise AdmissionPaused(reason)
            if len(self.cad_pending) >= self.MAX_CAD_PENDING:
                return None
            self._check_new_mutation()
            if internal_probe is not None and (self.runtime14 is None or internal_probe is not self.runtime14.probe_cap):raise WorkerGateRequired("no internal probe capability")
            job = self.runtime14.config()["tiny_job"] if internal_probe is not None else "upload-" + secrets.token_hex(8)
            folder = receipt(job).parent
            folder.mkdir()
            saved = "input" + Path(name).suffix.lower()
            with (folder / saved).open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            state = {"id": job, "name": saved, "display_name": name, "created": now(),
                     "input_sha256": source_hash, "local_processing": True, "done": False,
                     "viewer": "QUEUED", "video": "QUEUED", "display_mode": display_mode,
                     "cad_attempt": 0, "cad_cycle_starts": 0, "cad_manual_retries": 0}
            if name=="BV02-Concept-B2.glb":state["source_kind"]="AUTHORED_CATALOG_GLB"
            save_retry(receipt(job), state)
            self.enqueue_cad(state, "upload")
            return job

    def retry(self, job):
        with self.lock:
            if self._public_closed():return self._frozen_error(),503
            if reason := self.admission("cad"):
                return reason, 503
            state = load(receipt(job))
            if (state.get("id") != job or state.get("local_processing") is not True
                    or state.get("display_mode") not in DISPLAY_PLANS
                    or state.get("viewer") not in {"FAIL", "BLOCKED"} or job in self.cad_pending
                    or state.get("cad_manual_retries", 0) >= self.MAX_MANUAL_RETRIES):
                return {"message": "任务未处于可重试的 CAD 失败状态，或重试次数已用完。"}, 409
            if len(self.cad_pending) >= self.MAX_CAD_PENDING:
                return {"message": "CAD 等待队列已满，请稍后重试。"}, 503
            self.source(state)  # Exact original bytes; never point a failed job at a different upload.
            cad = WORK / "cad" / job
            if cad.exists() and completed_cad(cad, state):
                # An already accepted result must never be recycled as a manual retry.
                return {"message": "已通过完整 CAD 检查的产物不能重新提交。"}, 409
            if self._public_closed():return self._frozen_error(),503
            proof = {}
            if self.runtime14 is not None:
                from iva14_manual_retry import KEY, prove
                from iva14_facts import FactError
                try:
                    proof[KEY] = prove(self.runtime14, job, "cad-2", queued=False)
                except (WorkerGateRequired, FactError, OSError, ValueError, TypeError, KeyError):
                    return {"code":"CAD_RETRY_IDENTITY_HELD","message":"Manual CAD retry is not verified."}, 409
            update(job, state, **proof, viewer="QUEUED", video="QUEUED", done=False, message=None,
                   diagnostic=None, cad_cycle_starts=0, cad_recovery_pending=False,
                   cad_manual_retries=state.get("cad_manual_retries", 0) + 1)
            self.enqueue_cad(state, "manual_retry")
            return {"id": job, "viewer": "QUEUED"}, 202

    @staticmethod
    def source(state):
        catalog=state.get("source_kind")=="AUTHORED_CATALOG_GLB" and state.get("name")=="input.glb"
        if (not catalog and state.get("name") not in {"input.step", "input.stp"}) or not re.fullmatch(ID, state["id"]):
            raise ValueError("原始 STEP 记录不完整。")
        path = confined(confined(UPLOAD, state["id"]), state["name"])
        if not matches(path, state["input_sha256"]):
            raise ValueError("原始 STEP 校验失败，无法恢复或重试。")
        return path

    def _hold_allocated_manual_cad(self, state, reason, *, boot=False):
        """Caller owns scheduler.lock. An allocated manual attempt is never debited twice.
        The visible hold is not a proof of writer exit and never clears a resource/fence.
        The original terminal CAD1 receipt remains in the immutable hash-bound witness.
        """
        from iva14_manual_retry import KEY
        if self.runtime14 is None or KEY not in state or state.get("cad_manual_retries") != 1:
            return False
        job = state["id"]
        attempt = self.runtime14.store.read("attempt", (job,"cad-2"))
        if not attempt:
            return False  # Unallocated explicit retry: ordinary native queue/reservations.
        if (attempt.get("job_id") != job or attempt.get("attempt_id") != "cad-2"
                or attempt.get("scope") != self.runtime14.scope or attempt.get("lane") != "cad"):
            raise WorkerGateRequired("Manual CAD retry owner conflict; no automatic execution")
        if state.get("viewer") not in ("QUEUED","RUNNING") and not state.get("cad_retry_operator_hold"):
            return False
        if not state.get("cad_retry_operator_hold"):
            update(job,state,viewer="BLOCKED",video="BLOCKED",done=True,cad_attempt=2,
                   cad_recovery_pending=False,cad_retry_operator_hold=reason,
                   message="CAD 重试已占用，已安全暂停。请核对本次资源及日志；不要重新上传。",
                   diagnostic=None)
            self.journal.write("cad","manual_retry_operator_hold",job=job,attempt=2,status="BLOCKED",reason=reason)
        self.cad_pending.discard(job)
        if boot and not attempt.get("finished_utc"):
            # Keep an uncertain/live reservation and attempt untouched. Only native fenced
            # recovery may release it. Record HELD, never success or writer-exit proof.
            reservation=self.runtime14.store.read("resource",(job,"cad-2","CAD"))
            if not reservation or reservation.get("active") is False:
                from iva14_facts import utc
                self.runtime14.store.emit(dict(schema=1,scope=self.runtime14.scope,
                        event_id="manual-cad2-hold:"+job,kind="ATTEMPT_FINISH",job_id=job,
                        attempt_id="cad-2",artifact_id=None,occurred_utc=utc(),
                        payload={"final_state":"HELD","native_status":"BLOCKED",
                                 "reason":"EXPLICIT_RETRY_INTERRUPTED_NO_AUTOMATIC_REEXECUTION"}))
        return True

    def recover(self):
        """Run once with controller lock held; do not silently lose interrupted tasks."""
        states = []
        for folder in UPLOAD.iterdir():
            if not re.fullmatch(ID, folder.name) or not folder.is_dir():
                continue
            path = folder / "receipt.json"
            if not path.is_file():
                try:
                    # Preserve uncommitted evidence; never recognize it as admitted.
                    folder.rename(folder.with_name(f".uncommitted-{folder.name}-{secrets.token_hex(4)}"))
                    self.journal.write("cad", "recover", job=folder.name, status="UNCOMMITTED")
                except OSError:
                    self.journal.write("cad", "recover", job=folder.name, status="ARCHIVE_FAILED")
                continue
            try:
                state = load(path)
                if (state["id"] != folder.name or not isinstance(state["created"], str)
                        or state["viewer"] not in LABELS or type(state["done"]) is not bool
                        or any(type(state.get(k, 0)) is not int or state.get(k, 0) < 0
                               for k in ("cad_attempt", "cad_cycle_starts", "cad_manual_retries"))):
                    raise ValueError("unrecognized receipt")
                states.append(state)
            except (OSError, ValueError, TypeError, KeyError):
                self.journal.write("cad", "recover", job=folder.name, status="UNREADABLE_RECEIPT")
        if not self.cad_only:
            for row in self.variants.recover_interrupted():
                self.journal.write("video", "recover", **row)
        with self.lock:
            for state in sorted(states, key=lambda row: (row["created"], row["id"])):
                if self._hold_allocated_manual_cad(state, "RESTART_AFTER_CAD2_ALLOCATION", boot=True):
                    continue
                if state.get("done"):
                    continue
                job = state["id"]
                viewer = state["viewer"]
                if state.get("display_mode") not in DISPLAY_PLANS:
                    update(job, state, viewer="PASS" if viewer == "PASS" else "FAIL",
                           video="FAIL" if viewer == "PASS" else "BLOCKED", done=True,
                           message="处理过程已中断，请重新上传以开始新任务。")
                    continue
                if viewer == "PASS":
                    self.enqueue_film(state, "boot_pending")
                    continue
                if viewer in {"QUEUED", "RUNNING"}:
                    if viewer == "RUNNING":
                        # Old receipts used cad_restarts. Never grant those receipts a fresh budget.
                        consumed = state.get("cad_cycle_starts", 1 + int(bool(state.get("cad_restarts"))))
                        update(job, state, viewer="QUEUED", cad_recovery_pending=True,
                               cad_attempt=state.get("cad_attempt", consumed), cad_cycle_starts=consumed)
                        self.journal.write("cad", "recover", job=job, attempt=state["cad_attempt"],
                                           status="INTERRUPTED")
                    self.enqueue_cad(state, "boot_pending")

    def finish_cad(self, job, attempt, status, *, message=None, diagnostic=None):
        with self.lock:
            state = load(receipt(job))
            if (state.get("id") != job or state.get("viewer") != "RUNNING"
                    or state.get("cad_attempt") != attempt):
                raise RuntimeError("CAD finish ownership changed unexpectedly")
            update(job, state, viewer=status, video="QUEUED" if status == "PASS" else "BLOCKED",
                   done=status != "PASS", message=message, diagnostic=diagnostic, cad_recovery_pending=False)
            self.cad_pending.discard(job)
            self.journal.write("cad", "finish", job=job, attempt=attempt, status=status)
            if status == "PASS":
                self.enqueue_film(state, "cad_pass")

    def process_cad(self, job):
        with self.lock:
            state = load(receipt(job))
            if state["viewer"] != "QUEUED":
                self.cad_pending.discard(job)
                return
            recovering = bool(state.get("cad_recovery_pending"))
            attempt = state.get("cad_attempt", 0)
            starts = state.get("cad_cycle_starts", 0)
        cad = WORK / "cad" / job
        adopted = False
        error = None
        try:
            source = self.source(state)
            if recovering and cad.exists():
                adopted = completed_cad(cad, state)
        except (OSError, ValueError, KeyError) as cause:
            error = cause
        with self.lock:
            if adopted or error or starts >= self.MAX_CAD_STARTS:
                # Commit ownership to the already consumed attempt for adoption or explicit failure.
                update(job, state, viewer="RUNNING")
                if adopted:
                    self.journal.write("cad", "recover", job=job, attempt=attempt, status="ADOPTED_PASS")
                    self.finish_cad(job, attempt, "PASS")
                else:
                    message = str(error) if error else "CAD 处理再次中断，已达到本次自动恢复上限。"
                    self.finish_cad(job, attempt, "FAIL", message=message)
                return
            active=active_stage_gate.get()
            if active is not None:
                final_check=active.before_stage()
                if self.stop.is_set() or not final_check.allow_new_stage:
                    self._note_gate_hold("cad",job,final_check.reason)
                    if self._hold_allocated_manual_cad(state, "LATE_GATE_AFTER_CAD2_ALLOCATION"):
                        return  # No writer, no requeue. Slot finally releases its own permit.
                    return False
            attempt += 1
            update(job, state, viewer="RUNNING", cad_attempt=attempt, cad_cycle_starts=starts + 1)
            self.journal.write("cad", "start", job=job, attempt=attempt, status="RUNNING",
                               resumed=recovering)
        try:
            guard_volume(WORK, receipt(job).parent)
            if cad.exists():
                # Children use kill-on-job-close limits; preserve the interrupted attempt, not its publishability.
                archive = cad.with_name(f"{job}-incomplete-{secrets.token_hex(6)}")
                cad.rename(archive)
                self.journal.write("cad", "archive", job=job, attempt=attempt, status="PRESERVED",
                                   directory=archive.name)

            def on_stage(name, status):
                ACTIVE_CAD_STAGES[job] = {**ACTIVE_CAD_STAGES.get(job, {}), name: status}
                self.journal.write("cad", "stage", job=job, attempt=attempt, status=status, stage=name)

            result = convert(source, cad, normalize=True, on_stage=on_stage)
            status = result["status"]
            message, diagnostic = None, None
            if status != "PASS":
                failed = next((row for row in result["stages"].values() if row["status"] != "PASS"), None)
                if result.get("assembly_compatibility") == "PARTIAL":
                    message = result["reason"]
                elif result.get("failure_code") == "RESULT_PUBLICATION_PRECHECK_FAILED":
                    message = "CAD 已生成，但成果发布前的完整性检查未通过。"
                else:
                    message = "STEP 未通过 CAD 检查。"
                diagnostic = failed["log"] if failed else None
        except StagePressureHold as cause:
            bound=active_stage_gate.get()
            if (bound is not None and bound.writers_exited() and self.stop.is_set()):
                with self.lock:
                    if self._hold_allocated_manual_cad(load(receipt(job)), "WRITER_STOPPED_DURING_CAD2"):
                        return
                # Preserve the private partial attempt, but do not debit resource shutdown
                # against the already bounded automatic restart count.
                with self.lock:
                    state=load(receipt(job))
                    update(job,state,viewer="QUEUED",cad_attempt=attempt,cad_cycle_starts=starts,
                           cad_recovery_pending=True)
                self.journal.write("cad","resource_paused_before_stage",job=job,attempt=attempt,status="QUEUED")
                return False
            status,message,diagnostic="BLOCKED",str(cause),None
        except (Blocked, WorkerGateRequired, OSError, ValueError, KeyError) as cause:
            self.journal.write("cad", "worker_error", job=job, attempt=attempt, status="FAIL",
                               error_type=type(cause).__name__)
            status, message, diagnostic = ("BLOCKED" if isinstance(cause,(Blocked,WorkerGateRequired)) else "FAIL"), str(cause), None
        finally:
            ACTIVE_CAD_STAGES.pop(job, None)
        # Never turn a receipt-write failure into a second (incorrect) failure commit.
        # The durable RUNNING state makes a restart validate/adopt or bound recovery.
        self.finish_cad(job, attempt, status, message=message, diagnostic=diagnostic)

    def submit_video(self, job, template):
        if self._public_closed():return self._frozen_error(),503
        if reason := self.admission("video"):
            return reason, 503
        if self.cad_only:
            return {"message": "当前测试服务仅运行 CAD，影片请求没有入队。"}, 503
        with self.variants.lock:
            if self._public_closed():return self._frozen_error(),503
            value, status = self.variants.submit(job, template)
            if status == 202:
                row = load(self.variants.record_path(job, template))
                self.journal.write("video", "enqueue", job=job, template=template,
                                   attempt=row["attempt"], status="QUEUED", reason="manual")
                self.wake_video.set()
            return value, status

    def process_video(self, item):
        # Recheck claimed/recovered AND manual items at the start boundary, not just in the outer polling loop.
        while not self.stop.is_set():
            with self.start_slot("video",item.job,attempt12=item.attempt) as run:
                if run:
                    self._run_video_item(item)
                    return
            if self.autonomy12 is None and self.runtime14 is None:return
            # A permit can be declined on the immediate before-stage recheck. The
            # same persisted manual attempt is unspent; keep it on this worker
            # instead of silently dropping it or deadlocking a full queue.
            self.stop.wait(.25)

    def _run_video_item(self, item):
        # The variant lock puts manual enqueue evidence before start, but never spans rendering.
        with self.variants.lock:
            self.journal.write("video", "start", job=item.job, template=item.template,
                               attempt=item.attempt, status="RUNNING")
        status = "FAIL"
        try:
            status = self.variants.process(item) or "NOOP"
            if self.runtime14 is not None:
                from iva14_runtime import life
                tracker=life()
                if tracker is not None and not tracker.done:
                    if status=='PASS':
                        self.runtime14.promote(self.variants,item.job,item.attempt,tracker=tracker)
                    else:tracker.finish(status if status in ('FAIL','CANCELLED','DEFERRED','BLOCKED') else 'BLOCKED',reason='native variant did not confirm publication',writers_exited=active_stage_gate.get().writers_exited())
            active=active_stage_gate.get()
            if status=="FAIL" and self.autonomy12 is not None and active is not None and active.writers_exited():
                saved=load(WORK/"jobs"/item.attempt/"state.json")
                if saved.get("status")=="DEFERRED" and str(saved.get("reason","")).startswith("IVA12_DEFERRED_AT_SAFE_STAGE_BOUNDARY:"):
                    with self.variants.lock:
                        path=self.variants.record_path(item.job,item.template);record=load(path)
                        count=record.get("automatic_count",0)
                        if record.get("attempt")==item.attempt and type(count) is int and 0<count<2:
                            save_retry(path,{**record,"status":"FAIL","retry_automatic":True,"recovery":"candidate12_pressure_wait_budget"})
                            status="QUEUED"  # old attempt remains immutable; next grant gets a new attempt
            if status=="FAIL" and active is not None and self.stop.is_set() and active.writers_exited():
                # Preserve explicitly interrupted automatic work with its private artifacts.
                # Manual variant attempts keep the inherited explicit retry semantics.
                try:
                    saved=load(WORK/"jobs"/item.attempt/"state.json")
                    with self.variants.lock:
                        path=self.variants.record_path(item.job,item.template)
                        record=load(path)
                        count=record.get("automatic_count",0)
                        if (saved.get("status")=="DEFERRED" and record.get("attempt")==item.attempt
                            and type(count) is int and count>0):
                            save_retry(path,{**record,"automatic_count":count-1,"retry_automatic":True,
                                             "recovery":"resource_paused_before_stage"})
                            status="QUEUED"
                except (OSError,ValueError,KeyError,AttributeError):
                    pass  # do not fabricate recoverability from a missing or corrupt record
        finally:
            self.journal.write("video", "finish", job=item.job, template=item.template,
                               attempt=item.attempt, status=status)

    def auto_video(self):
        with self.lock:
            jobs = tuple(self.films)
        for job in jobs:
            try:
                state = load(receipt(job))
                if state.get("viewer") != "PASS" or state.get("done"):
                    with self.lock:
                        self.films.pop(job, None)
                    continue
                def claim(hint=None):
                    candidate=self.variants.next_automatic(job,hint=hint) if hint else self.variants.next_automatic(job)
                    if candidate is not None:
                        self.journal.write("video", "enqueue",job=job,template=candidate.template,
                                           attempt=candidate.attempt,status="QUEUED",reason="automatic_claim")
                    return candidate
                if self.dual_gate is None:
                    item=claim()
                    if item:self.process_video(item)
                else:
                    # Acquire and freshly recheck before next_automatic spends an attempt.
                    hint=None
                    if self.autonomy12 is not None or self.runtime14 is not None:
                        template=self.variants.next_automatic(job,preview=True)
                        if template:hint=job+"-"+template+"-"+secrets.token_hex(6)
                    if (self.autonomy12 is None and self.runtime14 is None) or hint is not None:
                        with self.start_slot("video",job,blocking=False,attempt12=hint) as run:
                            item=claim(hint) if run else None
                            if item:self._run_video_item(item)
                rows = {row["template"]: row for row in self.variants.describe(job)["variants"]}
                plan = DISPLAY_PLANS[state["display_mode"]]
                if all(rows[t]["status"] in {"PASS", "BLOCKED", "FAIL"} for t in plan):
                    primary = rows[primary_template(state)]["status"]
                    with self.lock:
                        latest = load(receipt(job))  # Never write back the pre-render snapshot.
                        if (latest.get("id") == job and latest.get("viewer") == "PASS"
                                and latest.get("input_sha256") == state.get("input_sha256")
                                and latest.get("cad_attempt") == state.get("cad_attempt")
                                and not latest.get("done")):
                            update(job, latest, done=True, video=primary,
                                   video_message=None if primary == "PASS" else "多角度展示未完成，可在成果页重试。")
                            statuses = {t: rows[t]["status"] for t in plan}
                            plan_status = ("FAIL" if "FAIL" in statuses.values()
                                           else "BLOCKED" if "BLOCKED" in statuses.values() else "PASS")
                            self.journal.write("video", "plan_finish", job=job, status=plan_status,
                                               primary_status=primary, variant_statuses=statuses)
                        self.films.pop(job, None)
                    return True
                if item:
                    return True
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                self.journal.write("video", "worker_error", job=job, status="FAIL",
                                   error_type=type(error).__name__)
                with self.lock:
                    # No spin on a broken row; its persisted attempt is resolved on next boot.
                    self.films.pop(job, None)
        return False

    def cad_loop(self):
        while not self.stop.is_set():
            if self.dual_gate is None and not self.resources.permit("cad"):
                self.stop.wait(.25)
                continue
            try:
                job = self.cad_jobs.get(timeout=.25)
            except queue.Empty:
                continue
            try:
                # A receipt remains QUEUED and consumes no attempt while pressure persists.
                number=load(receipt(job)).get("cad_attempt",0)+1 if self.autonomy12 is not None or self.runtime14 is not None else 0
                with self.start_slot("cad",job,attempt12=f"cad-{number}") as run:
                    if run:
                        if self.process_cad(job) is False and not self.stop.is_set():
                            self.cad_jobs.put_nowait(job) # pre-start recheck held; durable attempt untouched
                            self.stop.wait(.25)
                    elif (self.autonomy12 is not None or self.runtime14 is not None) and not self.stop.is_set():
                        self.cad_jobs.put_nowait(job)
                        self.stop.wait(.25)
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                # Keep admission charged if an atomic receipt write fails; a reboot can recover it.
                self.journal.write("cad", "worker_error", job=job, status="FAIL",
                                   error_type=type(error).__name__)
                logging.getLogger(__name__).exception("CAD worker could not persist a terminal state")
            finally:
                self.cad_jobs.task_done()

    def video_loop(self):
        prefer_automatic = True
        while not self.stop.is_set():
            if self.admission("video") is not None:
                self.stop.wait(.25)
                continue
            self.wake_video.clear()
            if prefer_automatic and self.auto_video():
                prefer_automatic = False
                continue
            try:
                item = self.video_jobs.get_nowait()
            except queue.Empty:
                if not prefer_automatic and self.auto_video():
                    continue
                self.wake_video.wait(.25)
                continue
            try:
                self.process_video(item)
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                self.journal.write("video", "worker_error", job=item.job, template=item.template,
                                   attempt=item.attempt, status="FAIL", error_type=type(error).__name__)
                logging.getLogger(__name__).exception("Video worker could not persist a terminal state")
            finally:
                self.video_jobs.task_done()
                prefer_automatic = True


def completed_cad(cad, state):
    """Only adopt a fully baked result for the same immutable source after a crash."""
    try:
        root = load(confined(cad, "state.json"))
        if (root["status"] != "PASS" or root["input_sha256"] != state["input_sha256"]
                or any(root["stages"][name]["status"] != "PASS" for name in CAD_STAGE_LABELS)):
            return False
        files = root["artifacts"]
        for key in ("manifest", "blend", "glb", "glb_qa", "reopen", "source_qa"):
            item = files[key]
            if not matches(confined(cad, item["path"]), item["sha256"]):
                return False
        assembly_manifest = load(confined(cad, files["manifest"]["path"]))
        glb_qa = load(confined(cad, files["glb_qa"]["path"]))
        return (assembly_manifest.get("legacy_assembly_compatibility") is None
                and glb_qa["status"] == "PASS" and glb_qa.get("publish_authorized", True) is True
                and glb_qa.get("assembly_compatibility") is None
                and load(confined(cad, files["reopen"]["path"]))["status"] == "PASS")
    except (OSError, ValueError, KeyError, TypeError):
        return False


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def response(self, data, media_type, status=200, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; "
                         "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def json(self, value, status=200):
        self.response(json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

    def checked(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            self.json({"message": "请通过本机地址访问。"}, 403)
            return False
        return True

    def file(self, path):
        media = MIME.get(path.suffix)
        if not media or not path.is_file():
            self.json({"message": "资源不可用。"}, 404)
            return
        data = path.read_bytes()
        request_range = self.headers.get("Range")
        if path.suffix == ".mp4" and request_range:
            bounds = re.fullmatch(r"bytes=(\d+)-(\d*)", request_range)
            if bounds:
                start = int(bounds[1])
                end = min(int(bounds[2]) if bounds[2] else len(data) - 1, len(data) - 1)
                if 0 <= start <= end:
                    self.response(data[start:end + 1], media, 206,
                                  {"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{len(data)}"})
                    return
            self.response(b"", media, 416, {"Content-Range": f"bytes */{len(data)}"})
            return
        self.response(data, media, headers={"Accept-Ranges": "bytes"} if path.suffix == ".mp4" else None)

    def history_rows(self):
        h = self.server.history
        sch = self.server.scheduler
        with sch.lock, self.server.variants.lock:
            marks = h.states()
            cad_pending = set(sch.cad_pending)
            video_pending = set(sch.films) | set(self.server.variants.live)
        items = []
        from showcase_history import projection
        for state in upload_receipts():
            job = state["id"]
            try:
                row = task_summary(state, self.server.variants)
                if not row.get("video_url") and row.get("video") == "PASS":
                    path = legacy_video_file(state)
                    if path:
                        row["video_url"] = f"/tasks/{job}/video.mp4"
                running = job in cad_pending or job in video_pending or any(str(x).startswith(job+"-") for x in video_pending)
                if self.server.scheduler.runtime14 and state.get("display_mode") != "unified":
                    binding = projection(self.server.variants,job,{}).get("showcase_migration",{})
                    target = binding.get("artifact",{})
                    if binding.get("state")=="READY" and target.get("qa_status")=="PASS" and target.get("video_url"):
                        row.update(video="PASS",video_url=target["video_url"])
                    running |= binding.get("state")=="RUNNING"
                bucket,status,reason = classify(row,active=running,cad_only=sch.cad_only)
            except (OSError,KeyError,TypeError,ValueError,FactError):
                row = {key:state.get(key) for key in ("id","display_name","created")}
                bucket,status,reason = "archive","INCOMPLETE","成果证据无法核验。"
            mark=marks.get(job)
            row.update(history_bucket={"REMOVED":"removed","DELETING":"removed","DELETED":"deleted"}.get(mark,bucket),
                       history_state=mark if mark in {"DELETING","DELETED"} else status,history_reason=reason,
                       can_remove=bucket!="active" and mark not in {"REMOVED","DELETING","DELETED"},
                       can_restore=bucket!="active" and mark=="REMOVED",
                       can_preview=bucket!="active" and mark not in {"DELETED"})
            items.append(row)
        return sorted(items,key=lambda t:(t.get("created") or "",t["id"]),reverse=True)

    def history_action(self, job, action):
        if (self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}"
                or self.headers.get_content_type() != "application/json"):
            self.json({"message":"请通过本机工作台操作项目。"},403)
            return
        try:
            length=int(self.headers.get("Content-Length",0))
            if not 2<=length<=512:raise ValueError()
            body=json.loads(self.rfile.read(length))
            if not isinstance(body,dict):raise ValueError()
            if action in {"remove","restore"} and body!={"confirmed":True}:raise ValueError()
            if action=="purge" and (set(body)!={"confirmed","job_id","token"} or body["confirmed"] is not True
                or body["job_id"]!=job or not isinstance(body["token"],str) or len(body["token"])>64):raise ValueError()
            if action=="preview" and body:raise ValueError()
        except (ValueError,TypeError):
            self.json({"message":"确认信息不完整。"},400)
            return
        sch=self.server.scheduler
        h=self.server.history
        try:
            with sch.lock,self.server.variants.lock:
                state=load(receipt(job))
                if state.get("id")!=job:raise FileNotFoundError()
                if sch._public_closed():raise ValueError("当前是只读模式。")
                row=task_summary(state,self.server.variants)
                if (job in sch.cad_pending or job in sch.films or
                    any(job in (x if isinstance(x,(str,tuple,list)) else ()) for x in self.server.variants.live)
                    or any(x.startswith(job+"-") for x in self.server.variants.live if isinstance(x,str))
                    or row.get("viewer") in {"QUEUED","RUNNING","RETRYING"}
                    or row.get("video") in {"QUEUED","RUNNING","RETRYING"}):
                    raise ValueError("任务仍在运行或排队，不能更改。")
                if action=="preview":
                    result=h.preview(job)
                elif action=="purge":
                    if sch.dual_gate is not None:
                        caps=sch.dual_gate.lifecycle_counts()
                        if caps.get("active_workers") or caps.get("active_uploads"):
                            raise ValueError("工作台正在处理其他任务，请稍后。")
                    result=h.purge(job,body["token"])
                else:
                    h.visibility(job,action)
                    result={"state":"REMOVED" if action=="remove" else "NORMAL"}
            self.json(result)
        except FileNotFoundError:
            self.json({"message":"项目或资产不存在。"},404)
        except ValueError as err:
            self.json({"message":str(err)},409)
        except (OSError,KeyError,TypeError,sqlite3.Error,FactError,NativeHistoryHold):
            self.json({"message":"无法核验项目或文件，已安全停止。"},409)

    def do_POST(self):
        if not self.checked():
            return
        if self.server.scheduler._public_closed():
            self.close_connection=True
            self.json(self.server.scheduler._frozen_error(),503)
            return
        if getattr(self.server, "sealed_retention", None) is not None:
            self.close_connection = True
            self.json({"code":"SEALED_MAINTENANCE_READ_ONLY","message":"隔离维护模式不接收业务写入。"},503)
            return
        history = re.fullmatch(rf"/api/tasks/({ID})/history/(remove|restore|preview|purge)",self.path)
        if history:
            self.history_action(*history.groups())
            return
        existing_job = re.fullmatch(rf"/api/tasks/({ID})/(?:cad-retry|video-variants)",self.path)
        if existing_job:
            try:
                if self.server.history.blocked(existing_job[1]):
                    self.json({"message":"该项目已进入删除流程。"},409)
                    return
            except (OSError,sqlite3.Error,FactError):
                self.json({"message":"项目状态暂不可核验。"},503)
                return
        retry = re.fullmatch(rf"/api/tasks/({ID})/cad-retry", self.path)
        if retry:
            if (self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}"
                    or self.headers.get_content_type() != "application/json"):
                self.json({"message": "请通过本机工作台重试 CAD。"}, 403)
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 2 <= length <= 64 or json.loads(self.rfile.read(length)) != {}:
                    raise ValueError()
            except (ValueError, TypeError):
                self.json({"message": "CAD 重试请求只接受空 JSON 对象。"}, 400)
                return
            try:
                value, status = self.server.scheduler.retry(retry[1])
                self.json(value, status)
            except FileNotFoundError:
                self.json({"message": "任务不存在。"}, 404)
            except (OSError, ValueError, KeyError):
                self.json({"message": "原始文件未通过校验，或当前无法重新入队。"}, 409)
            return
        match = re.fullmatch(rf"/api/tasks/({ID})/video-variants", self.path)
        if match:
            if (self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}"
                    or self.headers.get_content_type() != "application/json"):
                self.json({"message": "请通过本机工作台提交模板。"}, 403)
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 160:
                    raise ValueError()
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError()
                def exact(fields):
                    if len(fields) != 1 or fields[0][0] != "template":
                        raise ValueError()
                    return dict(fields)
                body = json.loads(raw.decode("utf-8"), object_pairs_hook=exact)
                template = body["template"]
                if not isinstance(template, str) or template not in SPECS:
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                self.json({"message": "仅可提交一个受支持的模板名称。"}, 400)
                return
            try:
                value, status = self.server.scheduler.submit_video(match[1], template)
                self.json(value, status)
            except FileNotFoundError:
                self.json({"message": "任务不存在。"}, 404)
            except (OSError, ValueError):
                self.json({"message": "无法读取或保存模板任务。"}, 503)
            return
        if self.path != "/upload":
            self.json({"message": "未找到上传入口。"}, 404)
            return
        if (self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}"
                or self.headers.get("Content-Type") != "application/octet-stream"
                or self.headers.get("X-Local-Processing") != "confirmed"):
            self.json({"message": "请通过本机工作台确认处理权限。"}, 403)
            return
        try:
            modes = self.headers.get_all("X-IVA-Display-Mode", ["unified"])
            if len(modes) != 1 or modes[0] not in DISPLAY_PLANS:
                raise ValueError("展示模式只能是 standard 或 complete。")
            modes=["unified"]  # new public submissions all use native comprehensive film; recovery uses stored mode
            if reason := self.server.scheduler.admission("cad"):
                self.close_connection = True   # body deliberately not read; never reuse this connection
                self.json(reason, 503)
                return
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_INPUT:
                raise ValueError("STEP 文件须小于或等于 16 MiB。")
            name = unquote(self.headers.get("X-File-Name", ""), errors="strict")
            with self.server.scheduler.ingress(size) as held:
                data = self.rfile.read(size)
                if len(data) != size:
                    raise ValueError("STEP 文件上传不完整。")
                if name=="BV02-Concept-B2.glb" and self.server.server_port==5391 and self.server.scheduler.runtime14 is not None:
                    # Rehearsal-only, exact immutable authored model; never label this as a STEP run.
                    from showcase_catalog_b2 import PIN
                    from hashlib import sha256
                    if ROOT!=Path(r"X:\IVA-SAMPLE-RENDER\release\Phase3\phase3-4\src") or sha256(data).hexdigest()!=PIN:raise ValueError("B2 来源哈希不匹配")
                    meta={"sha256":PIN}
                else:
                    meta = check(name, data)
                if held is None:
                    job = self.server.scheduler.submit(name,data,meta["sha256"],modes[0])
                else:
                    job = self.server.scheduler.submit(name,data,meta["sha256"],modes[0],ingress=held)
            if job is None:
                self.json({"message": "CAD 等待队列已满，请稍后重试。"}, 503)
                return
        except AdmissionPaused as error:
            self.close_connection=True
            self.json(error.info, 503)
            return
        except (ValueError, Blocked) as error:
            self.json({"message": str(error)}, 400)
            return
        except OSError:
            self.json({"message": "无法写入上传记录。"}, 503)
            return
        self.json({"id": job, "display_mode": modes[0]}, 202)

    def do_GET(self):
        if not self.checked():
            return
        path = urlsplit(self.path).path
        deleted = re.match(rf"/tasks/({ID})(?:/|$)",path)
        if deleted:
            try:
                history=getattr(self.server,"history",None)
                if history is not None and history.blocked(deleted[1]):
                    self.json({"message":"该项目已进入删除流程。"},410)
                    return
            except (OSError,sqlite3.Error,FactError):
                self.json({"message":"项目状态暂不可核验。"},503)
                return
        usage = re.fullmatch(rf"/api/tasks/({ID})/storage-usage", path)
        if usage:
            try:
                entry = load(receipt(usage[1]))
                if entry["id"] != usage[1]:
                    raise ValueError("receipt mismatch")
                self.json({"job":usage[1],"disk_usage":owned_footprint(WORK,usage[1]),
                           "measured":"on demand; read only"})
            except (OSError, ValueError, KeyError):
                self.json({"message":"任务不存在或无法读取用量。"},404)
            return
        if path == "/api/retention-state" and getattr(self.server, "sealed_retention", None) is not None:
            self.json(self.server.sealed_retention.snapshot())
            return
        if path == "/api/production-state" and getattr(self.server.scheduler,"production",None) is not None:
            self.json(self.server.scheduler.production_state())
            return
        if path == "/api/iva14-status" and getattr(self.server.scheduler,"runtime14",None) is not None:
            self.json(self.server.scheduler.runtime14.summary())
            return
        if path == "/api/resource-status":
            self.json(self.server.scheduler.resource_snapshot())
            return
        if path == "/api/upload-display-modes":
            self.json({"modes":["unified"]})
            return
        match = re.fullmatch(rf"/api/tasks/({ID})/video-variants", path)
        if match:
            try:
                from showcase_history import projection
                self.json(projection(self.server.variants, match[1], self.server.variants.describe(match[1])))
            except (OSError, ValueError):
                self.json({"message": "任务不存在或资料不可用。"}, 404)
            return
        from iva14_5in_versions import OWNER as versioned_owner,view as version_media
        version_match=re.fullmatch(r"/tasks/"+versioned_owner+r"/video-versions/(v1|v2)\.mp4",path)
        if version_match:
            from showcase_history import FAILURES
            try: file=version_media(self.server.variants,version_match[1])[1]
            except FAILURES:file=None
            if file:self.file(file)
            else:self.json({"message":"No verified publication."},404)
            return
        match = re.fullmatch(rf"/tasks/({ID})/video-variants/(unified|turntable|exploded|showcase)\.mp4", path)
        if match:
            try:
                file = self.server.variants.video(match[1], match[2])
            except (OSError, ValueError):
                file = None
            if file:
                self.file(file)
            else:
                self.json({"message": "成片尚未通过校验。"}, 404)
            return
        if path in ("/", "/upload.js", "/upload.css", "/workbench.css"):
            self.file(ROOT / "upload_web" / (path[1:] or "index.html"))
            return
        if path == B2_ROUTE:
            self.file(RESULTS_HTML)
            return
        if path == B2_ROUTE + "guide.json":
            film = B2_ASSETS / "videos/b2-operation.mp4"
            video_available = film.is_file()
            video_matches = model_matches = False
            chapters = []
            try:
                guide = load(B2_GUIDE)
                if isinstance(guide, dict) and guide.get("schemaVersion") == 1:
                    video_matches = video_available and digest(film) == guide.get("videoSha256")
                    chapters = guide["chapters"] if video_matches else []
                    model_matches = digest(B2_ASSETS / "models/bv02-b2.glb") == guide.get("modelSha256")
            except (OSError, ValueError, KeyError):
                pass
            self.json({"videoAvailable": video_available, "videoMatches": video_matches,
                       "modelMatches": model_matches, "chapters": chapters})
            return
        if re.fullmatch(r"/results-assets/assets/[a-zA-Z0-9_.-]+\.(?:js|css)", path):
            self.file(RESULTS_BUILD / path.removeprefix("/results-assets/"))
            return
        if path[1:] in B2_FILES:
            self.file(B2_ASSETS / path[1:])
            return
        if path == "/api/tasks/history":
            try:
                self.json({"items":self.history_rows()})
            except (OSError,ValueError,sqlite3.Error,FactError):
                self.json({"message":"项目管理记录暂不可读。"},503)
            return
        if path == "/api/tasks/index":
            rows = [{"id": row["id"], "display_name": row["display_name"], "created": row["created"]}
                    for row in upload_receipts()
                    if isinstance(row.get("display_name"), str) and isinstance(row.get("created"), str)]
            self.json(sorted(rows, key=lambda task: (task["created"], task["id"]), reverse=True))
            return
        if path == "/api/tasks":
            tasks = []
            for folder in UPLOAD.iterdir():
                if re.fullmatch(ID, folder.name):
                    try:
                        tasks.append(task_summary(load(receipt(folder.name)), self.server.variants))
                    except FileNotFoundError:
                        continue
            self.json(sorted(tasks, key=lambda task: (task["created"], task["id"]), reverse=True))
            return
        match = re.fullmatch(rf"/tasks/({ID})(?:/(.*))?", path)
        if not match or not receipt(match[1]).is_file():
            self.json({"message": "任务或资源不存在。"}, 404)
            return
        job, route = match[1], match[2]
        state = load(receipt(job))
        cad = WORK / "cad" / job
        if route is None:
            self.json(task_summary(state, self.server.variants))
        elif route == "diagnostic" and state.get("diagnostic"):
            diagnostic = (cad / state["diagnostic"]).read_text(encoding="utf-8", errors="replace")
            self.response(diagnostic.encode(), "text/plain; charset=utf-8")
        elif route == "viewer/" and parse_qs(urlsplit(self.path).query).get("experience") == ["results"]:
            self.file(RESULTS_HTML)
        elif route == "viewer/result.json":
            self.result_state(job, state)
        elif state["viewer"] == "PASS" and route is not None and route.startswith("viewer/"):
            self.viewer(job, route.removeprefix("viewer/"), cad, state)
        elif route == "video.mp4":
            archive = legacy_video_file(state)
            if archive:
                self.file(archive[0])
            else:
                self.json({"message": "审核片校验失败。"}, 404)
        else:
            self.json({"message": "资源尚未生成。"}, 404)

    do_HEAD = do_GET

    def viewer(self, job, route, cad, state):
        if route == "guide.json":
            self.result_guide(job, state)
            return
        manifest = load(cad / "qa/scene-manifest.json")
        if route == "view-chapters.json":
            shots = self.view_chapters(job, state, manifest)
            self.json({"shots": shots})
        elif route == "products.json":
            self.json([{"id": job, "inputId": manifest["input_id"], "title": state["display_name"],
                        "model": "model.glb", "manifest": "scene-manifest.json", "distribution": "本机审阅"}])
        elif route == "cad/scene-manifest.json":
            self.json(manifest)
        elif route == "cad/model.glb":
            self.file(cad / "export/model.glb")
        elif not route or re.fullmatch(r"assets/[a-zA-Z0-9_.-]+\.(?:js|css)", route):
            self.file(VIEWER_BUILD / (route or "index.html"))
        else:
            self.json({"message": "资源不可用。"}, 404)


    def view_chapters(self, job, state, manifest):
        status, _ = current_video(state, self.server.variants)
        if status != "PASS":
            return []
        base = (WORK / "jobs" / job).resolve()
        try:
            if "display_mode" in state:
                candidate = self.server.variants.video(job, primary_template(state))
                if not candidate:
                    return []
                base = next(p for p in candidate.parents if p.parent == (WORK / "jobs").resolve())
            video = load(base / "state.json")
            config = video["config"]
            media = video["media_qa"]
            candidate = (base / video["candidate"]).resolve()
            duration = float(media["duration"])
            if (video["status"] != "PASS" or media["status"] != "PASS"
                    or config["product_id"] != job or not isfinite(duration) or duration <= 0
                    or not candidate.is_relative_to(base) or not candidate.is_file()):
                return []
        except (OSError, ValueError, KeyError, TypeError, StopIteration):
            return []

        if config.get("template")=="unified" and media.get("fps")==30:
            labels=(("产品整体","多角度","360° 环绕","结构展开","几何细节","结构复原","完整产品") if sum(bool(n.get("mesh_id")) for n in manifest["nodes"])>1 else ("产品整体","多角度","360° 环绕","侧面轮廓","表面细节","整体轮廓","完整产品"))
            return [{"time":round(duration*p,2),"label":label} for label,p in zip(labels,(0,.095,.25,.52,.67,.77,.91))]
        is_showcase = config.get("template") == "showcase" and media.get("fps") == 30 and media.get("frames") == 600
        times = (0, 10, 19) if is_showcase else (0, round(duration / 2, 2), max(0, round(duration * 0.94, 2)))
        shots = [{"time": time, "label": label} for time, label in
                 zip(times, ("开场镜头", "中段镜头", "结尾镜头")) if time < duration]
        if not is_showcase or config.get("glb_sha256") != manifest.get("artifacts", {}).get("glb", {}).get("sha256"):
            return shots

        try:
            poses = load(candidate.parent / "poses.json")
            if len(poses) != media["frames"]:
                return shots
            directions = []
            for shot in shots:
                index = shot["time"] * media["fps"]
                pose = poses[index]
                camera = pose["camera"]
                # Blender 使用 Z 向上；GLB 将 (X, Y, Z) 映射为 (X, Z, -Y)。
                direction = [camera[0][2], camera[2][2], -camera[1][2]]
                if (pose["frame"] != index + 1 or not all(isfinite(x) for x in direction)
                        or abs(hypot(*direction) - 1) > 1e-4):
                    return shots
                directions.append(direction)
            for shot, direction in zip(shots, directions):
                shot["direction"] = direction
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            pass
        return shots

    def result_state(self, job, state):
        video, url = current_video(state, self.server.variants)
        prefix = f"/tasks/{job}"
        preserved = {}
        if state.get("legacy_video_preserved") is True:
            archive = legacy_video_file(state)
            if archive:
                primary = self.server.variants.video(job, primary_template(state)) if url else None
                if primary is None or not matches(primary, archive[1]):
                    preserved = {"legacyVideoUrl": prefix + "/video.mp4", "legacyVideoLabel": "原审核片"}
        self.json({
            "title": state["display_name"],
            "modelReady": state["viewer"] == "PASS",
            "modelLabel": LABELS[state["viewer"]],
            "videoUrl": url,
            "videoLabel": LABELS[video],
            **preserved,
            **({"display_mode": state["display_mode"]} if "display_mode" in state else {}),
            "diagnosticUrl": prefix + "/diagnostic" if state.get("diagnostic") else None,
            "cad": cad_status(state),
            "message": None if "display_mode" in state and video == "PASS" else state.get("message"),
            "done": state["done"],
        })

    def result_guide(self, job, state):
        guide = configured_result(state)
        if not guide:
            self.json({"schemaVersion": 0, "available": False, "modelMatches": False, "videoMatches": False})
            return
        video_matches = False
        if state.get("display_mode") in DISPLAY_PLANS:
            candidate = self.server.variants.video(job, primary_template(state))
            if candidate:
                try:
                    video_matches = matches(candidate, guide["videoSha256"])
                except OSError:
                    pass
        elif state["video"] == "PASS":
            try:
                video = load(WORK / "jobs" / job / "state.json")
                video_matches = video["media_qa"]["video_sha256"] == guide["videoSha256"]
            except (OSError, ValueError, KeyError):
                pass
        self.json({**guide, "videoMatches": video_matches})


def main():
    global WORK, UPLOAD
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5340)
    parser.add_argument("--cad-only", action="store_true",
                        help="Isolated QA: pause film scheduling, without clearing persistent film plans")
    parser.add_argument("--retention-fixture", type=Path,
                        help="Test-only sealed read-only maintenance profile, local ports 5370–5399")
    parser.add_argument("--dual-volume-gate",action="store_true",
                        help="Verified isolated D: resource integration: loopback ports 5370–5399 only")
    parser.add_argument("--iva14-rehearsal",action="store_true",help="Pinned segregated IVA14 port 5386/rehearsal root; never operational data")
    parser.add_argument("--candidate-12-gate",action="store_true",help="Exact IVA12 candidate, loopback 5382 only")
    parser.add_argument("--production-gate",action="store_true",
                        help="Exact verified D: prod08 work; loopback port 5340 only")
    parser.add_argument("--production-nonce",help="32-hex ownership ID from the exact launcher")
    args = parser.parse_args()
    dual_gate=dual_owner=production=None
    if not args.production_gate and args.production_nonce is not None:
        parser.error("Launcher nonce requires the production profile")
    if ROOT.absolute()==Path(r"X:\IVA-SAMPLE-VERIFY\candidate\Phase3\phase3-4\src") and not args.candidate_12_gate:
        parser.error("The IVA12 candidate always requires its explicit marked gate")
    if args.iva14_rehearsal:
        from iva14_runtime import REHEARSAL,verify_rehearsal
        if args.candidate_12_gate or args.dual_volume_gate or args.production_gate or args.cad_only or args.retention_fixture:parser.error("exclusive rehearsal scope")
        verify_rehearsal(ROOT,WORK,args.port)
        dual_owner=object()
        dual_gate=ProductionGate(ram_thresholds=RamLimits.from_policy(policy(RESOURCE_DEFAULT)),owner_token=dual_owner)
    elif args.candidate_12_gate:
        if args.dual_volume_gate or args.production_gate or args.cad_only or args.retention_fixture:parser.error("exclusive candidate")
        from candidate_runtime12 import verify as verify12
        from resource_autonomy12 import strict_native_candidate_sample
        try:
            verify12(WORK,ROOT,args.port)
            dual_owner=object()
            dual_gate=ProductionGate(probe=strict_native_candidate_sample,ram_thresholds=RamLimits.from_policy(policy(RESOURCE_DEFAULT)),owner_token=dual_owner)
        except (ValueError,OSError,WorkerGateRequired) as error:parser.error("candidate cannot open: "+str(error))
    elif args.production_gate:
        if args.dual_volume_gate or args.cad_only or args.retention_fixture:
            parser.error("Production gate is mutually exclusive with experimental, CAD-only and retention modes")
        try:
            verify_production_runtime(WORK,Path(__file__).absolute().parent,args.port,args.production_nonce)
            dual_owner=object()
            dual_gate=ProductionGate(ram_thresholds=RamLimits.from_policy(policy(RESOURCE_DEFAULT)),
                                     owner_token=dual_owner)
            production=ProductionRuntime(WORK,args.production_nonce)
        except (OSError,ValueError,WorkerGateRequired) as error:
            parser.error("Cannot authorize production writes: "+str(error))
    elif args.dual_volume_gate:
        if args.cad_only or args.retention_fixture:
            parser.error("dual-volume is the separate full-lane experimental profile")
        try:
            verify_isolated_runtime(WORK,ROOT,args.port)
            dual_owner=object()
            dual_gate=ProductionGate(ram_thresholds=RamLimits.from_policy(policy(RESOURCE_DEFAULT)),
                                     owner_token=dual_owner)
        except (OSError,ValueError,WorkerGateRequired) as error:
            parser.error("Cannot authorize dual-volume writes: "+str(error))
    elif not args.retention_fixture:
        try:
            if production_profile_required(WORK):
                parser.error("Marked work requires the explicit dual-volume controller")
        except (OSError,ValueError,WorkerGateRequired) as error:
            parser.error("Cannot authorize writes: "+str(error))
    maintenance = None
    if args.retention_fixture is not None:
        if args.cad_only or not 5370 <= args.port <= 5399:
            parser.error("sealed retention profile requires dedicated loopback port 5370–5399 and no CAD workers")
        from retention_controller import MaintenanceProfile
        try:
            maintenance = MaintenanceProfile(args.retention_fixture, source=ROOT)
            WORK = maintenance.work
            UPLOAD = WORK / "upload"
        except (OSError,ValueError) as error:
            parser.error("not a sealed candidate fixture: "+str(error))
    if args.cad_only and args.port == 5340:
        parser.error("--cad-only is only valid on an isolated staging port")
    with controller_lock(WORK) as native_fence:
        if production is not None:
            # Verify the frozen launch again under exclusive controller ownership.
            verify_production_runtime(WORK,Path(__file__).absolute().parent,args.port,args.production_nonce)
        UPLOAD.mkdir(parents=True, exist_ok=True)
        with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
            server.variants = Variants(WORK, queue.Queue(maxsize=8), make_video)
            server.scheduler = UploadScheduler(server.variants, cad_only=args.cad_only,
                                               dual_gate=dual_gate, dual_owner=dual_owner,production=production)
            from production_gate_adapter import PROD14_SOURCE
            if ROOT==PROD14_SOURCE and production is not None:
                from iva14_runtime import Runtime,STATE
                server.scheduler.runtime14=Runtime(WORK,ROOT,STATE,'IVA14_PRODUCTION',controller_fence=native_fence)
            if args.iva14_rehearsal:
                from iva14_runtime import Runtime,REHEARSAL,REBUILD
                server.scheduler.runtime14=Runtime(WORK,ROOT,(REBUILD if args.port==5391 else REHEARSAL)/'ControlState','IVA14_FIXTURE',controller_fence=native_fence)
            if args.candidate_12_gate:
                from candidate_runtime12 import build
                server.scheduler.autonomy12=build(dual_gate,dual_owner)
            runtime = server.scheduler.runtime14
            server.history = History(WORK, runtime.store.path if runtime else None,
                                     controller=runtime.control if runtime else None)
            server.sealed_retention = maintenance
            if maintenance is None:
                if dual_gate is not None:
                    pending=WORK/"dual-volume-writer-hold.json"
                    try:pending.lstat()
                    except FileNotFoundError:pass
                    else:parser.error("Previous native writer settlement needs explicit reconciliation")
                if server.scheduler.runtime14 is not None:
                    server.variants.runtime14=server.scheduler.runtime14
                    server.scheduler.runtime14.replay(server.variants)
                server.scheduler.recover()
                workers = [Thread(target=server.scheduler.cad_loop, name="IVA-CAD", daemon=True)]
                if not args.cad_only:
                    workers.append(Thread(target=server.scheduler.video_loop, name="IVA-VIDEO", daemon=True))
                if dual_gate is not None:
                    workers.append(Thread(target=server.scheduler.dual_pressure_loop,
                                          name="IVA-DUAL-PRESSURE",daemon=True))
            else:
                server.scheduler.resources.emit = None  # maintenance GET never mutates business journals
                # The exclusive, sealed lifetime above owns controller_lock. No job writers
                # or recovery can race the single maintenance thread.
                workers = [Thread(target=maintenance.run, name="IVA-SEALED-RETENTION", daemon=True)]
            if server.scheduler.runtime14 is not None:
                workers.append(Thread(target=server.scheduler.runtime14.maintenance,args=(server.scheduler,),name="IVA14-MAINTENANCE",daemon=True))
            started=[]
            ready_written=False
            if production is not None:
                server.scheduler.production_threads={"cad":workers[0],"video":workers[1]}
                workers.append(Thread(target=server.scheduler.production_shutdown_loop,
                    args=(server.shutdown,),name="IVA-PRODUCTION-DRAIN",daemon=True))
            try:
                for worker in workers:
                    worker.start()
                    started.append(worker)
                if production is not None:
                    production.write_state("ready")
                    ready_written=True
                print(f"本地上传工作台已开启 http://127.0.0.1:{args.port}/", flush=True)
                server.serve_forever()
            finally:
                server.scheduler.stop.set()
                server.scheduler.wake_video.set()
                if maintenance is not None:
                    maintenance.stop.set()
                # Do not release directory ownership while any lane can still commit.
                for worker in started:
                    worker.join()
                if (ready_written and production.draining
                        and server.scheduler.production_state()["drained"]):
                    production.write_state("stopped")


if __name__ == "__main__":
    main()
