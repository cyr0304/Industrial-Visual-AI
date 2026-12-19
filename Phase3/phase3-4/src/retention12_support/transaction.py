"""IVA-11 finite opt-in: self-created synthetic scratch only; no production modification."""
from __future__ import annotations
from contextlib import contextmanager
from datetime import datetime,timezone
import argparse,hashlib,io,json,os,re,shutil,stat,sys,time,uuid,zipfile
from pathlib import Path
from . import native as nt

WINDOWS = Path(r"X:\IVA-SAMPLE-VERIFY\evidence\retention\fixture")
LINUX = Path("/tmp/iva11-retention-proof/B-retention")
HOME = WINDOWS if os.name=="nt" else LINUX
SCOPE = "ISO_MAINTENANCE"
PROF = "IVA12-B-ISOLATED-ONLY"
VERSION = "12-retention-1"
SENTINEL = b"IVA12 fixture encoder scratch only. Not STEP/GLB/MP4/render frames.\n"
MARKER_FIELDS = {"scope","profile","version","root","fixture_sha256"}
MAX_FILE = 256 * 1024
MAX_TEXT = 64 * 1024
HEX = re.compile(r"[a-f0-9]{64}")
RUN = re.compile(r"proof-[a-f0-9]{12}")
GIB = 1024**3

class Hold(Exception):
    """One deliberate fail-closed decision."""

def require(cond, why):
    if not cond:
        raise Hold(why)

def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

def digest(b):
    return hashlib.sha256(b).hexdigest()

def blob(value):
    return (json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True)+"\n").encode()

def no_dup(items):
    ans={}
    for k,v in items:
        require(k not in ans,"duplicate_json_key")
        ans[k]=v
    return ans

def parse(raw):
    return json.loads(raw,object_pairs_hook=no_dup)

def fsync_file(p, data):
    with p.open("xb") as f:
        f.write(data);f.flush();os.fsync(f.fileno())

def sync_dir(p):
    if os.name!="nt":
        fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)

def atomic_state(p,data):
    tmp=p.with_name(p.name+"-"+uuid.uuid4().hex[:12]+".pending")
    require(p.parent.is_dir(),"audit_dir_missing")
    fsync_file(tmp,blob(data))
    os.replace(tmp,p)
    sync_dir(p.parent)

def pathcheck(p,*,file=False):
    require(p.is_absolute() and p.is_relative_to(HOME) and len(p.parts)<21, "outside_isolated_root")
    for x in reversed((p,*p.parents)):
        if x==x.parent:
            continue
        s=x.lstat()
        require(not stat.S_ISLNK(s.st_mode) and not getattr(s,"st_file_attributes",0)&0x400, "reparse_or_symlink")
        require(x==p or stat.S_ISDIR(s.st_mode), "non_directory_ancestor")
    if file:
        require(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_ino>0,"not_single_link_regular_file")
    return s

def small(p,n=MAX_TEXT):
    s=pathcheck(p,file=True)
    require(s.st_size<=n,"metadata_over_limit")
    with p.open("rb") as f:
        data=f.read(n+1)
    require(len(data)==s.st_size and sig(s)==sig(p.stat()),"metadata_changed")
    return data

def sig(st):
    return st.st_dev,st.st_ino,st.st_nlink,st.st_size,st.st_mtime_ns

def production_free(root):
    return {"utc":now(),"free_bytes":nt.volumes(root),"ram_available_bytes":nt.free_ram(),"host_only":True}

def runroot(run):
    require(type(run) is str and RUN.fullmatch(run),"not_managed_run_name")
    r=HOME/run
    pathcheck(r)
    return r

def fingerprint(scope,job,attempt,rel):
    return digest("|".join((scope,job,attempt,rel)).encode())

def timestamp(text):
    t=datetime.fromisoformat(text)
    require(t.tzinfo is not None,"metadata_time_naive")
    return t.timestamp()

