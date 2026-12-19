"""Private backup of one explicitly identified IVA12 production maintenance test file."""
import hashlib, json, os, uuid, zipfile
from pathlib import Path
from retention12_production_pin import WORK, exact_plan, stock
from retention12_support import facts

JOB="upload-5ca8b653a509c6f7"
SHA="b870b87eb469ad4601c8327cace14ace524a45e0df27d7db572a1e065d4122f0"
DEST=Path(r"X:\IVA-SAMPLE-VERIFY\evidence\retention\private-production-pilot")
LABEL="IVA12-DEDICATED-RETENTION-PILOT-Assembly-Jig.stp"

def main():
    p=WORK/f"cad/{JOB}/geometry/mesh-data.json"
    receipt=stock.safe(WORK,f"upload/{JOB}/receipt.json")
    if stock.read(receipt).get("display_name")!=LABEL:
        raise SystemExit("HOLD: production test label changed")
    source_plan=exact_plan(JOB)
    w=source_plan["fact"]
    r=stock.report(WORK,JOB)
    videos=[x for x in r["video"] if x.get("verified_mp4") and x.get("full_decode")]
    if not source_plan["stock_candidate"] or not source_plan["receipt_done"] or source_plan["receipt_video"]!="PASS" or not videos:
        raise SystemExit("HOLD: production video not yet terminal with complete decode QA")
    if w["sha256"]!=SHA or w["size_bytes"]!=45399 or w["link_count"]!=1 or w["attempt_id"]!="cad-1":
        raise SystemExit("HOLD: source identity disagrees with sealed pilot plan")
    data=p.read_bytes()
    if hashlib.sha256(data).hexdigest()!=SHA:
        raise SystemExit("HOLD: source read mismatch")
    DEST.mkdir(exist_ok=True)
    if DEST.resolve(strict=True)!=DEST or any(getattr(n.lstat(),"st_file_attributes",0)&0x400 for n in (DEST,*DEST.parents)):
        raise SystemExit("HOLD: destination not a plain isolated vault")
    volume_before=facts.free()
    if volume_before["C"]<25*2**30 or volume_before["D"]<36*2**30+65536:
        raise SystemExit("HOLD: production volume protection")
    root=DEST/("verified-"+uuid.uuid4().hex)
    root.mkdir()
    archive=root/"mesh-data.private.zip"
    with archive.open("xb") as file:
        with zipfile.ZipFile(file,"w",compression=zipfile.ZIP_STORED) as z:
            z.writestr("mesh-data.json",data)
        file.flush()
        os.fsync(file.fileno())
    archive_sha=facts.hash_file(archive)
    a=facts.physical(archive)
    with zipfile.ZipFile(archive,"r") as z:
        if z.namelist()!=["mesh-data.json"] or z.testzip() is not None:
            raise SystemExit("HOLD: invalid ZIP member")
        from_archive=z.read("mesh-data.json")
        if hashlib.sha256(from_archive).hexdigest()!=SHA or len(from_archive)!=w["size_bytes"]:
            raise SystemExit("HOLD: archive failed read-back")
        if data!=from_archive:
            raise SystemExit("HOLD: archive member bytes disagree")
    if archive_sha!=facts.hash_file(archive) or a["file_id"]==w["file_id"] or a["link_count"]!=1:
        raise SystemExit("HOLD: archive identity failed")
    verified_plan=exact_plan(JOB)
    if verified_plan["fact"]!=w or stock.read(receipt).get("display_name")!=LABEL:
        raise SystemExit("HOLD: source changed during copy, untouched original not claimed verified")
    index=dict(scope="PROD_READONLY",label=LABEL,job_id=JOB,attempt_id=w["attempt_id"],artifact_id=w["artifact_id"],
               relative_path=w["relative_path"],source_volume_id=w["volume_id"],source_file_id=w["file_id"],
               source_logical_bytes=w["size_bytes"],source_allocated_bytes=w["allocated_bytes"],source_sha256=SHA,
               archive_path=str(archive),archive_sha256=archive_sha,archive_allocated_bytes=a["allocated_bytes"],
               archive_logical_bytes=a["size_bytes"],archive_file_id=a["file_id"],source_six_cad_qa=True,
               video_full_decode_pass=len(videos),production_listener_before=source_plan["service_before"]["pid"],
               production_listener_after=verified_plan["service_after"]["pid"],estimated_same_volume_release_bytes=0,
               source_snapshot_unchanged=True,verified_independent_archive=True,production_fence_held=False,
               production_disposition="HOLD_NO_PRODUCTION_FENCE",production_moved=False,production_deleted=False,
               volumes_before=volume_before,volumes_after=facts.free())
    with (root/"pilot-index.json").open("x",encoding="utf8") as out:
        json.dump(index,out,indent=2,ensure_ascii=True)
        out.write("\n")
    print(json.dumps(index,indent=2,ensure_ascii=True))

if __name__=="__main__":
    main()
