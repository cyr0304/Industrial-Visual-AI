"""Read-only projection over a separately approved migration operator manifest and native QA outbox.
No writing on GET; never expose paths, relink legacy movies, or infer READY from filename."""
import re
from config import load
from iva14_facts import _plain, _rel, FactError
from iva14_runtime import _publication_id
from upload_variants import matches

ID = re.compile(r"upload-[0-9a-f]{16}\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
STATES = {"WAITING", "RUNNING", "UNAVAILABLE", "FAILED", "READY"}
FAILURES = (OSError, KeyError, TypeError, ValueError, FactError)

def migration_label(origin):
    if not isinstance(origin,str) or not ID.fullmatch(origin): raise ValueError("invalid source id")
    return "IVA-HISTORY-" + origin + ".step"

def native_target(v,owner,a,old_sha,h,*,expected_id=None):
    """Strict external GET gate only; never called by internal media() before promote/ATTEMPT_FINISH."""
    rt=getattr(v,"runtime14",None)
    if not rt or not ID.fullmatch(owner) or not v.valid_attempt(owner,"unified",a) or not HEX.fullmatch(h):raise ValueError("non-native binding")
    event=rt.store.read("event",_publication_id(owner,a))
    if not event or (event.get("job_id"),event.get("attempt_id"),event.get("kind"))!=(owner,a,"AUDIT_PUBLICATION_READY"):raise ValueError("publication missing")
    f=event["payload"];rel=_rel(f["final_rel"])
    if f.get("writer_exit_verified") is not True or (f["template"],f["input_sha256"],f["final_sha256"])!=("unified",old_sha,h):raise ValueError("outbox mismatch")
    file=rt.work/rel
    if file.parent.parent != rt.work/"jobs"/a:raise ValueError("cross-attempt path")
    _plain(file,check_file=True)
    key=rt.store.artifact_id(owner,a,rel)
    if (key,event.get("artifact_id"))!=(expected_id or key,key):raise ValueError("artifact mismatch")
    meta=rt.store.read("artifact",key); at=rt.store.read("attempt",(owner,a))
    if not meta or (meta.get("job_id"),meta.get("attempt_id"))!=(owner,a) or (meta.get("lifecycle_state"),meta.get("sha256"))!=("QA_PASSED",h) or not at or at.get("final_state")!="PASS":raise ValueError("native QA/terminal missing")
    for role in ("qa","ledger"):
        proof=rt.work/_rel(f[role+"_rel"]);_plain(proof,check_file=True)
        if proof.parent!=file.parent or not matches(proof,f[role+"_sha256"]):raise ValueError("evidence mismatch")
    if v.media(owner,"unified",a,old_sha)!=file or not matches(file,h):raise ValueError("native verification rejected")
    return key,file

def native_artifact(v, origin, row, old_sha):
    rt=v.runtime14
    owner=row["owner_job_id"];a=row["attempt_id"];h=row["sha256"]
    if not ID.fullmatch(owner) or owner==origin or not v.valid_attempt(owner,"unified",a) or not HEX.fullmatch(h): raise ValueError("invalid binding")
    dst=load(v.paths(owner)[0]/"receipt.json")
    if dst["id"]!=owner or dst["display_mode"]!="unified" or dst.get("display_name")!=migration_label(origin) or dst["input_sha256"]!=old_sha:raise ValueError("source identity mismatch")
    p=load(v.record_path(owner,"unified"))
    if (p.get("attempt"),p.get("status"))!=(a,"PASS"):raise ValueError("inactive attempt")
    if not isinstance(row["artifact_id"],str) or not row["artifact_id"]:raise ValueError("missing expected artifact identity")
    from iva14_5in_versions import SRC,view
    url=f"/tasks/{owner}/video-variants/unified.mp4"
    if origin==SRC:
        from iva14_5in_versions import A1
        (a,key,h),_=view(v)
        url=f"/tasks/{owner}/video-versions/"+("v1" if a==A1 else "v2")+".mp4"
    else:key,_=native_target(v,owner,a,old_sha,h,expected_id=row["artifact_id"])
    return {"owner_job_id":owner,"attempt_id":a,"artifact_id":key,"qa_status":"PASS","template":"unified","sha256":h,"video_url":url}

def projection(v, job, current):
    old=load(v.paths(job)[0]/"receipt.json")
    if old.get("id")!=job:raise ValueError("source mismatch")
    if old.get("display_mode")=="unified": return current
    result={"source_job_id":job,"state":"WAITING","reason":"尚无通过验收的新版全面展示。"}
    try:
        rt=getattr(v,"runtime14",None)
        if rt:
            path=rt.control/"history-showcase"/(job+".json");_plain(path,check_file=True)
            if path.exists():
                if path.stat().st_size>65536:raise ValueError("record too large")
                row=load(path)
                if row.get("schema")!=1 or row.get("source_job_id")!=job or row.get("source_sha256")!=old.get("input_sha256") or row["state"] not in STATES:raise ValueError("foreign sidecar")
                result["state"]=row["state"]
                reasons={"RUNNING":"正在生成新的全面展示。","UNAVAILABLE":"没有可验证的源文件或不满足迁移条件。","FAILED":"迁移未通过验证，原有影片保持不变。","WAITING":"等待生成新的全面展示。","READY":"新版影片已在原生发布记录中通过验证。"}
                result["reason"]=reasons[row["state"]]
                if type(row.get("archival_count")) is int and 0<=row["archival_count"]<=100:result["archival_count"]=row["archival_count"]
                if row["state"]=="RUNNING" and type(row.get("progress_pct")) is int and 0<=row["progress_pct"]<=100:result["progress_pct"]=row["progress_pct"]
                if row["state"]=="RUNNING" and row.get("owner_job_id"):
                    owner=row["owner_job_id"]
                    if not ID.fullmatch(owner) or owner==job: raise ValueError("invalid progress owner")
                    dst=load(v.paths(owner)[0]/"receipt.json")
                    if dst["id"]!=owner or dst["display_name"]!=migration_label(job) or dst["input_sha256"]!=old["input_sha256"]:raise ValueError("progress binding")
                    pointer=v.record_path(owner,"unified")
                    if pointer.exists():
                        current_attempt=load(pointer);a=current_attempt["attempt"]
                        if not v.valid_attempt(owner,"unified",a):raise ValueError("progress attempt")
                        if current_attempt["status"] in ("FAIL","BLOCKED"):
                            result.update(state="FAILED",reason="新版生成未完成；原有资产保持不变。")
                        if (state_path:=rt.work/"jobs"/a/"state.json").is_file():
                            _plain(state_path,check_file=True);s=load(state_path)
                            if s.get("job")!=a or s["config"]["product_id"]!=owner:raise ValueError("progress state")
                            total=s["config"]["seconds"]*30
                            stages=s.get("stages",{});marks=sorted(int(k[7:]) for k in stages if re.fullmatch("render-[0-9]{6}",k))
                            # A reported percentage is the verified fraction of rendered frames, not ETA.
                            if total>0 and marks:
                                done=sum(min(total,k+29)-k+1 for k in marks if 0<k<=total and stages["render-%06d"%k].get("status")=="PASS")
                                result["progress_pct"]=min(99,100*done//total)
                                result["reason"]="已完成 %d/%d 帧；成片还须通过验收。"%(done,total)
                if row["state"]=="READY":result["artifact"]=native_artifact(v,job,row,old["input_sha256"])
    except FAILURES:
        result={"source_job_id":job,"state":"FAILED","reason":"迁移记录或原生影片校验不一致；旧成果未修改。"}
    return {**current,"showcase_migration":result}
