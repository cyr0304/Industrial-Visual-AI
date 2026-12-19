"""Opt-in Windows candidate only. No production configuration edits or remote calibration trust."""
import hashlib,json,os,time
from pathlib import Path
from production_gate_adapter import _verify_path,_volume_profile,PROFILE,WorkerGateRequired,ActiveLease
from resource_autonomy12 import CandidateAdmission,Features,Profile,windows_candidate_sample,STANDARD,CAD_STANDARD
SCOPE="IVA12_ISOLATED_CANDIDATE"
SRC=Path(r"X:\IVA-SAMPLE-VERIFY\candidate\Phase3\phase3-4\src")
WORK=SRC.parent/"work"/"A"
def verify(work,src,port):
    if os.name!="nt" or port!=5382:raise WorkerGateRequired("candidate12 only on 127.0.0.1:5382")
    _verify_path(SRC,src);_verify_path(WORK,work)
    if _volume_profile(WORK)!=PROFILE["profile"]:raise WorkerGateRequired("candidate missing native marked-work fence")
    if os.environ.get("IVA_VIDEO_FACTS12")!="1":raise WorkerGateRequired("candidate artifact accounting is required")
    for k in ("TEMP","TMP"):
        actual=Path(os.environ.get(k,"")).absolute()
        _verify_path(WORK/"tmp",actual)
    return True
def feature(work,job,lane):
    """Unsigned upload bytes alone cannot prove geometry. Do not train from filenames, detached metrics or POST."""
    if lane=="cad":return Features("CAD",profile=CAD_STANDARD,sandbox_tmp_verified=True)
    try:
        root=work/"cad"/job
        upl=json.loads((work/"upload"/job/"receipt.json").read_text("utf-8-sig"))
        st=json.loads((root/"state.json").read_text("utf-8-sig"))
        manifest=root/"qa"/"scene-manifest.json";qa=root/"qa"/"glb-qa.json"
        def digest(p):
            with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
        if upl["viewer"]!="PASS" or st.get("status")!="PASS" or not (manifest.is_file() and qa.is_file()):
            raise ValueError("unverified CAD")
        # Read frozen native QA references. If the exact schema does not match, remain UNKNOWN.
        art=st["artifacts"]; refs=[(manifest,"manifest"),(qa,"glb_qa")]
        if not all(art[k]["sha256"]==digest(path) for path,k in refs):raise ValueError("unverified identity")
        m=json.loads(manifest.read_text("utf-8-sig"));g=json.loads(qa.read_text("utf-8-sig"))
        sz=(root/"receive"/"input.step").stat().st_size
        if not (m["input_sha256"]==st["input_sha256"]==upl["input_sha256"]==digest(root/"receive"/"input.step") and g["status"]=="PASS"):raise ValueError("source or GLB QA mismatch")
        n=len(m["nodes"]);t=sum(row["triangles"] for row in m["mesh_inventory"].values())
        return Features("VIDEO",sz,n,t,True,STANDARD,True)
    except (OSError,ValueError,KeyError,TypeError):return Features("VIDEO",profile=STANDARD,sandbox_tmp_verified=True)
class CandidateLease(ActiveLease):
    def __init__(self,gate,permit,work,stop,adapter,job,attempt):
        super().__init__(gate,permit,work,stop); self.adapter,self.job,self.attempt=adapter,job,attempt
        self._wait_since=None
    def before_stage(self):
        from production_gate_adapter import StagePressureHold
        state=self.adapter.before_stage(self.job,self.attempt,self.permit)
        if state.allow_new_stage:
            self._wait_since=None
        elif self.writers_exited() and state.reason not in ("own_budget_exceeded_no_publication","artifact_attribution_disagreement"):
            now=time.monotonic()
            if self._wait_since is None:self._wait_since=now
            elif now-self._wait_since>=90:
                # Between bounded stages only. Never cancel Blender/FFmpeg while it is writing.
                raise StagePressureHold("IVA12_DEFERRED_AT_SAFE_STAGE_BOUNDARY:"+state.reason)
        return state
def build(gate,owner):
    # Release bundle ships no qualified reduction; explicit reviewed calibration set only.
    from resource_autonomy12 import Observation
    raw=SRC.joinpath("resource-calibration12.json").read_bytes()
    if hashlib.sha256(raw).hexdigest()!="c6e0f94ae2a13ec871a3d113e11977cab29ec3fd2dc4d94907fca7554274fc0f":raise WorkerGateRequired("calibration bank not the reviewed build")
    bank=json.loads(raw)
    if bank["schema"]!=1 or bank["scope"]!=SCOPE:raise WorkerGateRequired("wrong calibration scope")
    observations=[Observation(**{**item,"profile":tuple(item["profile"])}) for item in bank["approved_observations"]]
    return CandidateAdmission(gate,owner,windows_candidate_sample,profile=Profile(observations),scope=SCOPE)

