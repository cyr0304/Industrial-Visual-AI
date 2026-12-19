"""Standalone IVA controller prototype. No imports from or writes to an IVA checkout."""
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import math
import os
import shutil
from threading import RLock
import time

from dual_disk_budget import Admission, Bytes, C_WARN, D_KEEP, Decision, DualDiskBudget
from dual_disk_budget import GIB, JobHealth, Lane, Lease, Pressure, Sample, Status


@dataclass(frozen=True)
class RamLimits:
    warning_bytes: int=2*GIB
    warning_pct: float=15.0
    critical_bytes: int=GIB
    critical_pct: float=10.0

    def __post_init__(self):
        if (type(self.warning_bytes) is not int or type(self.critical_bytes) is not int
            or not 0<self.critical_bytes<self.warning_bytes
            or type(self.warning_pct) not in (float,int) or type(self.critical_pct) not in (float,int)
            or not 0<self.critical_pct<self.warning_pct<100):
            raise ValueError("Invalid physical-RAM guard configuration")

    @classmethod
    def from_policy(cls,cfg):
        def gib(key):
            value=cfg[key]
            if type(value) not in (int,float) or not math.isfinite(value) or value<=0:
                raise ValueError("Invalid configured RAM GiB")
            return math.ceil(value*GIB)
        return cls(gib("memory_warning_gib"),cfg["memory_warning_pct"],
                   gib("memory_critical_gib"),cfg["memory_critical_pct"])

    def level(self,avail,total):
        if avail<=self.critical_bytes or 100*avail<=self.critical_pct*total:
            return Pressure.CRITICAL
        if avail<=self.warning_bytes or 100*avail<=self.warning_pct*total:
            return Pressure.WARNING
        return Pressure.NORMAL


@dataclass(frozen=True)
class HostSample:
    disk: Sample
    ram_free: int
    ram_total: int

    def __post_init__(self):
        if (not isinstance(self.disk,Sample) or type(self.ram_free) is not int or type(self.ram_total) is not int
            or not 0<=self.ram_free<=self.ram_total or not self.ram_total):
            raise ValueError("Invalid host physical sample")


def windows_host_sample():
    """Read available-to-process bytes on real distinct local C/D volumes and physical memory."""
    if os.name!="nt":
        raise OSError("This production profile requires Windows C/D volume probes")
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    k.GetVolumeNameForVolumeMountPointW.argtypes=[ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_uint32]
    k.GetVolumeNameForVolumeMountPointW.restype=ctypes.c_int
    points=("C:\\","D:\\")
    volumes=[]
    for drive in points:
        v=ctypes.create_unicode_buffer(128)
        if not k.GetVolumeNameForVolumeMountPointW(drive,v,len(v)):
            raise ctypes.WinError(ctypes.get_last_error())
        volumes.append(v.value.casefold())
    if not all(volumes) or len(set(volumes))!=2:
        raise OSError("C and D are not independently measurable volumes")
    c,d=(shutil.disk_usage(root).free for root in points)

    class Mem(ctypes.Structure):
        _fields_=[("length",ctypes.c_uint32),("load",ctypes.c_uint32)]+[
            (nm,ctypes.c_uint64) for nm in ("total","free","page_total","page_free",
                                           "virtual_total","virtual_free","extended_virtual_free")]
    mb=Mem()
    mb.length=ctypes.sizeof(mb)
    k.GlobalMemoryStatusEx.argtypes=[ctypes.POINTER(Mem)]
    k.GlobalMemoryStatusEx.restype=ctypes.c_int
    if not k.GlobalMemoryStatusEx(ctypes.byref(mb)):
        raise ctypes.WinError(ctypes.get_last_error())
    return HostSample(Sample(c,d,time.perf_counter()),mb.free,mb.total)


@dataclass(frozen=True)
class Permit:
    lease: Lease


@dataclass(frozen=True)
class GateAdmission:
    code: Admission
    reason: str
    ram: Pressure
    resource: Status|None
    permit: Permit|None=None
    projected_c: int|None=None
    projected_d: int|None=None


@dataclass(frozen=True)
class GateHealth:
    disk: JobHealth
    ram: Pressure


@dataclass(frozen=True)
class StageDecision:
    allow_new_stage: bool
    reason: str
    health: GateHealth


