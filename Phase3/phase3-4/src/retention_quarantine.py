"""Opt-in maintenance for disposable encoder hardlink aliases in a sealed ISOLATED fixture.

Never enabled by upload_server. Only media/sequence aliases of archived PASS attempts;
never original frames or final artifacts. Moves aliases without committing deletion.
"""
import os
import re
import json
from pathlib import Path
from contextlib import nullcontext
from datetime import datetime, timezone, timedelta

from worker_scheduler import controller_lock
from storage_retention import ID, media_plan, read, report, safe, sha
from resource_guard import DEFAULT, policy

TOKEN = "IVA_ISOLATED_RETENTION_EXERCISE_V1"
ATTEMPT = re.compile(r"(upload-[0-9a-f]{16})-(showcase|turntable|exploded)-[0-9a-f]{12}")
DIGEST = re.compile(r"[0-9a-f]{64}")

def sealed(root):
    root = root.resolve(strict=True)
    if not re.fullmatch(r"retention-sandbox-[0-9a-f]{12}",root.name):
        raise ValueError("Refuse anything outside a dedicated isolated exercise root")
    marker=safe(root,"seal.json")
    if read(marker)!={"permission":TOKEN,"work":"work","extract":"verified-extract","hold":"quarantine"}:
        raise ValueError("Missing isolated maintenance seal")
    paths=tuple(safe(root,n) for n in ("work","verified-extract","quarantine"))
    if not all(p.is_dir() and p.stat().st_dev==root.stat().st_dev for p in paths):
        raise ValueError("All exercise paths must be independent same-volume directories")
    lock_path=safe(paths[0],"upload-controller.lock")
    if not lock_path.is_file() or lock_path.stat().st_nlink!=1:
        raise ValueError("Expected existing private controller lock")
    return root, *paths

def ended(value):
    t=datetime.fromisoformat(value.replace("Z","+00:00"))
    if t.tzinfo is None:raise ValueError("Unqualified end timestamp")
    return t.astimezone(timezone.utc)

def covers(extract, work, required):
    """Recheck independently extracted archive bytes, not ZIP metadata claims alone."""
    found=set()
    receipt=read(safe(extract,"sha256.json"))
    for p in required:
        name=p.relative_to(work).as_posix()
        if name in found:continue
        found.add(name)
        expected=receipt.get(name,"")
        copy=safe(extract,name)
        if (not DIGEST.fullmatch(expected) or p.stat().st_size != copy.stat().st_size
                or p.samefile(copy) or sha(p)!=expected or sha(copy)!=expected):
            raise ValueError("Missing or changed archive/readback bytes: "+name)
    return len(found)