from contextlib import contextmanager
from dual_disk_budget import Lane
from production_gate_adapter import active_stage_gate
@contextmanager
def candidate_slot(scheduler,work,job,lane,attempt,blocking):
    if attempt is None:raise WorkerGateRequired("candidate requires canonical attempt")
    adapter=scheduler.autonomy12
    feat=feature(work,job,lane);forecast=adapter._profile.forecast(feat)
    try:
        while not scheduler.stop.is_set():
            if reason:=admission_hold(scheduler,lane,forecast.disk.d):
                scheduler._note_gate_hold(lane,job,reason["reason"])
                if not blocking:break
                scheduler.stop.wait(.50)
                continue
            result=adapter.request(job,attempt,Lane(lane.upper()),feat,enqueue=blocking)
            if result.permit is not None:
                active=CandidateLease(scheduler.dual_gate,result.permit,work,scheduler.stop,adapter,job,attempt)
                scheduler.journal.write(lane,"candidate12_admit",job=job,attempt=attempt,grade=forecast.grade,
                    max_future_d=forecast.disk.d,method=forecast.method,initial_verified_credit=0)
                try:
                    decision=active.before_stage()
                    if not decision.allow_new_stage or scheduler.stop.is_set():
                        scheduler._note_gate_hold(lane,job,decision.reason)
                        # No native writer happened. Return the unspent queue item to the caller.
                        adapter.abandon_unstarted(job,attempt,result.permit,writers_exited=active.writers_exited)
                        active=None
                        yield False
                        return
                    with scheduler._resource_note_lock:scheduler._resource_notes.pop((lane,job),None)
                    token=active_stage_gate.set(active)
                    try:yield True
                    finally:active_stage_gate.reset(token)
                    return
                finally:
                    if active is not None and active.writers_exited():
                        adapter.finish(job,attempt,result.permit,writers_exited=active.writers_exited)
                        scheduler.journal.write(lane,"candidate12_release",job=job,attempt=attempt,remaining_future_d=0)
                    elif active is not None:
                        from upload_variants import save_retry
                        save_retry(work/"dual-volume-writer-hold.json",{"schema":1,"job":job,"lane":lane,
                            "attempt":attempt,"requires_writer_reconciliation":True})
            scheduler._note_gate_hold(lane,job,result.reason)
            if not blocking:break
            scheduler.stop.wait(.25)
        yield False
    finally:adapter.withdraw(job,attempt)


def admission_hold(scheduler,lane,forecast_bytes=None):
    from dual_disk_budget import GIB
    from urllib.request import urlopen
    # Independent candidate controllers do not share reservation locks with 5340.
    # A live real writer or an unobservable production peer must not start a second heavy lane.
    try:
        h=windows_candidate_sample();native=scheduler.dual_gate.public_status()
        if forecast_bytes is None:forecast_bytes=24*GIB
        if type(forecast_bytes) is not int or not 0<forecast_bytes<=24*GIB:raise ValueError("invalid reviewed forecast")
        future=native.get("active_reserved_bytes")
        ingress=native.get("upload_reserved_bytes")
        if any(type(x) is not int or x<0 for x in (future,ingress)):raise ValueError("unknown reservation")
        if h["c_free"]<25*GIB or h["d_free"]<32*GIB or h["ram_free"]<max(2*GIB,.15*h["ram_total"]):
            reason="HOST_FLOOR_OR_RAM"
        elif h["d_free"]-future-ingress-forecast_bytes<32*GIB:
            reason="PROJECTED_D_BELOW_32_GIB_WITH_FALLBACK"
        else:
            with urlopen("http://127.0.0.1:5340/api/production-state",timeout=2) as resp:peer=json.load(resp)
            if peer.get("pid")!=31820 or not all(k in peer for k in ("active_workers","active_uploads","video_lease","cad_lease")):raise ValueError("unknown peer")
            if any(peer.get(k) for k in ("active_workers","active_uploads","cad_lease","video_lease","writer_handoff_hold","cad_pending","video_plans","video_live","cad_unfinished","video_unfinished")):
                reason="REAL_PRODUCTION_HAS_OWNERSHIP"
            else:return None
    except (ValueError,KeyError,OSError,TypeError):reason="UNVERIFIED_HOST_OR_PEER"
    return {"code":"CANDIDATE_ADMISSION_HOLD","lane":lane,"reason":reason,
            "retryable":True,"message":"当前候选任务不会开始处理；未接收或写入上传文件。"}