def build_fact(run,src,created,finished):
    rel=src.relative_to(run).as_posix()
    s=pathcheck(src,file=True)
    sha=digest(small(src,MAX_FILE))
    with nt.exclusive(src) as f:
        alloc=nt.allocation(f)
    from . import facts
    i=facts.physical(src)
    job="fixture-encoder"
    attempt="attempt-01"
    return dict(schema=1,scope=SCOPE,job_id=job,attempt_id=attempt,artifact_id=fingerprint(SCOPE,job,attempt,rel),
        role="synthetic_encoder_scratch",relative_path=rel,created_at=created,completed_at=finished,
        canonical_volume_id=i["volume_id"],canonical_file_id=i["file_id"],
        size_bytes=s.st_size,allocated_bytes=alloc,volume_id=str(s.st_dev),file_id=str(s.st_ino),
        link_count=s.st_nlink,sha256=sha,mtime_ns=s.st_mtime_ns,writer_state="EXIT_VERIFIED",
        writer_id="synthetic_encoder_completed_in_bootstrap",consumers=[],qa="PASS",phase="QA_PASSED",
        archive_verified=False,protected=False)

def prepare(run):
    require(type(run) is str and RUN.fullmatch(run),"not_managed_run_name")
    pathcheck(HOME)
    root=HOME/run
    root.mkdir()
    for n in ("active/jobs/fixture-encoder/attempt-01","manifest","archive","hold","audit"):
        (root/n).mkdir(parents=True)
    src=root/"active/jobs/fixture-encoder/attempt-01/encoder-scratch.bin"
    created=now(); fsync_file(src,SENTINEL * 2048); finished=now()
    fact=build_fact(root,src,created,finished)
    fsync_file(root/"manifest/fact.json",blob(fact))
    marker=dict(scope=SCOPE,profile=PROF,version=VERSION,root=str(root),fixture_sha256=fact["sha256"])
    fsync_file(root/"manifest/root.json",blob(marker))
    fsync_file(root/"manifest/lease.lock",b"0")
    fsync_file(root/"manifest/auto.lock",b"0")
    seal=dict(schema=1,profile=PROF,scope=SCOPE,version=VERSION,root=str(root),kind="EXPLICIT_SYNTHETIC_OPT_IN",
              marker_sha256=digest(blob(marker)),fact_sha256=digest(blob(fact)),rule="REVIEW_ENCODER_SCRATCH_ONLY",
              min_age_s=1,max_archive_bytes=MAX_FILE,approval_end_s=time.time()+7200)
    fsync_file(root/"manifest/allowlist.json",blob(seal))
    return digest(blob(seal))

def refresh_resources(root, *, state="IDLE", future_bytes=0, divergent=False):
    """Test harness records a fixture-only scheduler observation; never ingests production policy."""
    fact=parse(small(root/"manifest/fact.json"))
    l=dict(schema=1,scope=SCOPE,profile=PROF,version=VERSION,root=str(root),artifact_id=fact["artifact_id"],
           issued_s=time.time(),resource_class="ISOLATED_FIXTURE_ROLLOUT_PROBE",lanes={"cad":state,"video":state},
           writer_state="ACTIVE" if state=="ACTIVE" else "EXIT_VERIFIED",consumers=[],
           artifact_sha256=fact["sha256"] if not divergent else "0"*64,
           future_write_reserved_bytes=future_bytes,physical_object_bytes=fact["allocated_bytes"],
           free_bytes=nt.volumes(root))
    # A fresh resource census and the lifecycle snapshot must match exactly, not merely agree on a class name.
    from retention12 import observe_artifact, publish_artifact_snapshot
    active=root/fact["relative_path"]
    if active.exists() and not (root/"audit/current.json").exists():
        row=observe_artifact(root,fact["relative_path"],scope="CANDIDATE_MAINTENANCE",job_id=fact["job_id"],
              attempt_id=fact["attempt_id"],role="ENCODER_SCRATCH",writer_state=l["writer_state"],
              writer_id=fact["writer_id"],qa="PASS",phase="WRITING" if state=="ACTIVE" else "QA_PASSED",
              completed_at=fact["completed_at"],include_sha=True,protected=False,regenerable=True,dependency_proof="VERIFIED")
        publish_artifact_snapshot(root/"manifest/canonical-snapshot.json",[row])
    atomic_state(root/"manifest/resource-ledger.json",l)

