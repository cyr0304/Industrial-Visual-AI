"""Read-only, fail-closed retention planner for one known upload. NO deletion entry point."""
import argparse
import hashlib
import json
import re
import stat
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

from resource_guard import owned_footprint, policy, tree_bytes

GATES = {"glb_binary_and_accessors","hierarchy_and_source_ids","triangles_and_materials",
         "local_and_world_transforms","normal_direction","per_solid_bounds"}
ALWAYS_KEEP = ["Original upload + receive/source provenance", "accepted GLB, MP4, all QA and hashes",
               "receipts, variants/attempts, audit journal and necessary logs", "documented scene .blend needed for new films"]
ACTIVE = {"RUNNING","QUEUED"}
ID = re.compile(r"upload-[0-9a-f]{16}")

def safe(base, relative):
    rel=Path(relative)
    if (not relative or rel.is_absolute() or rel.drive or rel.root or not rel.parts
        or any(p in {".",".."} or p.endswith(("."," ")) or
            any(ord(c)<32 or c in ':*?"<>|' for c in p) or
            p.split(".",1)[0].upper() in {"CON","PRN","AUX","NUL","CONIN$","CONOUT$",
                                         *(f"COM{i}" for i in range(1,10)),*(f"LPT{i}" for i in range(1,10))}
            for p in rel.parts)):
        raise ValueError("path escapes scope")
    path=base/rel
    if not path.resolve().is_relative_to(base.resolve()):
        raise ValueError("resolved path escapes scope")
    for part in (path,*path.parents):
        if part==base.parent:break
        st=part.lstat()
        if stat.S_ISLNK(st.st_mode) or getattr(st,"st_file_attributes",0)&0x400:
            raise ValueError("reparse link in path")
    return path

def sha(path):
    st=path.stat()
    h=hashlib.sha256()
    with path.open("rb") as f:
        for part in iter(lambda:f.read(1<<20),b""):h.update(part)
    end=path.stat()
    if (st.st_size,st.st_mtime_ns,st.st_ino)!=(end.st_size,end.st_mtime_ns,end.st_ino):
        raise ValueError("changed during verification")
    return h.hexdigest()

def read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))

def checked_file(cad,state,key,relative):
    row=state["artifacts"][key]
    if Path(row["path"]).as_posix()!=relative:
        raise ValueError("unexpected artifact pointer")
    target=safe(cad,row["path"])
    if not re.fullmatch(r"[0-9a-f]{64}",row["sha256"]) or sha(target)!=row["sha256"]:
        raise ValueError(key+" hash mismatch")
    return target