class ProductionGate:
    """Hold a single adapter per already-exclusively-owned controller.

    The owner identity is only an in-process guard. This file does not create a
    production controller, route existing direct CLI writers, invoke subprocesses,
    apply OS settings or stop a stage. Do not offer direct CLI start admission
    unless it shares the same controller accounting across the actual writer fence.
    """
    def __init__(self,probe=None,ram_thresholds=None,*,owner_token=None):
        self._host=probe if probe is not None else windows_host_sample
        self._ram=ram_thresholds if ram_thresholds is not None else RamLimits()
        if not callable(self._host) or not isinstance(self._ram,RamLimits):
            raise ValueError("Invalid host probe or physical-memory thresholds")
        self._owner=owner_token
        self._latch=RLock()
        self._latest=None
        self._disk=DualDiskBudget(self._disk_sample)
        self._permits={}
        self._managed=set()
        self._ingress={}
        self._next_ingress=0

    def _disk_sample(self):
        return self._latest.disk if self._latest is not None else None

    def _refresh(self):
        try:
            h=self._host()
            if not isinstance(h,HostSample):raise ValueError("Incomplete physical snapshot")
            self._latest=h
            return self._ram.level(h.ram_free,h.ram_total)
        except (OSError,ValueError,RuntimeError,OverflowError,TypeError,AttributeError):
            self._latest=None
            return Pressure.UNKNOWN

    def _ingress_total(self):
        return sum(p.count for p in self._ingress.values())

    def preview(self,lane):
        if not isinstance(lane,Lane):raise ValueError("Expected typed lane")
        with self._latch:
            ram=self._refresh()
            d=self._disk.status()
            if ram in (Pressure.UNKNOWN,Pressure.CRITICAL) or d.sample is None:
                return GateAdmission(Admission.REJECT,"ram_or_host_critical_or_unknown",ram,d)
            if Pressure.CRITICAL in (d.c,d.d):
                return GateAdmission(Admission.REJECT,"volume_critical",ram,d)
            if lane is Lane.VIDEO and Pressure.WARNING in (d.c,d.d,ram):
                return GateAdmission(Admission.WARNING,"video_deferred_at_resource_warning",ram,d)
            return GateAdmission(Admission.ACCEPT,"host_admission_available",ram,d)

    def try_ingress(self,count,*,owner_token=None):
        """Transient upload-byte lease; shared volume ledger but not a heavy-worker slot."""
        if self._owner is None or owner_token is not self._owner:
            return None,GateAdmission(Admission.REJECT,"controller_authority_required",Pressure.UNKNOWN,None)
        if type(count) is not int or not 0<count<=16*(1<<20):
            raise ValueError("Invalid bounded input size")
        with self._latch:
            pre=self.preview(Lane.CAD)
            if pre.code is not Admission.ACCEPT:return None,pre
            live=self._ingress_total()
            d=pre.resource
            projected=d.sample.d_free-d.reserved.d-live-count-INGRESS_PAD
            if projected<D_KEEP:
                return None,GateAdmission(Admission.REJECT,"projected_d_below_reserve",pre.ram,d,
                                          projected_d=projected)
            if len(self._ingress)>=MAX_INGRESS:
                return None,GateAdmission(Admission.WARNING,"upload_writers_busy",pre.ram,d,
                                          projected_d=projected)
            self._next_ingress+=1
            permit=IngressPermit(count+INGRESS_PAD,self._next_ingress)
            self._ingress[permit.epoch]=permit
            return permit,pre

    def check_ingress(self,permit,count):
        with self._latch:
            if (not isinstance(permit,IngressPermit) or self._ingress.get(permit.epoch) is not permit
                or count+INGRESS_PAD!=permit.count):
                raise WorkerGateRequired("Unreserved upload write")
            pre=self.preview(Lane.CAD)
            if pre.code is not Admission.ACCEPT:return pre
            d=pre.resource
            projected=d.sample.d_free-d.reserved.d-self._ingress_total()
            if projected<D_KEEP:
                return GateAdmission(Admission.REJECT,"projected_d_below_reserve",pre.ram,d,
                                     projected_d=projected)
            return pre

    def close_ingress(self,permit):
        with self._latch:
            if not isinstance(permit,IngressPermit) or self._ingress.get(permit.epoch) is not permit:
                raise WorkerGateRequired("Stale upload reservation")
            del self._ingress[permit.epoch]

    def lifecycle_counts(self):
        with self._latch:
            lanes={p.lease.lane for p in self._permits.values()}
            return {"active_workers":len(self._permits),"active_uploads":len(self._ingress),
                    "cad_lease":Lane.CAD in lanes,"video_lease":Lane.VIDEO in lanes}

    def public_status(self):
        with self._latch:
            cad=self.preview(Lane.CAD)
            d=cad.resource
            severity=(Pressure.UNKNOWN,Pressure.CRITICAL,Pressure.WARNING,Pressure.NORMAL)
            display=next(v for v in severity if v in (d.c,d.d))
            r={"memory":cad.ram.value,"disk":display.value,"disk_c":d.c.value,"disk_d":d.d.value,
               "c_falling":d.c_falling,"cad":cad.code==Admission.ACCEPT and "ACCEPT" or "REJECT",
               "video":"ACCEPT","pressure_observed":d.sample is not None,"dual_volume":True,
               "early_warning":False,"legacy_floor":False}
            if cad.code is not Admission.ACCEPT:r["video"]="REJECT"
            elif Pressure.WARNING in (cad.ram,d.c,d.d):r["video"]="DEFER"
            if d.sample is not None:
                r.update(c_free_bytes=d.sample.c_free,d_free_bytes=d.sample.d_free,
                         disk_free=d.sample.d_free,active_reserved_bytes=d.reserved.d,
                         upload_reserved_bytes=self._ingress_total())
            return r

    def try_start(self,job,lane,forecast,*,owner_token=None):
        if self._owner is None or owner_token is not self._owner:
            # No capacity disclosure and no token bypass from unowned entry points.
            return GateAdmission(Admission.REJECT,"controller_authority_required",Pressure.UNKNOWN,None)
        if not isinstance(lane,Lane) or not isinstance(forecast,Bytes):
            raise ValueError("Expected typed lane and byte budget")
        with self._latch:
            ram=self._refresh()
            if ram is Pressure.UNKNOWN or ram is Pressure.CRITICAL:
                return GateAdmission(Admission.REJECT,"ram_or_host_critical_or_unknown",ram,self._disk.status())
            if ram is Pressure.WARNING and lane is Lane.VIDEO:
                disk=self._disk.status()
                if Pressure.CRITICAL in (disk.c,disk.d) or disk.sample is None:
                    return GateAdmission(Admission.REJECT,"volume_critical_or_unknown",ram,disk)
                return GateAdmission(Admission.WARNING,"video_deferred_at_ram_warning",ram,disk)
            ingress=self._ingress_total()
            if ingress:
                stat=self._disk.status()
                if stat.sample is not None and stat.sample.d_free-stat.reserved.d-ingress-forecast.d<D_KEEP:
                    return GateAdmission(Admission.REJECT,"projected_d_below_reserve_with_uploads",ram,stat,
                                         projected_d=stat.sample.d_free-stat.reserved.d-ingress-forecast.d)
            d: Decision=self._disk.try_reserve(job,lane,forecast)
            permit=None
            if d.lease is not None:
                permit=Permit(d.lease)
                self._permits[d.lease.epoch]=permit
            projected_d=d.projected_d-ingress if d.projected_d is not None else None
            return GateAdmission(d.code,d.reason,ram,d.status,permit,d.projected_c,projected_d)

    def _live(self,permit):
        if not isinstance(permit,Permit) or self._permits.get(permit.lease.epoch) is not permit:
            raise ValueError("Unknown, foreign or already settled controller permit")
        return permit.lease

    def observe_stage(self,permit,*,verified_owned=None):
        """Report active job and host health; NEVER stops an already-running process."""
        with self._latch:
            lease=self._live(permit)
            ram=self._refresh()
            local=(self._disk.running_health(lease) if verified_owned is None
                   else self._disk.note_owned_allocation(lease,verified_owned))
            return GateHealth(local,ram)

    def revoke_allocation_credit(self,permit):
        with self._latch:
            lease=self._live(permit)
            ram=self._refresh()
            return GateHealth(self._disk.note_owned_allocation(lease,None),ram)

    def before_new_stage(self,permit):
        """Call only before another stage; previous files and the reservation are retained."""
        with self._latch:
            lease=self._live(permit)
            ram=self._refresh()
            health=GateHealth(self._disk.running_health(lease),ram)
            d=health.disk.host_pressure;s=d.sample
            if not health.disk.local_budget_ok:
                return StageDecision(False,"own_budget_exceeded_no_publication",health)
            if s is None or ram in (Pressure.CRITICAL,Pressure.UNKNOWN) or Pressure.CRITICAL in (d.c,d.d):
                return StageDecision(False,"host_pressure_holds_next_stage_only",health)
            if (s.d_free-d.reserved.d-self._ingress_total()<D_KEEP
                or (d.reserved.c and s.c_free-d.reserved.c<C_WARN)):
                return StageDecision(False,"remaining_work_no_longer_fits",health)
            if ram is Pressure.WARNING and lease.lane is Lane.VIDEO:
                return StageDecision(False,"video_next_stage_deferred_at_ram_warning",health)
            return StageDecision(True,"remaining_reservation_fits",health)

    def release(self,permit,*,writers_exited):
        """Require affirmative, authoritative death/flush proof; never release for merely requested stop."""
        with self._latch:
            lease=self._live(permit)
            if writers_exited is not True:
                raise RuntimeError("Keep reservation: remaining writer state is not proven")
            self._disk.release(lease)
            del self._permits[lease.epoch]
            self._managed.discard(lease.epoch)

    @contextmanager
    def lifetime(self,permit,*,writers_exited):
        """Run stages under the lease; fail closed if the callback cannot prove no active writer."""
        if not callable(writers_exited):raise ValueError("Supply a writer-exit proof callback")
        with self._latch:
            lease=self._live(permit)
            if lease.epoch in self._managed:raise RuntimeError("Permit lifetime already owned")
            self._managed.add(lease.epoch)
        try:
            yield permit
        finally:
            # A false/raised probe keeps the lease charged until explicit verified
            # recovery. The adapter deliberately does not guess the writer is dead.
            self.release(permit,writers_exited=writers_exited())

