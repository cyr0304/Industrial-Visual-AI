"""Exact read-only production CAD intermediate pin. Never archives, locks or moves."""
import argparse, json, re, urllib.request
from datetime import datetime, timezone
from pathlib import Path
from retention12 import observe_artifact
import storage_retention as stock

WORK=Path(r"X:\IVA_EXAMPLE_DATA\Production\Release\IVA04-08\Phase3\phase3-4\work\A")
STATE_FIELDS=("pid","state","frozen","active_workers","active_uploads","cad_lease","video_lease",
              "cad_pending","video_plans","video_live","cad_unfinished","video_unfinished","writer_handoff_hold")

def service():
    with urllib.request.urlopen("http://127.0.0.1:5340/api/production-state",timeout=8) as resp:
        data=json.loads(resp.read(256*1024))
    if Path(data["work"])!=WORK:
        raise ValueError("production profile does not own exact work root")
    return {k:data[k] for k in STATE_FIELDS}

def exact_plan(job):
    if not re.fullmatch(r"upload-[0-9a-f]{16}",job):raise ValueError("not canonical job")
    before=service()
    receipt_path=stock.safe(WORK,f"upload/{job}/receipt.json")
    cad=stock.safe(WORK,f"cad/{job}")
    state_path=stock.safe(cad,"state.json")
    receipt,state=stock.read(receipt_path),stock.read(state_path)
    if receipt["id"]!=job or state["status"]!="PASS" or state["input_sha256"]!=receipt["input_sha256"]:
        raise ValueError("receipt and terminal CAD state do not match")
    attempt=receipt["cad_attempt"]
    if type(attempt) is not int or attempt<1:raise ValueError("unbound CAD attempt")
    glb=stock.checked_file(cad,state,"glb","export/model.glb")
    blend=stock.checked_file(cad,state,"blend","blender/model.blend")
    qa=stock.read(stock.checked_file(cad,state,"glb_qa","qa/glb-qa.json"))
    if qa.get("status")!="PASS" or qa["checks"]!={k:"PASS" for k in stock.GATES}:
        raise ValueError("six exact CAD QA passes required")
    src=receipt["name"]
    if not re.fullmatch(r"input\.(?:stp|step)",src,re.I):
        raise ValueError("invalid STEP path")
    if stock.sha(stock.safe(receipt_path.parent,src))!=state["input_sha256"]:
        raise ValueError("source input hash mismatch")
    rel=f"cad/{job}/geometry/mesh-data.json"
    if any(Path(a["path"]).as_posix()=="geometry/mesh-data.json" for a in state["artifacts"].values()):
        raise ValueError("mesh listed as official artifact")
    stage=state.get("stages",{}).get("geometry",{})
    processes=stage.get("resources",[])
    exited=(stage.get("status")=="PASS" and bool(processes)
            and all(x.get("writer_tree_exit_verified") is True and x.get("remaining_descendants")==0 for x in processes))
    geometry_file=stock.safe(WORK,rel)
    observed_write=datetime.fromtimestamp(geometry_file.stat().st_mtime,timezone.utc).isoformat()
    row=observe_artifact(WORK,rel,scope="PROD_READONLY",job_id=job,attempt_id=f"cad-{attempt}",
                         role="CAD_MESH_WORKING_COPY",qa="PASS",phase="PRODUCED",
                         writer_state="EXIT_VERIFIED" if exited else "UNKNOWN",writer_id=f"geometry-{attempt}" if exited else None,
                         protected=True,include_sha=True,regenerable=True,completed_at=observed_write if exited else None)
    report=stock.report(WORK,job)
    after=service()
    if before!=after or receipt!=stock.read(receipt_path) or state!=stock.read(state_path):
        raise ValueError("before/after production evidence changed; rerun while idle")
    return dict(scope="PROD_READONLY", disposition="HOLD_NO_PRODUCTION_FENCE", fact=row,
                stock_candidate=any(Path(x["path"]).as_posix()==rel for x in report["eligible_after_exclusive_recheck"]),
                stock_hold=report["hold"], geometry_original_writer_exit_verified=bool(exited),
                completed_at_basis="latest stable file mtime, original geometry writer tree exit proved" if exited else None,
                receipt_done=receipt["done"], receipt_viewer=receipt["viewer"], receipt_video=receipt["video"],
                matching_viewer_and_blender_and_step=True, six_cad_qa_pass=True, dependencies_verified_closed=False,
                archive_created=False, moved=False, deleted=False, estimated_same_volume_release_bytes=0,
                service_before=before,service_after=after)

if __name__=="__main__":
    args=argparse.ArgumentParser()
    args.add_argument("job")
    print(json.dumps(exact_plan(args.parse_args().job),ensure_ascii=True,indent=2))