def report(work, job, *, cfg=None):
    if not ID.fullmatch(job):raise ValueError("not a canonical upload ID")
    work=work.resolve(strict=True)
    cfg=cfg or policy()
    out={"format":1,"mode":"READ_ONLY_DRY_RUN","job":job,"never_remove":ALWAYS_KEEP,
         "failure_debug_retention_days":cfg["fail_debug_days"],"eligible_after_exclusive_recheck":[],
         "hold":[],"video":[],"removed_files":0,"freed_bytes":0}
    try:
        receipt=safe(work,f"upload/{job}/receipt.json")
        state0=read(receipt)
        if state0["id"]!=job:raise ValueError("wrong receipt identity")
        out["disk_usage"]=owned_footprint(work,job)
        if state0.get("done") is not True or state0.get("viewer")!="PASS" or state0.get("video")!="PASS":
            out["hold"].append("Active, incomplete or failed job: keep original, cause, IDs, QA, logs, hashes; no verified immutable archive+expiry+unreferenced proof supplied")
            return out
        cad=safe(work,"cad/"+job)
        state=read(safe(cad,"state.json"))
        if state.get("input_sha256")!=state0["input_sha256"] or state.get("status")!="PASS":
            raise ValueError("CAD/receipt not a matching success")
        if not re.fullmatch(r"input\.(?:stp|step)",state0["name"],re.I):
            raise ValueError("unknown original input name")
        if sha(safe(receipt.parent,state0["name"]))!=state["input_sha256"]:
            raise ValueError("original changed")
        glb=checked_file(cad,state,"glb","export/model.glb")
        qa=read(checked_file(cad,state,"glb_qa","qa/glb-qa.json"))
        if qa.get("status")!="PASS" or qa["checks"]!={k:"PASS" for k in GATES}:
            raise ValueError("not six exact PASS gates")
        out["verified_cad"]={"six_pass":True,"glb_sha256":state["artifacts"]["glb"]["sha256"],
                             "input_sha256":state["input_sha256"],"glb_bytes":glb.stat().st_size}
        # Only one statically audited disposable: the converter uses mesh-data.json to build
        # the saved .blend. Preserve draft manifest, reopening data, QA and .blend. A reset/retry,
        # live consumer, absent archive, or a later untracked dependency must veto actual removal.
        blend=checked_file(cad,state,"blend","blender/model.blend")
        p=cad/"geometry"/"mesh-data.json"
        if p.is_file():
            p=safe(cad,"geometry/mesh-data.json")
            if any(Path(a["path"]).as_posix()=="geometry/mesh-data.json" for a in state["artifacts"].values()):
                raise ValueError("candidate is an official artifact")
            out["eligible_after_exclusive_recheck"].append({
               "path":str(p.relative_to(work)),"bytes":p.stat().st_size,"kind":"conversion mesh cache",
               "required_before_action":"verified archive and offline demo; exclusive worker lock; repeat source/GLB/six-gate/scene hashes and dependency inspection under lock",
               "preserved_scene_bytes":blend.stat().st_size})
        films=safe(work,"jobs") if (work/"jobs").exists() else None
        if films:
            for d in films.iterdir():
                if re.fullmatch(re.escape(job)+r"-(?:showcase|exploded|turntable)-[0-9a-f]{12}",d.name):
                    out["video"].append(media_plan(work,d,job,state))
        if read(receipt)!=state0:
            raise ValueError("receipt changed; rerun after quiescence")
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        out["eligible_after_exclusive_recheck"]=[]
        out["hold"].append("Fail closed: "+str(exc))
    return out

def media_plan(work,target,job,cad):
    status={"attempt":target.name,"frame_disposition":"KEEP","deleted":0}
    try:
        target=safe(work,str(target.relative_to(work)))
        s=read(safe(target,"state.json"))
        q=s["media_qa"]
        c=s["config"]
        if not (s.get("status")=="PASS" and s.get("publish_pending") is False and s.get("job")==target.name
            and c["product_id"]==job and c["input_sha256"]==cad["input_sha256"]
            and c["glb_sha256"]==cad["artifacts"]["glb"]["sha256"]
            and c["glb_qa_sha256"]==cad["artifacts"]["glb_qa"]["sha256"]
            and q.get("status")=="PASS" and q.get("full_decode") is True):
            raise ValueError("no fully bound completed MP4")
        f=safe(target,s["candidate"])
        if (f.suffix.lower()!=".mp4" or f.name.lower().endswith(".part.mp4")
            or not re.fullmatch(r"[0-9a-f]{64}",q["video_sha256"]) or sha(f)!=q["video_sha256"]):
            raise ValueError("final MP4 missing/changed")
        if not (q["fps"]==30 and q["frames"]==c["seconds"]*30
            and abs(Fraction(q["duration"])-Fraction(c["seconds"])) <= Fraction(1,30)):
            raise ValueError("duration not verified")
        status.update(verified_mp4=True,mp4_sha256=q["video_sha256"],duration=q["duration"],
                      full_decode=True,mode=s.get("mode","review"))
        # The approved standard path refers back to the REVIEW attempt frame ledger and PNGs;
        # hashing just the MP4 is not evidence that no future standard/approved render needs its frames.
        status["reason"]=("Review source frames feed later approved render: do not detach."
            if status["mode"]=="review" else "No authoritative exclusive closed dependency graph; keep actual frames.")
    except (OSError, KeyError, ValueError, TypeError, AttributeError, ZeroDivisionError) as exc:
        status["reason"]="Not eligible: "+str(exc)
    return status

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work",type=Path);parser.add_argument("job")
    args=parser.parse_args()
    print(json.dumps(report(args.work,args.job),ensure_ascii=True,indent=2))
