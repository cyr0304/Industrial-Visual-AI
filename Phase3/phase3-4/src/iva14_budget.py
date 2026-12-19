"""IVA14 production budget: synchronous decision before a native writer permit, same fact store as B/C.
The store is the durable owner. An in-memory Quote alone cannot start anything.
"""
from dataclasses import dataclass, replace
from pathlib import Path
from datetime import datetime, timezone
from time import monotonic
import hashlib
import json
import os
import re
import stat
import uuid

from dual_disk_budget import Bytes, Lane, C_WARN, D_WARN, D_KEEP
from resource_autonomy12 import (FALLBACK, STANDARD, Features, Profile, Observation, ObservedUse)
from iva14_budget_telemetry import host_sample, utc
from iva14_budget_disk import census

GIB=1<<30
_PIN="d57fe7310ce6f77378803bab48149ecbc19a7895461fac75bfb8db6161852dce"
_ID=re.compile(r"[A-Za-z0-9_-]{1,128}")
class Hold(RuntimeError):
    """RESOURCE_HOLD or RECOVERY_REQUIRED; never start/release a writer on this result."""


def _id(v):
    if not isinstance(v,str) or not _ID.fullmatch(v):
        raise ValueError("invalid job/attempt identity")
    return v


def _lane(v):
    if isinstance(v,Lane):
        return v.value
    if isinstance(v,str) and v.upper() in ("CAD","VIDEO"):
        return v.upper()
    raise ValueError("unknown lane")


def _bytes(v):
    return type(v) is int and v>=0


def _profile():
    path=Path(__file__).with_name("resource-calibration14.json")
    try:
        raw=path.read_bytes()
        bank=json.loads(raw)
        # Permit a CRLF checkout but never unreviewed calibration data.
        if (hashlib.sha256(raw.replace(b"\r\n",b"\n")).hexdigest()!=_PIN or bank["schema"]!=1
                or bank["scope"]!="IVA14_PRODUCTION"):
            raise ValueError("unreviewed bank")
        return Profile([Observation(**{**x,"profile":tuple(x["profile"])}) for x in bank["approved_observations"]]),"PINNED_14"
    except (OSError,ValueError,TypeError,KeyError):
        return Profile(),"BANK_UNKNOWN_CONSERVATIVE"


def native_features(work,job,lane,*,template=None,tmp_verified=False):
    """Only the known 600-frame showcase can be joined to its CAD QA. Other routes remain U.
    A bank row never substitutes for trustworthy geometry+render profile+temporary route.
    """
    lane=_lane(lane); _id(job)
    if lane=="CAD" or template!="showcase":
        return Features(lane)
    root=Path(work)
    if not root.is_dir():
        return Features(lane)
    rels=[f"cad/{job}/state.json",f"cad/{job}/qa/scene-manifest.json",f"cad/{job}/qa/glb-qa.json",
          f"cad/{job}/receive/input.step",f"upload/{job}/receipt.json"]
    try:
        for rel in rels:
            p=root
            for comp in Path(rel).parts:
                p=p/comp
                st=p.lstat()
                if st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError("aliased facts path")
        # The round-12 geometry classifier verifies the source digest and native CAD QA bindings.
        from candidate_runtime12 import feature
        value=feature(root,job,"video")
        return replace(value,sandbox_tmp_verified=tmp_verified is True)
    except (AttributeError,OSError,KeyError,TypeError,ValueError):
        return Features(lane)


@dataclass(frozen=True)
class Quote:
    job: str
    attempt: str
    lane: str
    decision: str
    reason: str
    forecast: object
    payload: dict
    issued: float