def verified(work, extract, attempt, now, *, archive_check=None):
    matched=ATTEMPT.fullmatch(attempt)
    if not matched:raise ValueError("Not an upload variant attempt")
    job,template=matched[1],matched[2]
    receipt=safe(work,f"upload/{job}/receipt.json")
    top=read(receipt)
    summary=report(work,job)
    if summary["hold"] or not summary.get("verified_cad",{}).get("six_pass"):
        raise ValueError("Job does not have a stable terminal CAD/film release")
    variants=safe(work,f"upload/{job}/video-variants")
    current=safe(variants,template+".json")
    record=read(current)
    if record.get("attempt")!=attempt or record.get("status")!="PASS":
        raise ValueError("Refuse historical, non-PASS or mismatched attempt")
    active_records=[safe(variants,f.name) for f in variants.glob("*.json")]
    for f in active_records:
        if read(f).get("status") not in {"PASS","BLOCKED","FAIL","CANCELLED"}:
            raise ValueError("Active or unknown variant in this job")
    cad=safe(work,f"cad/{job}/state.json")
    cadstate=read(cad)
    attempt_dir=safe(work,"jobs/"+attempt)
    state_file=safe(attempt_dir,"state.json")
    s=read(state_file)
    media=media_plan(work,attempt_dir,job,cadstate)
    if not media.get("verified_mp4") or s["config"]["template"] != template:
        raise ValueError("MP4 not fully accepted and bound")
    retention_days=policy()["fail_debug_days"]
    if archive_check is not None:
        # An unrelated host override may make a stricter choice, never shorten the
        # source-approved interval for the integrated only-tested fixture mode.
        retention_days=max(policy(DEFAULT)["fail_debug_days"],retention_days)
    oldest=now-timedelta(days=retention_days)
    if max(ended(s["ended"]),datetime.fromtimestamp(state_file.stat().st_mtime,timezone.utc))>oldest:
        raise ValueError("Retention interval not elapsed")
    final=safe(attempt_dir,s["candidate"])
    base=final.parent
    if not re.fullmatch(r"[0-9a-f]{64}",base.name) or base.parent!=attempt_dir:
        raise ValueError("Unexpected store layout")
    ledger=safe(base,"frames.json")
    if sha(ledger)!=s["media_qa"]["frame_ledger_sha256"]:
        raise ValueError("Frame ledger changed")
    frames=read(ledger)
    # Reviews' original frame ledger must retain all independently named source frames.
    # Refuse linked-from-other attempts and non-review layouts; those require broader evidence.
    if s.get("mode")!="review" or s["media_qa"]["frames"]!=len(frames):
        raise ValueError("Not a self-contained review encoder scratch projection")
    seq=safe(base,"media/sequence")
    listed=list(seq.iterdir())
    byname={}
    actual_sources=[]
    media_qa_file=safe(base,"media-qa.json")
    if read(media_qa_file)!=s["media_qa"]:raise ValueError("Media QA mismatch")
    required=[receipt,current,cad,state_file,final,ledger,media_qa_file,
              safe(receipt.parent,top["name"]),
              safe(cad.parent,cadstate["artifacts"]["glb"]["path"]),
              safe(cad.parent,cadstate["artifacts"]["glb_qa"]["path"]),
              safe(cad.parent,cadstate["artifacts"]["blend"]["path"])]
    for relative,digest in frames.items():
        if not re.fullmatch(r"frames-[0-9]{6}[/\\][0-9]{6}\.png",relative) or not DIGEST.fullmatch(digest):
            raise ValueError("Bad original frame ledger entry")
        orig=safe(base,relative)
        if orig.name in byname or not orig.is_file() or sha(orig)!=digest:
            raise ValueError("Original frame invalid/duplicate")
        byname[orig.name]=(orig,digest)
        actual_sources.append(orig)
    if {p.name for p in listed}!=set(byname):
        raise ValueError("Scratch aliases not an exact projection of original frames")
    for p in listed:
        alias=safe(seq,p.name)
        orig,digest=byname[p.name]
        if not alias.samefile(orig) or alias.stat().st_nlink<2 or sha(alias)!=digest:
            raise ValueError("Not an expected disposable alias")
    # No generated record may reference this scratch directory. The allowlisted encoder
    # always reconstructs it from originals for a future pass; never detach originals.
    for p in (receipt,state_file,ledger,cad,*active_records):
        if re.search(r"media[/\\]+sequence",p.read_text(encoding="utf-8"),re.I):
            raise ValueError("Current record references scratch explicitly")
    paths=required+active_records+actual_sources+listed
    count=covers(extract,work,paths)
    row={"job":job,"attempt":attempt,"archived_and_rechecked":count,
         "aliases":len(listed),"candidate":seq.relative_to(work).as_posix(),
         "ledger_sha256":s["media_qa"]["frame_ledger_sha256"],
         "alias_hashes":{name:digest for name,(_,digest) in byname.items()},
         "report":"Names only; underlying original file blocks remain intentionally allocated"}
    if archive_check is not None:
        row["archive_proof"]=archive_check({p.relative_to(work).as_posix() for p in paths})
        # A second look after the longest proof avoids acting on a changed ledger.
        if sha(ledger)!=row["ledger_sha256"] or sha(state_file)!=row["archive_proof"]["members"][state_file.relative_to(work).as_posix()]:
            raise ValueError("Release evidence changed during archive recheck")
    return seq,row

def quarantine(root, attempt, *, enable=None, simulate_now=None):
    root,work,extract,hold=sealed(root)
    now=simulate_now or datetime.now(timezone.utc)
    if enable is not None and enable!=TOKEN:raise ValueError("Wrong explicit opt-in")
    if simulate_now is not None and enable is not None:
        raise ValueError("Cannot simulate time when applying a retention change")
    with controller_lock(work):
        return _quarantine_under_controller(work,extract,hold,attempt,now,apply=enable is not None)