@contextmanager
def lease(root, *, name="quarantine"):
    p=root/("manifest/lease.lock" if name=="quarantine" else "manifest/auto.lock")
    pathcheck(p,file=True)
    with p.open("r+b") as f:
        try:
            if os.name=="nt":
                nt.msvcrt.locking(f.fileno(),nt.msvcrt.LK_NBLCK,1)
            else:
                nt.fcntl.flock(f.fileno(),nt.fcntl.LOCK_EX|nt.fcntl.LOCK_NB)
        except OSError as err:
            raise Hold("maintenance_lease_busy") from err
        try:
            yield
        finally:
            f.seek(0)
            if os.name=="nt": nt.msvcrt.locking(f.fileno(),nt.msvcrt.LK_UNLCK,1)
            else: nt.fcntl.flock(f.fileno(),nt.fcntl.LOCK_UN)

def bound(root,pin,*,allow_expired=False):
    p=root/"manifest/allowlist.json"
    raw=small(p)
    require(type(pin) is str and HEX.fullmatch(pin) and digest(raw)==pin,"sealed_allowlist_mismatch")
    s=parse(raw)
    require((s.get("schema"),s.get("scope"),s.get("profile"),s.get("version"),s.get("root"))==
        (1,SCOPE,PROF,VERSION,str(root)) and s.get("kind")=="EXPLICIT_SYNTHETIC_OPT_IN"
        and s.get("rule")=="REVIEW_ENCODER_SCRATCH_ONLY","scope_profile_version_or_root_mismatch")
    require(s.get("max_archive_bytes")==MAX_FILE and s.get("min_age_s")==1
        and (allow_expired or time.time()<s.get("approval_end_s",0)),"approval_expired_or_limit_invalid")
    marker=small(root/"manifest/root.json")
    require(digest(marker)==s["marker_sha256"],"root_marker_mismatch")
    m=parse(marker);require(set(m)==MARKER_FIELDS and (m["scope"],m["profile"],m["version"],m["root"])==
        (SCOPE,PROF,VERSION,str(root)),"root_marker_invalid")
    b=small(root/"manifest/fact.json")
    require(digest(b)==s["fact_sha256"],"canonical_fact_pin_mismatch")
    f=parse(b)
    exp="active/jobs/fixture-encoder/attempt-01/encoder-scratch.bin"
    require((f["schema"],f["scope"],f["job_id"],f["attempt_id"],f["role"],f["relative_path"])==
        (1,SCOPE,"fixture-encoder","attempt-01","synthetic_encoder_scratch",exp)
        and f["protected"] is False and f["link_count"]==1 and f["qa"]=="PASS" and f["archive_verified"] is False
        and f["writer_state"]=="EXIT_VERIFIED" and f["writer_id"]=="synthetic_encoder_completed_in_bootstrap"
        and f["phase"]=="QA_PASSED" and f["consumers"]==[]
        and f["artifact_id"]==fingerprint(SCOPE,f["job_id"],f["attempt_id"],exp)
        and f["sha256"]==m["fixture_sha256"]==digest(SENTINEL*2048)
        and 0<f["size_bytes"]<=MAX_FILE and 0<f["allocated_bytes"]<=MAX_FILE,"unknown_candidate_or_dependency")
    require(time.time()-max(timestamp(f["completed_at"]),f["mtime_ns"]/1e9)>=s["min_age_s"],
            "age_policy_hold")
    return f