class Budget:
    def __init__(self, store, scope, *, owner, sampler=host_sample):
        if scope not in ("IVA14_PRODUCTION","IVA14_FIXTURE","IVA14_ISOLATED") or not owner or getattr(store,"scope",scope)!=scope or getattr(store,"owner",owner)!=owner:
            raise ValueError("unbound owner or scope")
        self.store,self.scope,self.owner,self.sampler=store,scope,owner,sampler
        self.profile,self.bank=_profile()

    def _key(self,kind,j,a,l,suffix=""):
        return str(uuid.uuid5(uuid.NAMESPACE_URL,json.dumps(
            ["iva14-budget",self.scope,kind,j,a,l,suffix],ensure_ascii=True,separators=(",",":"))))

    def _ev(self,kind,j,a,l,payload,*,suffix="",once=False):
        eid=self._key(kind,j,a,l,suffix)
        if once:
            old=self.store.read("event",eid)
            if old is not None:
                return old
        return self.store.emit({"schema":1,"scope":self.scope,"event_id":eid,"kind":kind,
            "job_id":j,"attempt_id":a,"artifact_id":None,"occurred_utc":utc(),
            "payload":{**payload,"lane":l,"owner":self.owner}})

    def quote(self,job,attempt,lane,features=None,*,ingress_bytes=0):
        _id(job);_id(attempt);ln=_lane(lane);now=monotonic()
        f=features if isinstance(features,Features) and features.lane==ln else Features(ln)
        prediction=self.profile.forecast(f)
        try:
            host=self.sampler()
            keys=("c_free","d_free","ram_free","ram_total")
            if not all(_bytes(host[k]) for k in keys) or not 0<host["ram_free"]<=host["ram_total"]:
                raise ValueError("invalid capacity")
            # A raw timestamp is mandatory for a live decision.
            sample_time=datetime.fromisoformat(host["sample_utc"])
            age=(datetime.now(timezone.utc)-sample_time).total_seconds()
            if age < -0.25 or age>3:
                raise ValueError("stale capacity")
        except (OSError,TypeError,KeyError,ValueError,RuntimeError,AttributeError):
            host=None
        p={"sample_utc":None if host is None else host.get("sample_utc"),"resources":host,
           "source":prediction.method,"calibration_bank":self.bank,"grade":prediction.grade,
           "independent_bank_models":prediction.independent_count,"qualified_bank_models":prediction.qualified_count,
           "future_c_bytes":prediction.disk.c,"future_d_bytes":prediction.disk.d,
           "ingress_bytes":ingress_bytes if _bytes(ingress_bytes) else None,
           "gpu_gate":"SERIAL_ONLY; UNKNOWN per-PID GPU is not proof for concurrency"}
        def out(code,why):
            return Quote(job,attempt,ln,code,why,prediction,{**p,"decision":code,"reason":why},now)
        if host is None:return out("REJECT","HOST_UNKNOWN")
        if not _bytes(ingress_bytes):return out("DEFER","INGRESS_UNKNOWN")
        if prediction.method=="OVERSIZE_REJECT":return out("REJECT","PREDICTED_OVER_WRITER_CAP")
        c,d,ram,total=(host[k] for k in ("c_free","d_free","ram_free","ram_total"))
        if c<C_WARN or d<D_KEEP:return out("REJECT","ACTUAL_DISK_FLOOR")
        if ram<=GIB or ram*10<=total:return out("REJECT","PHYSICAL_RAM_CRITICAL")
        if ln=="VIDEO" and (ram<=2*GIB or ram*100<=15*total):return out("DEFER","PHYSICAL_RAM_WARNING")
        try:
            outstanding=self.store.list_resources(active_only=True)
            if not isinstance(outstanding,(list,tuple)):
                raise ValueError("unknown reservations")
            old=self.store.read("resource",(job,attempt,ln))
        except Exception:
            return out("DEFER","LEDGER_UNAVAILABLE")
        if outstanding:
            return out("DEFER","SERIAL_ACTIVE_OR_UNRECONCILED_RESERVATION")
        if old is not None:return out("REJECT","ATTEMPT_ALREADY_CLAIMED")
        p.update(projected_c_bytes=c-prediction.disk.c,projected_d_bytes=d-ingress_bytes-prediction.disk.d)
        if p["projected_c_bytes"]<C_WARN or p["projected_d_bytes"]<D_KEEP:
            return out("DEFER","FUTURE_BUDGET_DOES_NOT_FIT")
        if ln=="VIDEO" and d<D_WARN:return out("DEFER","D_WARNING")
        if prediction.gpu is not None:
            gpu=(host.get("gpu") or {}).get("gpu_free_bytes")
            if not _bytes(gpu) or gpu<prediction.gpu+(512<<20):
                return out("DEFER","GPU_HEADROOM_UNAVAILABLE")
        return out("ACCEPT","FIT_SERIAL")

    def record_decision(self,quote,*,result=None,reason=None):
        p={**quote.payload,"effective_decision":result or quote.decision,"effective_reason":reason or quote.reason}
        # Non-claim decision is diagnostics only: never invent a reservation on SHADOW/DEFER/REJECT.
        return self._ev("RESOURCE_DECISION",quote.job,quote.attempt,quote.lane,p,
                        suffix=":".join((p["effective_decision"],p["effective_reason"],p["source"])),once=True)

    def claim(self,quote):
        if not isinstance(quote,Quote) or quote.decision!="ACCEPT" or not 0<=monotonic()-quote.issued<=3:
            raise Hold("RESOURCE_HOLD: no current accepted quote")
        eid=self._key("RESOURCE_CLAIM",quote.job,quote.attempt,quote.lane)
        prior=self.store.read("event",eid)
        if prior is not None:
            raise Hold("CONFLICT: native writer must not start twice for a single Attempt")
        return self._ev("RESOURCE_CLAIM",quote.job,quote.attempt,quote.lane,
                        {**quote.payload,"remaining_c_bytes":quote.forecast.disk.c,"remaining_d_bytes":quote.forecast.disk.d,
                         "writer_pid":os.getpid(),"process_birth_source":"resources.process_memory.service",
                         "baseline_disk":census(getattr(self.store,"work",None),quote.job,quote.attempt,quote.lane),
                         "measurement_origin":"FORECAST","stage":"CLAIM"})

    def sample(self,job,attempt,lane,*,stage,observation=None,allocation=None,sample_id=None):
        _id(job);_id(attempt);ln=_lane(lane)
        raw=self.store.read("event",self._key("RESOURCE_CLAIM",job,attempt,ln))
        if not raw:raise Hold("RECOVERY_REQUIRED: no durable claim")
        if self.store.read("event",self._key("RESOURCE_RELEASE",job,attempt,ln)):raise Hold("STALE_LEASE")
        original=raw["payload"]
        if original.get("owner")!=self.owner:raise Hold("STALE_LEASE: foreign controller")
        cap=Bytes(original["future_c_bytes"],original["future_d_bytes"])
        now=monotonic()
        credit=Bytes()
        known=False
        if observation is not None:
            if not isinstance(observation,ObservedUse) or (observation.job,observation.attempt)!=(job,attempt) or observation.disagreement:
                raise Hold("RECOVERY_REQUIRED: conflicting attribution")
            if observation.confidence=="QUALIFIED" and 0<=now-observation.sample_monotonic<=2:
                credit=observation.volume_credit;known=True
        if credit.c>cap.c or credit.d>cap.d:raise Hold("RESOURCE_HOLD: owned allocation exceeds reservation")
        try:
            h=self.sampler()
        except (OSError,RuntimeError,TypeError,ValueError):h=None
        if allocation is None:
            allocation=census(getattr(self.store,"work",None),job,attempt,ln)
        base=original.get("baseline_disk") or {}
        def growth(field):
            old=base.get(field);new=allocation.get(field)
            return new-old if _bytes(old) and _bytes(new) else None
        metrics={"disk_growth_from_claim_bytes":growth("allocated_distinct_bytes"),
                 "temporary_growth_from_claim_bytes":growth("temporary_allocated_bytes")}
        previous=self.store.read("resource",(job,attempt,ln)) or {}
        stage_peaks=dict(previous.get("sampled_stage_peaks") or {})
        key=str(stage)
        peak=dict(stage_peaks.get(key) or {})
        if key not in stage_peaks and len(stage_peaks)>=128:
            key="OTHER_STAGES"
            peak=dict(stage_peaks.get(key) or {})
        for x in (h or {}).get("process_memory",[]):
            role=x.get("role")
            if role not in ("blender","ffmpeg","ffprobe","python_or_ocp","service","other_descendant"):continue
            r=peak.setdefault(role,{})
            for k in ("working_set_bytes","private_bytes"):
                val=x.get(k)
                if _bytes(val):r[k]=max(r.get(k,0),val)
        stage_peaks[key]=peak
        remain=cap.remaining(credit)
        stamp=utc()
        p={"measurement_origin":"SAMPLED_IN_STAGE","stage":str(stage),"sample_utc":stamp,"resources":h,
           "remaining_c_bytes":remain.c,"remaining_d_bytes":remain.d,
           "verified_growth_c_bytes":credit.c if known else None,"verified_growth_d_bytes":credit.d if known else None,
           "allocation":allocation,**metrics,"sampled_stage_peaks":stage_peaks,
           "stage_peak_scope":"sample maxima of individually observed live PIDs by role; not complete interval peaks",
           "credit_coverage":"QUALIFIED_CURRENT" if known else "UNKNOWN_NO_CREDIT",
           "actual_reclaimed_bytes":None}
        return self._ev("RESOURCE_SAMPLE",job,attempt,ln,p,suffix=str(stage)+":"+(sample_id or str(uuid.uuid4())))

    def reconcile(self,job,attempt,lane,*,probe):
        """Restart: release only with native evidence for the original PID birth and *all* writers incl. children.
        An absent OS PID alone, timeout, memory drop or missing process list is not affirmative proof.
        """
        _id(job);_id(attempt);ln=_lane(lane)
        rec=self.store.read("resource",(job,attempt,ln))
        if not rec or rec.get("active") is not True:return "NO_OPEN_RESERVATION"
        proof=probe(dict(rec)) if callable(probe) else None
        if not isinstance(proof,dict) or proof.get("owner")!=rec.get("owner") or not all(
              proof.get(k) is True for k in ("pid_birth_verified","all_writers_exited","no_inflight_write","native_controller_fenced")):
            raise Hold("RECOVERY_REQUIRED: missing native identity/tree/fencing proof")
        return self._ev("RESOURCE_RELEASE",job,attempt,ln,{"remaining_c_bytes":0,"remaining_d_bytes":0,
            "sample_utc":utc(),"stage":"RECOVERY","original_owner":rec.get("owner"),"native_reconciliation":proof,
            "release_reason":"reconciled_verified_writer_exit","actual_reclaimed_bytes":None,"writers_exited":True})

    def release(self,job,attempt,lane,*,writers_exited,reason="verified_writer_exit"):
        _id(job);_id(attempt);ln=_lane(lane)
        if writers_exited is not True:raise Hold("RECOVERY_REQUIRED: writer exit not proven")
        prior=self.store.read("event",self._key("RESOURCE_RELEASE",job,attempt,ln))
        if prior is not None:return prior  # no open writer permission is ever granted on replay
        claim=self.store.read("event",self._key("RESOURCE_CLAIM",job,attempt,ln))
        if not claim or claim["payload"].get("owner")!=self.owner:
            raise Hold("RECOVERY_REQUIRED: missing/foreign claim; reconcile before explicit release")
        return self._ev("RESOURCE_RELEASE",job,attempt,ln,{"remaining_c_bytes":0,"remaining_d_bytes":0,
                "sample_utc":utc(),"stage":"RELEASE","release_reason":reason,
                "actual_reclaimed_bytes":None,"writers_exited":True})