# The explicit runtime profile is set by the owning controller, never by an
# environment variable. A writer opening the marked work namespace cannot use
# the legacy direct/standalone entry point.
from contextvars import ContextVar
import json
from pathlib import Path
import re
import stat

PROFILE_FILE="iva-dual-volume-profile.json"
PROFILE={"schema":1,"profile":"prod07-dual-disk","auto_cleanup_enabled":False}
PROD08_PROFILE={"schema":1,"profile":"prod08-production","auto_cleanup_enabled":False}
PROD08_RELEASE=Path(r"X:\IVA_EXAMPLE_DATA\Production\Release\IVA04-08")
PROD08_SOURCE=PROD08_RELEASE/"Phase3"/"phase3-4"/"src"
PROD08_WORK=PROD08_SOURCE.parent/"work"/"A"
PROD14_RELEASE=Path(r"X:\IVA_EXAMPLE_DATA\Production\Release\IVA04-14")
PROD14_SOURCE=PROD14_RELEASE/"Phase3"/"phase3-4"/"src"
PROD14_WORK=PROD14_SOURCE.parent/"work"/"A"
PROD14_PROFILE={"schema":1,"profile":"prod14-production","auto_cleanup_enabled":False}
FREEZE_FILE="iva-production-frozen"
DRAIN_FILE="iva-production-drain"
RUN_FILE="iva-production-run.json"
INGRESS_PAD=1<<20
MAX_INGRESS=8


