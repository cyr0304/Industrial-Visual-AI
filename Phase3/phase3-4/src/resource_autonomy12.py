"""IVA12 candidate admission adapter. No production service, filesystem or HTTP mutation."""
from collections import OrderedDict
from dataclasses import dataclass
from threading import RLock
from time import monotonic
import re
from dual_disk_budget import Bytes, Lane, Admission, C_WARN, D_WARN, D_KEEP
from production_gate_adapter import GateAdmission, Pressure, StageDecision

GIB=1<<30
FALLBACK=24*GIB
HEX=re.compile(r"[a-f0-9]{64}")
ID=re.compile(r"[a-zA-Z0-9_-]{1,96}")
STANDARD=(1280,720,30,600,"BLENDER_WORKBENCH","libx264:fast:crf18:lookahead30")
CAD_STANDARD=("CAD_OCP","BLENDER_EXPORT")
DISK_MIN={"S":6*GIB,"M":8*GIB}
RAM_MIN={"CAD":1*GIB,"VIDEO":2*GIB}


@dataclass(frozen=True)
class Features:
    lane: str
    step_bytes: int | None = None
    instances: int | None = None
    triangles: int | None = None
    geometry_verified: bool = False
    profile: tuple = ()
    sandbox_tmp_verified: bool = False

    @property
    def grade(self):
        v=(self.step_bytes,self.instances,self.triangles)
        if self.geometry_verified is not True or not all(type(x) is int and x>0 for x in v):
            return "U"
        if self.lane=="VIDEO" and self.profile!=STANDARD or self.lane=="CAD" and self.profile!=CAD_STANDARD:
            return "U"
        if v[0]<=128*1024 and v[1]==1 and v[2]<=20_000:
            return "S"
        if v[0]<=2*1024*1024 and v[1]<=128 and v[2]<=150_000:
            return "M"
        return "L"


@dataclass(frozen=True)
class Observation:
    # geometry_id must come from a canonical geometry identity, not just a retry, filename,
    # STEP SHA, output hash, config fingerprint or Job/Attempt label.
    geometry_id: str
    grade: str
    lane: str
    profile: tuple
    success: bool
    allocated_peak: int | None
    ram_peak: int | None
    coverage: str
    outcome: str = "NORMAL"
    vram_peak: int | None = None


@dataclass(frozen=True)
class Forecast:
    disk: Bytes
    ram: int
    gpu: int | None
    grade: str
    independent_count: int
    qualified_count: int
    method: str


