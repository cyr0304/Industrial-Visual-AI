"""Production queue projection and operator-requested history lifecycle.

The native ledger and receipts remain immutable. This opt-in journal is separate from
automatic retention. Unproven or protected assets never enter a deletion intent.
"""
from contextlib import closing
from pathlib import Path
import ctypes
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time

from iva14_facts import _plain, _rel
from iva14_cleanup_native import held_snapshot
from retention12_support import native

ACTIVE = {"QUEUED", "RUNNING", "RETRYING"}
TERMINAL = {"PASS", "FAIL", "FAILED", "BLOCKED", "PARTIAL", "REJECTED",
            "CANCELLED", "CANCELED", "HOLD", "HELD", "ABORTED", "COMPLETED", "SUCCESS", "SUCCEEDED"}
KINDS = {"STEP", "GLB", "MP4", "VIDEO", "QA", "LOG", "BLEND", "SCENE_MANIFEST", "FRAME", "TEMP",
         "VIDEO_CONFIG", "MANIFEST"}
JOB = re.compile(r"upload-[0-9a-f]{16}\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")
SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(j TEXT PRIMARY KEY, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, j TEXT NOT NULL, action TEXT NOT NULL,
 at REAL NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pending(j TEXT PRIMARY KEY, plan TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS done(j TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY(j,path));
"""

def encode(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def classify(row, *, active=False, cad_only=False):
    cad = row.get("cad") or {}
    viewer, video = row.get("viewer"), row.get("video")
    if cad.get("assembly_compatibility") == "PARTIAL":
        return "archive", "PARTIAL", "装配关系未完全确认，不允许发布。"
    if cad.get("publish_authorized") is False:
        return "archive", "BLOCKED", "CAD 成果没有发布授权。"
    if active:
        return "active", next((s for s in (viewer, video) if s in ACTIVE), "RUNNING"), ""
    for value in (viewer, video):
        normalized = {"FAILED":"FAIL","CANCELED":"CANCELLED","HELD":"BLOCKED","HOLD":"BLOCKED"}.get(value,value)
        if normalized in {"FAIL","BLOCKED","PARTIAL","REJECTED","CANCELLED","ABORTED"}:
            return "archive", normalized, cad.get("reason") or row.get("message") or ""
    if viewer == "PASS" and (cad_only or (video == "PASS" and row.get("video_url"))):
        return "success", "PASS", ""
    return "archive", "INCOMPLETE", cad.get("reason") or row.get("message") or "未满足正式发布条件。"

def _sha(v):
    return hashlib.sha256(encode(v).encode()).hexdigest()

def _read_snapshot(path):
    with native.pinned_directories(path.parent):
        _plain(path, check_file=True)
        with native.exclusive(path) as f:
            return held_snapshot(f)

def _delete_one(path, expected):
    import msvcrt
    with native.pinned_directories(path.parent):
        _plain(path, check_file=True)
        with native.exclusive(path, move=True) as f:
            if held_snapshot(f) != expected:
                raise ValueError("文件身份或内容已变化，拒绝删除。")
            flag = ctypes.c_ubyte(1)
            if not native.rename_info(msvcrt.get_osfhandle(f.fileno()), 4, ctypes.byref(flag), ctypes.sizeof(flag)):
                raise ctypes.WinError(ctypes.get_last_error())

class History:
    def __init__(self, work, ledger=None, *, isolated=False, controller=None):
        self.work = Path(work).absolute()
        self.ledger = Path(ledger).absolute() if ledger else None
        prod = Path(r"X:\IVA_EXAMPLE_DATA\Production").absolute()
        if isolated and any(x is not None and (x == prod or prod in x.parents) for x in (self.work,self.ledger)):
            raise ValueError("Fixture scope cannot address production.")
        self.isolated = isolated
        self.controller = Path(controller).absolute() if controller else self.work / "control"
        self.db = self.controller / "project-history-v1.sqlite3"
        self.previews = {}

    def _db(self, write=False):
        _plain(self.db, check_file=True)
        if write:
            self.controller.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(self.db, timeout=4)
            c.execute("PRAGMA synchronous=FULL")
            c.executescript(SCHEMA)
            return c
        return sqlite3.connect(self.db.as_uri()+"?mode=ro", uri=True, timeout=4)

    def states(self):
        if not self.db.exists():
            return {}
        with closing(self._db()) as c:
            return dict(c.execute("SELECT j,status FROM projects"))

    def blocked(self, job):
        return self.states().get(job) in {"DELETING", "DELETED"}

    def _set(self,c,job,status):
        c.execute("INSERT INTO projects VALUES (?,?) ON CONFLICT(j) DO UPDATE SET status=excluded.status",(job,status))

    def _event(self,c,job,action,detail):
        c.execute("INSERT INTO events(j,action,at,detail) VALUES (?,?,?,?)",(job,action,time.time(),encode(detail)))

    def visibility(self, job, action):
        self.previews={key:v for key,v in self.previews.items() if v[0]!=job}
        current=self.states().get(job)
        if current in {"DELETING","DELETED"}:
            raise ValueError("已进入永久删除流程，无法恢复。")
        with closing(self._db(True)) as c,c:
            self._set(c,job,"REMOVED" if action=="remove" else "NORMAL")
            self._event(c,job,action,{})

    def _review(self,c,job,rows):
        """Only an independently reviewed exact allowlist can unlock a production leaf."""
        frozen=self.controller/"history-delete-approvals"/(job+".json")
        _plain(frozen,check_file=True)
        if not frozen.is_file() or frozen.stat().st_size>65536:
            return None
        doc=json.loads(frozen.read_text(encoding="utf8"))
        if (not isinstance(doc,dict) or doc.get("schema")!="IVA_HISTORY_DELETE_REVIEW_V1"
                or doc.get("job_id")!=job or doc.get("all_reference_sources_reviewed") is not True
                or doc.get("artifact_rows_sha256")!=_sha(sorted(rows))):
            return None
        refs={}
        shadow=self.controller/"history-showcase"
        _plain(shadow)
        if shadow.is_dir():
            paths=sorted(shadow.glob("*.json"))
            if len(paths)>1024:return None
            for path in paths:
                _plain(path,check_file=True)
                if path.stat().st_size>65536:return None
                raw=path.read_bytes()
                obj=json.loads(raw)
                if not isinstance(obj,dict) or job in (obj.get("owner_job_id"),obj.get("source_job_id")):
                    return None
                refs[path.name]=hashlib.sha256(raw).hexdigest()
        if doc.get("history_bindings_sha256")!=_sha(refs):
            return None
        if job in {"upload-b9cbd8b150f1e9a3","upload-4de63ef2eae31155"}:
            return None
        allowed=doc.get("exclusive_artifacts")
        path_by_id={r[0]:r[3] for r in rows}
        if (not isinstance(allowed,dict) or not allowed or len(allowed)>128
                or len(set(path_by_id.get(k,"").casefold() for k in allowed))!=len(allowed)
                or any(k not in path_by_id or path_by_id[k]!=v for k,v in allowed.items())):
            return None
        return allowed

    def _plan(self, job, *, resume=False):
        if not JOB.fullmatch(job):
            raise ValueError("无效的项目编号。")
        if not self.ledger or not self.ledger.is_file():
            return [], [], "没有可验证的资产账本。"
        base=self.work
        _plain(self.ledger,check_file=True)
        with closing(sqlite3.connect(self.ledger.as_uri()+"?mode=ro",uri=True,timeout=4)) as c:
            c.execute("BEGIN")
            rows=c.execute("SELECT k,j,a,path,sealed,body FROM artifacts WHERE j=?",(job,)).fetchall()
            active=c.execute("SELECT 1 FROM resources WHERE active=1 LIMIT 1").fetchone()
            a=c.execute("SELECT body FROM attempts WHERE j=?",(job,)).fetchall()
            active_attempt=any(json.loads(x[0]).get("final_state") not in TERMINAL for x in a)
            if not rows:
                return [], [], "没有该项目的已核验资产归属；正式和历史文件保持原样。"
            if active or active_attempt or not a:
                return [], [], "存在活动资源或未结束的任务。"
            owner=c.execute("SELECT body FROM jobs WHERE j=?",(job,)).fetchone()
            if self.isolated:
                if not owner or json.loads(owner[0]).get("history_delete_scope")!="ISOLATED_EXCLUSIVE_FIXTURE_V1":
                    return [], [], "缺少可信的专属清单。"
                authorized = None
            else:
                # A review binds exact ledger identities and cross-project data, not just a job id.
                # Read-only here: this API cannot create its own owner attestation.
                authorized=self._review(c,job,rows)
                if authorized is None:
                    grouped={}
                    inherited=False
                    pointers=self.controller/"history-showcase"
                    _plain(pointers)
                    if pointers.is_dir():
                        for index,pointer in enumerate(pointers.glob("*.json")):
                            if index>1023:break
                            _plain(pointer,check_file=True)
                            if pointer.stat().st_size>65536:continue
                            data=json.loads(pointer.read_text(encoding="utf8"))
                            inherited|=data.get("owner_job_id")==job and data.get("source_job_id")!=job
                    for k,_,_,path,_,body in rows:
                        x=json.loads(body)
                        kind=x.get("role","OTHER")
                        shared=(inherited and path.lower().endswith(".mp4")) or c.execute(
                            "SELECT 1 FROM deps d JOIN artifacts src ON src.k=d.k WHERE d.required=? AND src.j<>? LIMIT 1",
                            (k,job)).fetchone()
                        key=(kind,"shared" if shared else "protected" if x.get("protected") else "retained")
                        total=grouped.setdefault(key,[0,0]); total[0]+=1
                        total[1]+=x.get("logical_bytes") or 0
                    return [], [{"kind":kind,"name":f"{count} 项","bytes":size,"disposition":decision,
                                 "reason":"正式保护或尚未建立完整归属证明。"}
                                for (kind,decision),(count,size) in sorted(grouped.items())], "正式项目没有经过独立审核的归属清单，不能永久删除。"
            plans, public, seen = [], [], set()
            for k,j,a,path,sealed,body in rows:
                x=json.loads(body)
                rel=_rel(path)
                parts=rel.split("/")
                duplicate=rel.casefold() in seen
                seen.add(rel.casefold())
                same=c.execute("SELECT 1 FROM artifacts WHERE k<>? AND (path=? COLLATE NOCASE OR (json_extract(body,'$.volume_id')=? AND json_extract(body,'$.file_id')=?)) LIMIT 1",(k,path,x.get("volume_id"),x.get("file_id"))).fetchone()
                consumers=c.execute("SELECT 1 FROM deps d JOIN artifacts src ON src.k=d.k WHERE d.required=? AND src.j<>?",(k,job)).fetchone()
                held=c.execute("SELECT 1 FROM uses WHERE k=? UNION ALL SELECT 1 FROM intents WHERE k=? AND state='PENDING'",(k,k)).fetchone()
                row={"kind":x.get("role","OTHER"),"name":parts[-1],"bytes":x.get("logical_bytes")}
                if same or consumers:
                    public.append(dict(row,disposition="shared",reason="另一个资产或项目引用，保留文件。"));continue
                allowed_dir=parts[1] if len(parts)>2 else None
                dirs={job}
                if parts[0]=="jobs" and a.startswith(job+"-"):
                    dirs.add(a)
                if (authorized is not None and (k not in authorized or x.get("role")=="STEP"
                        or Path(parts[-1]).suffix.lower() in {".step",".stp",".p21"})) or held or duplicate or not sealed or x.get("protected") is not False or x.get("role") not in KINDS or not SHA.fullmatch(str(x.get("sha256",""))) or len(parts)<3 or parts[0] not in {"upload","cad","jobs","variants"} or allowed_dir not in dirs or parts[-1]=="receipt.json":
                    public.append(dict(row,disposition="protected",reason="受保护或归属尚未核实。"));continue
                f=base.joinpath(*parts)
                if resume and not f.exists():
                    plans.append({"path":rel,"snapshot":None});continue
                snap=_read_snapshot(f)
                if any(snap[t]!=x.get(t) for t in ("sha256","volume_id","file_id","logical_bytes")):
                    raise ValueError("账本与现有文件不一致，停止。")
                plans.append({"path":rel,"snapshot":snap})
                public.append(dict(row,disposition="delete",reason="已核实为专属资产。"))
        if authorized is not None and {x["path"] for x in plans} != set(authorized.values()):
            return [], public, "复核后的可删文件与批准清单不一致。"
        return plans, public, "" if plans else "没有可清除的专属文件。"

    def preview(self, job):
        self.previews={k:v for k,v in self.previews.items() if v[2]>time.monotonic()}
        previous=None
        if self.db.exists():
            with closing(self._db()) as c:
                previous=c.execute("SELECT plan FROM pending WHERE j=?",(job,)).fetchone()
        plan, files, reason=self._plan(job,resume=previous is not None)
        if previous and not reason:
            plan=json.loads(previous[0])
        eligible=bool(plan and not reason and self.states().get(job) in {"REMOVED","DELETING"})
        if plan and not eligible and not reason:
            reason="请先将项目从列表移除，再发起永久删除。"
        token=secrets.token_urlsafe(24) if eligible else None
        if token:
            self.previews[token]=(job,_sha(plan),time.monotonic()+180)
        return {"token":token,"eligible":eligible,"reason":reason,"files":files,
                "estimated_bytes":sum(x["snapshot"]["allocated_bytes"] for x in plan if x["snapshot"] is not None) if eligible else None}

    def purge(self, job, token):
        state=self.states().get(job)
        if state=="DELETED":
            return {"state":"DELETED","already_complete":True}
        if state not in {"REMOVED","DELETING"}:
            raise ValueError("项目已恢复或未移除，请重新预览。")
        proof=self.previews.pop(token,None)
        if not proof or proof[0]!=job or proof[2]<time.monotonic():
            raise ValueError("预览已过期或不匹配，请重新预览。")
        with closing(self._db(True)) as c:
            previous=c.execute("SELECT plan FROM pending WHERE j=?",(job,)).fetchone()
            plan,_,reason=self._plan(job,resume=previous is not None)
            if reason:
                raise ValueError(reason)
            if previous:
                old=json.loads(previous[0]); cur={x["path"]:x["snapshot"] for x in plan}
                if set(cur)!={x["path"] for x in old} or any(cur[x["path"]] not in (None,x["snapshot"]) for x in old):
                    raise ValueError("继续前发现归属、保护或文件身份变化，停止。")
                plan=old
            if _sha(plan)!=proof[1]:
                raise ValueError("依赖或文件已变化，请重新预览。")
            with c:
                if not previous:
                    c.execute("INSERT INTO pending VALUES (?,?)",(job,encode(plan)))
                self._set(c,job,"DELETING");self._event(c,job,"purge_intent",{"files":plan})
            for x in plan:
                rel=x["path"]; path=self.work.joinpath(*_rel(rel).split("/"))
                if c.execute("SELECT 1 FROM done WHERE j=? AND path=?",(job,rel)).fetchone():
                    if path.exists():
                        raise ValueError("已删除路径重新出现，停止。")
                    continue
                _plain(path)
                try:
                    path.lstat()
                except FileNotFoundError:
                    if not previous:
                        raise ValueError("预览后文件消失，停止。")
                    action="already_absent_after_intent"
                else:
                    _delete_one(path,x["snapshot"])
                    action="deleted"
                with c:
                    c.execute("INSERT INTO done VALUES (?,?)",(job,rel));self._event(c,job,action,x)
            with c:
                self._set(c,job,"DELETED");self._event(c,job,"purge_complete",{"count":len(plan)})
            return {"state":"DELETED","count":len(plan)}