class WorkerGateRequired(RuntimeError):
    pass


class StagePressureHold(RuntimeError):
    pass


def _plain_local_file(path,*,limit=4096,optional=False):
    path=Path(path)
    try:st=path.lstat()
    except FileNotFoundError:
        if optional:return None
        raise
    if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1
        or getattr(st,"st_file_attributes",0)&0x400 or st.st_size>limit):
        raise WorkerGateRequired("Production control files must be bounded regular single-link local files")
    return path

def _strict_object(path):
    def distinct(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ValueError("duplicated runtime policy field")
            result[key]=value
        return result
    value=json.loads(path.read_text(encoding="utf-8-sig"),object_pairs_hook=distinct)
    if not isinstance(value,dict):raise ValueError("invalid runtime control envelope")
    return value

def _volume_profile(work):
    marker=Path(work)/PROFILE_FILE
    try:
        file=_plain_local_file(marker,optional=True)
        if file is None:return None
        value=_strict_object(file)
        if (value not in (PROFILE,PROD08_PROFILE,PROD14_PROFILE) or type(value["schema"]) is not int
            or value["auto_cleanup_enabled"] is not False):
            raise ValueError("invalid dual-volume policy")
        return value["profile"]
    except (OSError,ValueError,TypeError,KeyError) as exc:
        raise WorkerGateRequired("Dual-volume profile is malformed; reject writers") from exc

def production_profile_required(work):
    profile=_volume_profile(work)
    # An incomplete marker must never turn the exact 08 release copy into an
    # unguarded direct CLI or a legacy writer route.
    if profile is None and Path(work).absolute() in (PROD08_WORK,PROD14_WORK):
        raise WorkerGateRequired("The production work namespace has no verified profile")
    return profile is not None


def verify_isolated_runtime(work,code_root,port):
    if not 5370<=port<=5399:
        raise WorkerGateRequired("Dual-volume worker integration is restricted to isolated loopback ports")
    if os.name!="nt":raise WorkerGateRequired("Windows D: integration only")
    checkout=Path(code_root).resolve(strict=True).parents[2]
    intended=checkout/"Phase3"/"phase3-4"/"work"
    lex=Path(work).absolute()
    if (checkout.name!="runtime-candidate" or checkout.parent.name!="IVA-PRODUCTION-AUDIT-20261208-07"
        or lex.drive.upper()!="D:" or not lex.is_relative_to(intended)):
        raise WorkerGateRequired("Outside the authorized D: runtime-candidate work namespace")
    if any(part in {".",".."} for part in lex.relative_to(intended).parts):
        raise WorkerGateRequired("Noncanonical isolated runtime directory")
    for p in (lex,*lex.parents):
        if p==checkout.parent:break
        s=p.lstat()
        if not stat.S_ISDIR(s.st_mode) or getattr(s,"st_file_attributes",0)&0x400:
            raise WorkerGateRequired("Runtime storage may not cross a reparse/file boundary")
    if lex.resolve(strict=True)!=lex or _volume_profile(lex)!=PROFILE["profile"]:
        raise WorkerGateRequired("A pre-existing validated dual-volume work marker is required")
    return lex


def frozen(work):
    # Even a broken/malformed present freeze request or an unreadable marker
    # fails closed to new writes. Tasks with previously granted ownership run.
    try:(Path(work)/FREEZE_FILE).lstat()
    except FileNotFoundError:return False
    except OSError:return True
    return True

def _verify_path(expected,path):
    lex=Path(path).absolute()
    if lex!=expected or lex.resolve(strict=True)!=expected:
        raise WorkerGateRequired("Outside the exact D: production release namespace")
    for p in (lex,*lex.parents):
        st=p.lstat()
        if not stat.S_ISDIR(st.st_mode) or getattr(st,"st_file_attributes",0)&0x400:
            raise WorkerGateRequired("Production source/work cannot cross reparse points")
    return lex

def verify_production_runtime(work,code_root,port,nonce):
    if os.name!="nt" or type(port) is not int or port!=5340:
        raise WorkerGateRequired("Production profile is Windows local 127.0.0.1:5340 only")
    if not isinstance(nonce,str) or not re.fullmatch(r"[0-9a-f]{32}",nonce):
        raise WorkerGateRequired("Expected a launcher-owned 32-hex nonce")
    is14=Path(code_root).absolute()==PROD14_SOURCE
    _verify_path(PROD14_SOURCE if is14 else PROD08_SOURCE,code_root)
    target=_verify_path(PROD14_WORK if is14 else PROD08_WORK,work)
    if is14:
        req=_strict_object(_plain_local_file(PROD14_RELEASE.parents[1]/"Control14"/"production-request.json",limit=8192))
        if req.get("nonce")!=nonce or req.get("profile")!="prod14-production" or req.get("entry")!=str(PROD14_SOURCE/"upload_server.py") or req.get("work")!=str(PROD14_WORK) or req.get("port")!=5340 or not re.fullmatch("[0-9a-f]{40}",req.get("commit","")):raise WorkerGateRequired("pinned IVA14 launcher request mismatch")
    if _volume_profile(target)!=(PROD14_PROFILE if is14 else PROD08_PROFILE)["profile"]:
        raise WorkerGateRequired("Exact prod08 policy missing; no production writes")
    _plain_local_file(target/FREEZE_FILE,limit=0)
    # A pre-existing redirected lock is not suitable as sole controller ownership.
    _plain_local_file(target/"upload-controller.lock",optional=True)
    _plain_local_file(target/RUN_FILE,optional=True)
    return target

def drain_requested(work,nonce):
    if not frozen(work):return False
    try:
        _plain_local_file(Path(work)/FREEZE_FILE,limit=0)
        path=_plain_local_file(Path(work)/DRAIN_FILE,limit=256,optional=True)
        if path is None:return False
        item=_strict_object(path)
        return (item=={"schema":1,"nonce":nonce} and type(item["schema"]) is int)
    except (OSError,ValueError,WorkerGateRequired,TypeError,KeyError):
        return False


class ProductionRuntime:
    """Only main constructs this after in-place exact Windows verification."""
    def __init__(self,work,nonce):
        self.work,self.nonce=Path(work),nonce
        self.draining=False

    def frozen(self):
        # Latch an authenticated drain request until process exit, even if its
        # owner accidentally removes the frozen marker during shutdown.
        return self.draining or frozen(self.work)

    def observe_drain(self):
        if drain_requested(self.work,self.nonce):
            self.draining=True
        return self.draining

    def summary(self,state):
        return {"schema":1,"profile":(PROD14_PROFILE if self.work==PROD14_WORK else PROD08_PROFILE)["profile"],"state":state,
                "nonce":self.nonce,"pid":os.getpid(),"port":5340,"work":str(self.work),
                "frozen":self.frozen()}

    def write_state(self,state):
        if state not in {"ready","stopped"}:raise ValueError("Unknown ownership transition")
        path=self.work/RUN_FILE
        _plain_local_file(path,optional=True)
        # Never truncate a previously created alias/temp. The launcher verifies
        # PID+nonce rather than considering an existing ownership file authoritative.
        temp=self.work/(RUN_FILE+"."+self.nonce+"."+state+".tmp")
        with temp.open("x",encoding="utf-8") as f:
            json.dump(self.summary(state),f,ensure_ascii=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        for n in range(5):
            try:temp.replace(path);return
            except PermissionError:
                if n==4:raise
                time.sleep(.025)


class ActiveLease:
    def __init__(self,gate,permit,work,stop):
        self.gate,self.permit,self.work,self.stop=gate,permit,Path(work).resolve(),stop
        self.lane=permit.lease.lane
        self._pending=False
        self._writer_lock=RLock()

    def before_stage(self):
        return self.gate.before_new_stage(self.permit)

    def observe(self):
        return self.gate.observe_stage(self.permit)

    def writer_started(self):
        with self._writer_lock:
            if self._pending:raise WorkerGateRequired("Previous native writer tree has not been proved exited")
            self._pending=True

    def writer_exited(self):
        with self._writer_lock:
            if not self._pending:raise WorkerGateRequired("Writer-exit proof has no active writer")
            self._pending=False

    def writers_exited(self):
        with self._writer_lock:return not self._pending


active_stage_gate=ContextVar("iva_active_stage_gate",default=None)


def require_worker_start(lane,work,target):
    expected=lane if isinstance(lane,Lane) else Lane(lane.upper())
    current=active_stage_gate.get()
    work=Path(work)
    required=production_profile_required(work)
    if current is None:
        if required:raise WorkerGateRequired("A marked work namespace requires its own controller lease")
        return None
    known_work=work.resolve()
    if current.lane is not expected or known_work!=current.work:
        raise WorkerGateRequired("Worker target/lane does not match its active controller authority")
    if target is not None:
        target=Path(target)
        local=target.resolve()
        if not local.is_relative_to(known_work) or local!=target.absolute():
            raise WorkerGateRequired("Worker target escapes its authorized scoped path")
        parts=local.relative_to(known_work).parts
        job=current.permit.lease.job
        if (len(parts)!=2 or
            (expected is Lane.CAD and (parts[0] not in {"cad","upload"} or parts[1]!=job)) or
            (expected is Lane.VIDEO and (parts[0]!="jobs" or not re.fullmatch(
                re.escape(job)+r"(?:-(?:unified|showcase|turntable|exploded)-[0-9a-f]{12})?",parts[1])))):
            raise WorkerGateRequired("Worker target is not owned by the current scoped job")
    return current


def check_stage_boundary(lane,work,target,*,wait=True):
    current=require_worker_start(lane,work,target)
    if current is None:return None
    while not current.stop.is_set():
        finding=current.before_stage()
        if finding.allow_new_stage:return current
        if not wait or finding.reason=="own_budget_exceeded_no_publication":
            raise StagePressureHold(finding.reason)
        current.stop.wait(.25)
    raise StagePressureHold("Controller stopped before starting the next bounded stage")


@dataclass(frozen=True)
class IngressPermit:
    count: int
    epoch: int