def check_resources(root,f,needed=0):
    p=root/"manifest/resource-ledger.json"
    l=parse(small(p))
    require((l.get("schema"),l.get("scope"),l.get("profile"),l.get("version"),l.get("root"),
             l.get("artifact_id"),l.get("artifact_sha256"),l.get("physical_object_bytes"))==
            (1,SCOPE,PROF,VERSION,str(root),f["artifact_id"],f["sha256"],f["allocated_bytes"]),
            "resource_ledger_identity_or_physical_disagreement")
    require(l.get("resource_class")=="ISOLATED_FIXTURE_ROLLOUT_PROBE"
            and 0<=time.time()-l.get("issued_s",0)<90, "resource_ledger_stale")
    require(l.get("lanes")=={"cad":"IDLE","video":"IDLE"} and l.get("writer_state")=="EXIT_VERIFIED"
            and l.get("consumers")==[], "writer_or_consumer_active")
    from retention12 import load_artifact_snapshot
    snapshot=root/"manifest/canonical-snapshot.json"
    pathcheck(snapshot,file=True)
    rows=load_artifact_snapshot(snapshot)
    require(len(rows)==1,"canonical_snapshot_scope")
    row=rows[0]
    require(all(row.get(k)==f[k] for k in ("job_id","attempt_id","relative_path","sha256","size_bytes",
                                           "allocated_bytes","link_count","mtime_ns"))
            and row["writer_state"]=="EXIT_VERIFIED" and row["scope"]=="CANDIDATE_MAINTENANCE"
            and row["volume_id"]==f["canonical_volume_id"] and row["file_id"]==f["canonical_file_id"]
            and row["role"]=="ENCODER_SCRATCH" and row["qa"]=="PASS" and row["protected"] is False
            and row.get("regenerable") is True and row.get("dependency_proof")=="VERIFIED"
            and not row.get("dependencies") and not row.get("consumers"),"unified_canonical_or_dependency_disagreement")
    held=l.get("future_write_reserved_bytes")
    require(type(held) is int and held==0,"future_write_reservations_present")
    r=production_free(root)
    warning=2*GIB if os.name=="nt" else 128*1024**2
    require(r["ram_available_bytes"]>=warning,"host_ram_pressure")
    if os.name=="nt":
        require(r["free_bytes"]["C"]>=25*GIB and r["free_bytes"]["D"]>=36*GIB+needed,"host_disk_pressure")
    else:
        require(r["free_bytes"]["fixture"]>=256*1024**2+needed,"isolated_disk_pressure")
    return r

def logical_identity(st):
    return dict(volume_id=str(st.st_dev),file_id=str(st.st_ino),link_count=st.st_nlink,
                mtime_ns=st.st_mtime_ns,size_bytes=st.st_size)

def payload(path,handle,f):
    st=pathcheck(path,file=True)
    h=os.fstat(handle.fileno())
    require(logical_identity(st)=={k:f[k] for k in logical_identity(st)},"candidate_file_identity_or_mtime_changed")
    require(h.st_dev==st.st_dev and h.st_ino==st.st_ino and nt.allocation(handle)==f["allocated_bytes"],
            "pinned_file_or_physical_identity_changed")
    handle.seek(0);data=handle.read(MAX_FILE+1)
    require(len(data)==f["size_bytes"] and digest(data)==f["sha256"],"candidate_sha_changed")
    return data

def archive_verify(path, f, pin=None, *, handle=None):
    if handle is None:
        pathcheck(path,file=True)
        with nt.exclusive(path) as h:
            return archive_verify(path,f,pin,handle=h)
    handle.seek(0);raw=handle.read(MAX_FILE+1025)
    require(len(raw)<=MAX_FILE+1024,"archive_over_limit")
    sha=digest(raw)
    require(pin is None or pin==sha,"archive_pin_changed")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(z.namelist()==["encoder-scratch.bin"],"zip_member_list_wrong")
        x=z.getinfo("encoder-scratch.bin")
        require(x.file_size==f["size_bytes"] and x.compress_size<=MAX_FILE,"zip_member_size_wrong")
        require(z.testzip() is None and digest(z.read(x))==f["sha256"],"zip_crc_or_extracted_sha_mismatch")
    handle.seek(0)
    require(digest(handle.read(MAX_FILE+1025))==sha,"archive_changed_during_verification")
    return sha

def create_archive(path,data):
    with path.open("xb") as fp:
        with zipfile.ZipFile(fp,"w",compression=zipfile.ZIP_STORED) as z:
            z.writestr("encoder-scratch.bin",data)
        fp.flush();os.fsync(fp.fileno())
    sync_dir(path.parent)