def _quarantine_under_controller(work,extract,hold,attempt,now,*,apply,archive_check=None,pre_move=None):
    """Private entry for the service's exclusively leased, maintenance-only fixture profile."""
    seq,row=verified(work,extract,attempt,now,archive_check=archive_check)
    dest=hold/attempt
    evidence=hold/(attempt+".json")
    for p in (dest,evidence):
        try:p.lstat()
        except FileNotFoundError:continue
        raise FileExistsError("Do not overwrite earlier quarantine")
    if not apply:return {**row,"mode":"DRY_RUN","freed_bytes":0}
    if pre_move is not None:pre_move()
    # A single WAL entry covers the only atomic move (one bounded directory of aliases).
    with evidence.open("x",encoding="utf-8") as f:
        json.dump({**row,"source_utc":now.isoformat(),"mode":"PENDING_UNDOABLE_MOVE"},f)
        f.flush();os.fsync(f.fileno())
    seq.rename(dest)
    return {**row,"mode":"QUARANTINED","freed_bytes":0}

def undo(root, attempt, *, enable=None, require_integrated=False):
    if enable!=TOKEN or not ATTEMPT.fullmatch(attempt):raise ValueError("Undo not explicitly opted in/invalid attempt")
    root,work,extract,hold=sealed(root)
    with controller_lock(work):
        row=read(safe(hold,attempt+".json"))
        dest=safe(hold,attempt)
        archive=row.get("archive_proof")
        if require_integrated and not archive:
            raise ValueError("Use an integrated candidate WAL to undo")
        if archive is not None:
            from retention_archive import proof_for
            from retention_controller import render_fence, scope, quiescent, bound
            if scope(root,Path(__file__).resolve().parent)!=(root,work,extract,hold):
                raise ValueError("Inverse action outside candidate slot")
            lock=render_fence(work)
        else:
            lock=nullcontext()
        with lock:
            if archive is not None:
                bound(work);bound(extract);bound(hold)
                quiescent(work)
                if proof_for(root,extract,archive["pin_sha256"],archive["members"])!=archive:
                    raise ValueError("Original ZIP proof changed; cannot undo")
            return restore_aliases(work,dest,row,attempt)


def verify_aliases(work,dest,row,attempt):
    relative=Path(row["candidate"])
    if (row["attempt"]!=attempt or len(relative.parts)!=5 or
        list(relative.parts[:2])!=["jobs",attempt] or relative.parts[-2:]!=("media","sequence")):
        raise ValueError("Unexpected quarantine journal")
    parent=safe(work,str(relative.parent))
    target=parent/"sequence"
    if target.exists() or target.is_symlink():raise FileExistsError("Cannot overwrite a reconstructed sequence")
    candidates=list(dest.iterdir())
    if len(candidates)!=row["aliases"] or not candidates:
        raise ValueError("Changed quarantine")
    # Verify integrity and original link identities again before restoration.
    ledger_path=safe(parent.parent,"frames.json")
    if "ledger_sha256" in row and sha(ledger_path)!=row["ledger_sha256"]:
        raise ValueError("Original action ledger changed; cannot undo")
    ledger=read(ledger_path)
    sources={Path(k).name:(k,d) for k,d in ledger.items()}
    if "alias_hashes" in row and {k:d for k,(_,d) in sources.items()}!=row["alias_hashes"]:
        raise ValueError("Original action frame hashes changed; cannot undo")
    for p in candidates:
        rel,d=sources[p.name]
        if not safe(dest,p.name).samefile(safe(parent.parent,rel)) or sha(p)!=d:
            raise ValueError("Changed originals/aliases; leave evidence quarantined")
    return target


def restore_aliases(work,dest,row,attempt):
    target=verify_aliases(work,dest,row,attempt)
    dest.rename(target)
    return {**row,"mode":"RESTORED","freed_bytes":0}


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("attempt")
    parser.add_argument("--apply-isolated",action="store_true",
                        help="Explicitly enable one reversible rename in an independently sealed test exercise")
    parser.add_argument("--undo",action="store_true",help="Restore aliases; also requires --apply-isolated")
    args=parser.parse_args()
    token=TOKEN if args.apply_isolated else None
    if args.apply_isolated and not args.undo:
        parser.error("Standalone apply is disabled; use upload_server's sealed maintenance profile")
    try:
        if args.undo:
            from retention_controller import scope
            scope(args.root,source=Path(__file__).resolve().parent)
            output=undo(args.root,args.attempt,enable=token,require_integrated=True)
        else:
            output=quarantine(args.root,args.attempt)
        print(json.dumps(output,ensure_ascii=True,indent=2))
    except (ValueError,TypeError,OSError,RuntimeError,KeyError) as exc:
        parser.exit(1,"Retention HOLD: "+str(exc)+"\n")