class Profile:
    def __init__(self, observations=()):
        self.observations=tuple(observations)

    def forecast(self, features):
        group={}
        for row in self.observations:
            if (row.grade,row.lane,row.profile)!=(features.grade,features.lane,features.profile):
                continue
            if isinstance(row.geometry_id,str) and HEX.fullmatch(row.geometry_id):
                group.setdefault(row.geometry_id,[]).append(row)
        qualified=[]
        for rows in group.values():
            valid=[r for r in rows
                   if r.coverage=="NATIVE_COMPLETE_OWNED_PEAK"
                   and type(r.allocated_peak) is int and r.allocated_peak>0
                   and type(r.ram_peak) is int and r.ram_peak>0]
            if any(r.success is True and r.outcome in ("NORMAL","RETRY") for r in valid):
                qualified.append(valid)
        fail_retry=any({"ENCODE_FAILURE","RETRY"}<={r.outcome for r in rs} for rs in qualified)
        eligible=(features.grade in DISK_MIN and len(qualified)>=3 and features.sandbox_tmp_verified is True
                  and (features.lane=="CAD" or fail_retry))
        if not eligible:
            return Forecast(Bytes(0,FALLBACK),RAM_MIN[features.lane],None,features.grade,
                            len(group),len(qualified),"FIXED_FALLBACK")
        rows=[r for rs in qualified for r in rs]
        # Follow the worst measured attempt, not an average of successful outputs.
        d=max(DISK_MIN[features.grade],2*max(r.allocated_peak for r in rows)+(1<<29))
        ram=max(RAM_MIN[features.lane],(3*max(r.ram_peak for r in rows)+1)//2)
        # Unknown per-app VRAM remains unknown; host aggregate is not eligible here.
        gpu=max(r.vram_peak for r in rows) if all(type(r.vram_peak) is int and r.vram_peak>0 for r in rows) else None
        if d>FALLBACK:
            return Forecast(Bytes(0,d),ram,gpu,features.grade,len(group),len(qualified),"OVERSIZE_REJECT")
        return Forecast(Bytes(0,d),ram,gpu,features.grade,len(group),len(qualified),"CALIBRATED_CANDIDATE")


@dataclass(frozen=True)
class ObservedUse:
    # Trust boundary: only a qualified common ledger adapter may emit these objects.
    # credit must be current additional allocation from the private attempt baseline.
    job: str
    attempt: str
    volume_credit: Bytes
    sample_monotonic: float
    confidence: str
    disagreement: bool = False


class CandidateAdmission:
    """One scheduler for the two native worker lanes, with a shared FIFO and native gate.

    Instantiate only inside an isolated candidate controller (not from POST data). All heavy
    starts for that controller must call it. The existing ProductionGate remains the native
    lease owner and atomically covers ingress. An operator must independently prove all
    exiting writers before releasing; a crash never makes an unresolved lease reusable.
    """
    def __init__(self, gate, owner_token, sampler, profile=None, *, scope, permit_mixed=False, clock=monotonic):
        if scope!="IVA12_ISOLATED_CANDIDATE":
            raise ValueError("candidate scope required")
        self._gate=gate
        self._token=owner_token
        self._sample=sampler
        self._profile=profile or Profile()
        self._mixed=permit_mixed is True
        self._clock=clock
        self._lock=RLock()
        self._queue=OrderedDict()
        self._active={}
        self._seen=set()
        self._fault=set()

    def _host(self):
        # Fresh sampler supplies C/D free bytes and physical RAM availability, not commitment.
        host=self._sample()
        for k in ("c_free","d_free","ram_free","ram_total"):
            if type(host[k]) is not int or host[k]<0:
                raise ValueError("unavailable host probe")
        if not 0<host["ram_free"]<=host["ram_total"]:
            raise ValueError("incoherent RAM probe")
        return host

    def request(self, job, attempt, lane, features=None, *, enqueue=True):
        if not isinstance(lane,Lane) or not all(isinstance(v,str) and ID.fullmatch(v) for v in (job,attempt)):
            raise ValueError("invalid candidate lease identity")
        f=features or Features(lane.value)
        if f.lane!=lane.value:
            raise ValueError("feature lane mismatch")
        key=(job,attempt)
        with self._lock:
            def decision(code,reason):
                return GateAdmission(code,reason,Pressure.UNKNOWN,None)
            self._expire_credit()
            if key in self._seen:
                return decision(Admission.REJECT,"attempt_already_started")
            try:
                host=self._host()
            except (OSError,TypeError,ValueError,KeyError):
                return decision(Admission.REJECT,"host_probe_unavailable")
            if (host["c_free"]<C_WARN or host["d_free"]<D_KEEP
                    or host["ram_free"]<max(GIB,host["ram_total"]//10)):
                self._queue.pop(key,None)
                return decision(Admission.REJECT,"critical_host_floor")
            if self._fault:
                return decision(Admission.WARNING,"artifact_disagreement_or_overrun_hold")
            prediction=self._profile.forecast(f)
            if prediction.method=="OVERSIZE_REJECT":
                self._queue.pop(key,None)
                return decision(Admission.REJECT,"own_predicted_usage_exceeds_safe_limit")
            if not enqueue and self._queue:
                return decision(Admission.WARNING,"queued_writer_precedes_nonblocking_request")
            # Different workers can poll repeatedly, but only the FIFO head can acquire.
            if enqueue:
                queued=(lane,f)
                if self._queue.setdefault(key,queued)!=queued:
                    raise ValueError("queued attempt changed parameters")
                if next(iter(self._queue))!=key:
                    return decision(Admission.WARNING,"fifo_wait")
            if self._active:
                if any(active_key[0]==job or a[0] is lane for active_key,a in self._active.items()):
                    return decision(Admission.WARNING,"same_lane_or_job_serial")
                if not self._mixed or host["d_free"]<D_WARN or not host.get("c_writer_source_clear",False):
                    return decision(Admission.WARNING,"mixed_concurrency_not_qualified")
                projections=[a[1] for a in self._active.values()]+[prediction]
                if any(p.method!="CALIBRATED_CANDIDATE" for p in projections):
                    return decision(Admission.WARNING,"uncalibrated_serial_fallback")
                if host["ram_free"]-sum(p.ram for p in projections)<max(2*GIB,host["ram_total"]*15//100):
                    return decision(Admission.WARNING,"mixed_ram_headroom")
                # Per-app VRAM unknown or WDDM device aggregates only: no mixed admission.
                vg=next((p.gpu for p in projections if p.gpu is not None),None)
                separate_gpu=[p.gpu for p in projections]
                if any(p is None for p in separate_gpu) or type(host.get("vram_free")) is not int or sum(separate_gpu)+512*1024**2>host["vram_free"]:
                    return decision(Admission.WARNING,"mixed_vram_headroom_unproven")
            result=self._gate.try_start(job,lane,prediction.disk,owner_token=self._token)
            if result.permit is not None:
                self._queue.pop(key,None)
                self._seen.add(key)
                self._active[key]=(lane,prediction,result.permit,0)
            return result

    def _expire_credit(self):
        now=self._clock()
        for key,(lane,prediction,permit,observed_at) in list(self._active.items()):
            if observed_at>0 and (now<observed_at or now-observed_at>2):
                self._gate.revoke_allocation_credit(permit)
                self._active[key]=(lane,prediction,permit,-observed_at)

    def before_stage(self, job, attempt, permit):
        with self._lock:
            self._expire_credit()
            key=(job,attempt)
            if self._active[key][2] is not permit:
                raise ValueError("foreign or stale lease")
            if key in self._fault:
                native=self._gate.before_new_stage(permit)
                return StageDecision(False,"artifact_attribution_disagreement",native.health)
            return self._gate.before_new_stage(permit)

    def withdraw(self,job,attempt):
        # Called on queued task cancellation or controller shutdown. Active jobs are not changed.
        with self._lock:
            return self._queue.pop((job,attempt),None) is not None

    def refresh(self, job, attempt, permit, observation, *, now):
        # Invalid/missing/stale evidence revokes credit; cross-owner conflicts also latch.
        key=(job,attempt)
        with self._lock:
            lane,prediction,current,last=self._active[key]
            if current is not permit:
                raise ValueError("foreign or stale lease")
            if not isinstance(observation,ObservedUse):
                self._active[key]=(lane,prediction,permit,-abs(last))
                return self._gate.revoke_allocation_credit(permit)
            if (observation.job,observation.attempt)!=key or observation.disagreement:
                self._fault.add(key)
                return self._gate.revoke_allocation_credit(permit)
            if (observation.confidence!="QUALIFIED" or not isinstance(observation.volume_credit,Bytes)
                or not abs(last)<observation.sample_monotonic<=now
                or now-observation.sample_monotonic>2):
                return self._gate.revoke_allocation_credit(permit)
            self._active[key]=(lane,prediction,permit,observation.sample_monotonic)
            if (observation.volume_credit.c>prediction.disk.c or observation.volume_credit.d>prediction.disk.d):
                self._fault.add(key)
            return self._gate.observe_stage(permit,verified_owned=observation.volume_credit)

    def abandon_unstarted(self,job,attempt,permit,*,writers_exited):
        """Internal only: grant was rechecked BEFORE any writer or attempt receipt was started."""
        with self._lock:
            if not callable(writers_exited) or not writers_exited() or (job,attempt) in self._fault:
                raise ValueError("cannot return unresolved pre-admission grant")
            self.finish(job,attempt,permit,writers_exited=writers_exited)
            self._seen.remove((job,attempt))

    def finish(self,job,attempt,permit,*,writers_exited):
        key=(job,attempt)
        with self._lock:
            if self._active[key][2] is not permit or not callable(writers_exited):
                raise ValueError("foreign or stale lease or missing exit probe")
            self._gate.release(permit,writers_exited=writers_exited() is True)
            del self._active[key]
            # Releasing a process is not recovery from inconsistent evidence. Keep the
            # fault latched to prevent more automation until independent reconciliation.


def qualified_allocation(scope, job, attempt, writer_ids, baseline_rows, current_rows, *,
                         volumes, begin, finish, sampled_after,
                         census_complete=False, baseline_complete=False):
    """Compare private baseline and live facts from one bounded, authenticated sampling window.

    This cannot turn historical samples or terminal snapshots into current allocation.
    Missing provenance is UNKNOWN, conflicting identities are a stop-worthy disagreement.
    """
    import hashlib
    from pathlib import PurePosixPath
    unknown=ObservedUse(job,attempt,Bytes(),0,"UNKNOWN")
    conflict=ObservedUse(job,attempt,Bytes(),0,"UNKNOWN",True)
    if not(census_complete is True and baseline_complete is True and writer_ids
           and isinstance(volumes,dict) and 0<len(volumes)<=2
           and set(volumes.values())<={"C","D"} and len(set(volumes.values()))==len(volumes)
           and all(isinstance(v,str) and v for v in volumes)
           and 0<begin<=finish<=sampled_after and sampled_after-begin<=2):
        return unknown

    def reduce(rows, live):
        groups={}
        paths=set()
        for row in rows:
            if (row.get("scope"),row.get("job_id"),row.get("attempt_id"))!=(scope,job,attempt):
                raise ValueError("foreign snapshot owner")
            rel=row["relative_path"]
            if (row.get("schema")!=1 or not isinstance(rel,str) or not rel
                or any(c in rel for c in ("|","\\",":"))
                or rel.startswith("/") or any(p in ("",".","..") for p in rel.split("/"))
                or PurePosixPath(rel).as_posix()!=rel or rel.casefold() in paths):
                raise ValueError("noncanonical or duplicate logical item")
            expected=hashlib.sha256("|".join((scope,job,attempt,rel)).encode()).hexdigest()
            if row["artifact_id"]!=expected:
                raise ValueError("conflicting binding")
            paths.add(rel.casefold())
            vol,fid=row.get("volume_id"),row.get("file_id")
            a,n=row.get("allocated_bytes"),row.get("link_count")
            if vol not in volumes or not isinstance(fid,str) or not fid or type(a) is not int or a<0 or type(n) is not int or n<1:
                raise LookupError("unknown physical attribution")
            if live and (row.get("writer_id") not in writer_ids
                or not (row.get("writer_state")=="ACTIVE"
                    or row.get("writer_state")=="EXIT_VERIFIED" and HEX.fullmatch(row.get("sha256") or ""))):
                raise LookupError("unknown writer")
            groups.setdefault((vol,fid),[]).append((a,n))
        result={}
        for k,v in groups.items():
            if len(set(v))!=1:
                raise ValueError("conflicting physical rows")
            a,n=v[0]
            if n!=len(v):
                raise LookupError("incomplete link census")
            result[k]=a
        return result

    try:
        before=reduce(baseline_rows,False)
        after=reduce(current_rows,True)
    except ValueError:
        return conflict
    except (LookupError,TypeError,AttributeError):
        return unknown
    used={"C":0,"D":0}
    for k,a in after.items():
        used[volumes[k[0]]]+=max(0,a-before.get(k,0))
    return ObservedUse(job,attempt,Bytes(used["C"],used["D"]),sampled_after,"QUALIFIED")


def windows_candidate_sample():
    """Live Windows physical sample; no claim of proven C or per-app VRAM attribution."""
    from production_gate_adapter import windows_host_sample
    h=windows_host_sample()
    return {"c_free":h.disk.c_free,"d_free":h.disk.d_free,
            "ram_free":h.ram_free,"ram_total":h.ram_total}


def strict_native_candidate_sample():
    """Use as ProductionGate's native probe in a candidate for a strict C>=25 gate."""
    from production_gate_adapter import windows_host_sample
    h=windows_host_sample()
    if h.disk.c_free<C_WARN:
        raise OSError("candidate C below 25 GiB")
    return h