def journal(root,f,phase, *, event, archive_sha=None, observations=None):
    d=dict(**f)
    d.update(phase=phase,archive_verified=bool(archive_sha),audit_event=event,recorded_utc=now(),archive_sha256=archive_sha,
             net_reclaimable_by_rename_bytes=0,production_deleted=0,production_moved=0,observations=observations)
    # Each event has a unique name, is never replaced, and the current state has an atomic pointer.
    h=root/"audit"/(uuid.uuid4().hex+"-"+event+".json")
    fsync_file(h,blob(d))
    sync_dir(h.parent)
    atomic_state(root/"audit/current.json",d)
    from retention12 import load_artifact_snapshot, publish_artifact_snapshot
    snap=root/"manifest/canonical-snapshot.json"
    pathcheck(snap,file=True)
    rows=load_artifact_snapshot(snap)
    updated=dict(rows[0],phase=phase,archive_verified=bool(archive_sha),archive_sha256=archive_sha)
    publish_artifact_snapshot(snap,[updated])
    return d

def transaction(root,pin,command, *, fault=None, halt_if=()):
    with lease(root):
        require(not any(p.exists() or p.is_symlink() for p in halt_if),"runtime_stop")
        f=bound(root,pin,allow_expired=command=="restore")
        before_check=check_resources(root,f,MAX_FILE+1024)
        for d in ("archive","hold","audit","active/jobs/fixture-encoder/attempt-01"):
            pathcheck(root/d)
        a=root/"archive/encoder-scratch.zip"
        src=root/f["relative_path"]
        dst=root/"hold/encoder-scratch.bin"
        jp=root/"audit/current.json"
        prev=parse(small(jp)) if jp.exists() else None
        if prev:
            require(all(prev.get(k)==f[k] for k in ("schema","scope","artifact_id","writer_id","sha256","relative_path","size_bytes",
                    "allocated_bytes","file_id","volume_id","mtime_ns","link_count")),
                    "journal_identity_changed")
            require(HEX.fullmatch(prev.get("archive_sha256","")),"journal_archive_pin_missing")
        require(not(src.exists() and dst.exists()) and (src.exists() or dst.exists()),"both_or_neither_locations")
        if dst.exists():
            require(prev is not None and prev["phase"] in {"QUARANTINE_ELIGIBLE","QUARANTINED"},"held_without_move_intent")
            ah=archive_verify(a,f,prev["archive_sha256"])
            with nt.exclusive(dst,move=(command=="restore")) as handle:
                payload(dst,handle,f)
                if command!="restore":
                    if prev["phase"]=="QUARANTINE_ELIGIBLE":
                        return journal(root,f,"QUARANTINED",event="recovered_move_intent",archive_sha=ah,
                            observations={"historical_move_measurement":None,"now":production_free(root),
                                          "location":"hold","basis":"destination-only with intact proof"})
                    return {"phase":"QUARANTINED","event":"idempotent_hold","archive_sha256":ah}
                with nt.exclusive(a) as archive_pin:
                    pin2=bound(root,pin,allow_expired=True)
                    require(pin2==f and archive_verify(a,f,ah,handle=archive_pin)==ah,"restore_recheck")
                    pre=check_resources(root,f)
                    journal(root,f,"QUARANTINED",event="restore_intent",archive_sha=ah,observations={"before_restore":pre})
                    nt.rename_held(handle,dst,src)
                    post=production_free(root)
                same_handle=os.fstat(handle.fileno())
                require(logical_identity(same_handle)=={k:f[k] for k in logical_identity(same_handle)}
                        and nt.allocation(handle)==f["allocated_bytes"],"restored_file_id_changed")
            require(not dst.exists() and src.exists(),"restore_path_wrong")
            return journal(root,f,"RESTORED",event="restore_complete",archive_sha=ah,
                           observations={"before_restore":pre,"after_restore":post,"allocation_bytes":f["allocated_bytes"],
                                         "original_path_exists":True,"archive_still_verified":archive_verify(a,f,ah)==ah})
        if prev and prev["audit_event"]=="restore_intent":
            ah=archive_verify(a,f,prev["archive_sha256"])
            with nt.exclusive(src) as handle:payload(src,handle,f)
            return journal(root,f,"RESTORED",event="recovered_restore_intent",archive_sha=ah,
                           observations={"historical_restore_measurement":None,"now":production_free(root),
                                         "location":"source","basis":"source-only with intact proof"})
        if prev and prev["phase"]=="RESTORED":
            with nt.exclusive(src) as handle:payload(src,handle,f)
            return {"phase":"RESTORED","event":"idempotent_restored","archive_sha256":archive_verify(a,f,prev["archive_sha256"])}
        require(command=="tick","no_quarantined_payload")
        require(prev is None or prev["phase"] in {"ARCHIVED","QUARANTINE_ELIGIBLE"},"unexpected_journal_phase_or_location")
        with nt.exclusive(src,move=True) as handle:
            data=payload(src,handle,f)
            if a.exists():
                require(prev is not None,"untracked_archive_hold")
                ah=archive_verify(a,f,prev["archive_sha256"])
            else:
                require(prev is None,"archive_missing_after_checkpoint")
                create_archive(a,data)
                ah=archive_verify(a,f)
                require(pathcheck(a,file=True).st_ino!=os.fstat(handle.fileno()).st_ino,"archive_not_independent")
                with nt.exclusive(a) as held_archive: archive_allocated=nt.allocation(held_archive)
                journal(root,f,"ARCHIVED",event="archive_verified",archive_sha=ah,
                        observations={"allocated_archive_bytes":archive_allocated,"source_identity_not_reused":True,
                                      "before_archive":before_check,"after_archive":production_free(root),"zip_member_crc_sha":True})
            with nt.exclusive(a) as archive_pin:
                require(bound(root,pin)==f and archive_verify(a,f,ah,handle=archive_pin)==ah,"move_recheck")
                require(not any(p.exists() or p.is_symlink() for p in halt_if),"runtime_stop")
                prer=check_resources(root,f)
                journal(root,f,"QUARANTINE_ELIGIBLE",event="move_intent",archive_sha=ah,
                        observations={"before_move":prer,"planned_reclaim_bytes":0,"source_and_hold_same_volume":True})
                require(dst.parent.stat().st_dev==src.parent.stat().st_dev,"cross_volume_move_forbidden")
                require(not any(p.exists() or p.is_symlink() for p in halt_if),"runtime_stop")
                nt.rename_held(handle,src,dst)
                postr=production_free(root)
            mm=os.fstat(handle.fileno())
            require(logical_identity(mm)=={k:f[k] for k in logical_identity(mm)}
                    and nt.allocation(handle)==f["allocated_bytes"],"moved_file_identity_changed")
            if fault: fault()
        require(dst.exists() and not src.exists(),"move_path_wrong")
        return journal(root,f,"QUARANTINED",event="move_complete",archive_sha=ah,
                    observations={"before_move":prer,"after_move":postr,"allocation_bytes":f["allocated_bytes"],
                                  "same_file_identity":True,"same_volume":True,"guaranteed_reclaim_bytes":0})

def tick(root,pin,command="tick",*,failure_hook=None, halt_if=()):
    try: return transaction(root,pin,command,fault=failure_hook,halt_if=halt_if)
    except (Hold,OSError,KeyError,ValueError,TypeError,zipfile.BadZipFile) as e:
        return {"phase":"HOLD","event":"fail_closed","reason":type(e).__name__+":"+str(e)}

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("operation",choices=("prepare-fixture","refresh-fixture-ledger","tick","restore"))
    ap.add_argument("run")
    ap.add_argument("--seal-sha")
    args=ap.parse_args()
    if args.operation=="prepare-fixture":
        print(json.dumps({"run":args.run,"seal_sha":prepare(args.run)}))
        return
    root=runroot(args.run)
    if args.operation=="refresh-fixture-ledger":
        with lease(root):
            bound(root,args.seal_sha)
            refresh_resources(root)
        return
    r=tick(root,args.seal_sha,args.operation)
    print(json.dumps(r,ensure_ascii=True))
    if r["phase"]=="HOLD":sys.exit(3)

if __name__=="__main__":
    main()
