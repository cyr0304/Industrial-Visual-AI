"""New attempt video callbacks for the native Worker. Store is the only mutable authority."""
from __future__ import annotations
import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from retention12_support.facts import canonical, physical

HEX = re.compile(r"[a-f0-9]{64}")
JOB = re.compile(r"upload-[a-f0-9]{16}")
FRAME = re.compile(r"frames-(\d{6})/(\d{6})\.png")
READ_ROLES = {"STEP", "GLB", "QA", "BLEND", "SCENE_MANIFEST", "RESULT_POINTER"}
# Registry never grants retention just because this module reports completion.
ROLES = READ_ROLES | {"FRAME", "FRAME_LEDGER", "FRAME_POSES", "VIDEO_CONFIG", "RENDER_SCRIPT", "ENCODE_OVERLAY", "ENCODE_AUDIO", "FFMPEG_TEMP", "MP4", "THUMBNAIL", "LOG", "PROBE", "ENCODER_SCRATCH"}
def utc():
    return datetime.now(timezone.utc).isoformat()

def sha(p):
    with p.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()

def exact_file(root, path, *, exists=True):
    """Absolute canonical paths only; do not follow aliases/reparse points."""
    root, path = Path(root), Path(path)
    if not root.is_absolute() or not path.is_absolute() or not path.is_relative_to(root):
        raise ValueError("PROTECTED outside owned work root")
    rel = path.relative_to(root).as_posix()
    if not canonical(rel) or any(part.split(".", 1)[0].upper() in
                                 {"CON","PRN","AUX","NUL",*(f"COM{i}" for i in range(1,10)),*(f"LPT{i}" for i in range(1,10))} for part in Path(rel).parts):
        raise ValueError("PROTECTED ambiguous relative name")
    for node in (*reversed(path.parents), path):
        if not node.exists() and not node.is_symlink():
            if node == path and not exists:
                continue
            raise ValueError("NOT_FOUND path component")
        entry = node.lstat()
        if stat.S_ISLNK(entry.st_mode) or getattr(entry,"st_file_attributes",0) & 0x400:
            raise ValueError("PROTECTED reparse path")
    if exists and (path.resolve(strict=True) != path or not path.is_file()):
        raise ValueError("PROTECTED artifact must be regular")
    return rel

def measured(root, p, expected=None):
    exact_file(root, p)
    a, b = p.stat(), physical(p)
    if b["link_count"] != 1:
        raise ValueError("PROTECTED unexpected hardlink")
    h = sha(p)
    c, d = p.stat(), physical(p)
    if (a.st_size,a.st_mtime_ns,a.st_ino,b) != (c.st_size,c.st_mtime_ns,c.st_ino,d) or (expected is not None and (not isinstance(expected,str) or not HEX.fullmatch(expected) or h != expected)):
        raise ValueError("HASH_MISMATCH unstable or unverified artifact")
    return dict(sha256=h,logical_bytes=a.st_size,allocated_bytes=b["allocated_bytes"],file_id=b["file_id"],volume_id=b["volume_id"],link_count=b["link_count"],mtime_ns=a.st_mtime_ns)

class VideoLifecycle:
    """One instance for exactly one newly admitted, native Attempt; no historical scans."""
    def __init__(self,store,scope,work,job,attempt,owner,*,ttl_s=21660):
        if not isinstance(job,str) or not JOB.fullmatch(job) or not isinstance(attempt,str) or not re.fullmatch(re.escape(job)+r"-(?:unified|showcase|turntable|exploded)-[0-9a-f]{12}",attempt):
            raise ValueError("CONFLICT invalid Job/Attempt binding")
        if getattr(store,"scope",scope)!=scope or Path(getattr(store,"work",work))!=Path(work):
            raise ValueError("CONFLICT wrong shared store binding")
        self.store,self.scope,self.work,self.job,self.attempt,self.owner=store,scope,Path(work),job,attempt,owner
        self.target=self.work/"jobs"/attempt
        self.ttl_s=ttl_s
        self.writers,self.records,self.seen,self.edges={},{},{},set()
        self.verified=False
        self.done=False

    def event(self,kind,payload,artifact=None,tag=""):
        ident=hashlib.sha256(json.dumps([self.scope,self.job,self.attempt,kind,artifact,tag],ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        data=dict(schema=1,scope=self.scope,event_id=ident,kind=kind,job_id=self.job,attempt_id=self.attempt,artifact_id=artifact,occurred_utc=utc(),payload=payload)
        # Byte-equivalent replay inside the worker. Restart does not reuse an Attempt without native recovery.
        prior=self.seen.get(ident)
        if prior:
            data["occurred_utc"]=prior["occurred_utc"]
            if data != prior: raise ValueError("CONFLICT changed event replay")
        ret=self.store.emit(data)
        self.seen[ident]=data
        return ret

    def key(self,p):
        return self.store.artifact_id(self.job,self.attempt,exact_file(self.work,p,exists=False))

    def stage(self,name):
        if self.done: raise ValueError("CONFLICT terminal attempt")
        self.event("ATTEMPT_STAGE",{"stage":name},tag=name)

    def source(self,path,role,expected_sha):
        p=Path(path)
        allowed=p.is_relative_to(self.work/"cad"/self.job) or (role=="RESULT_POINTER" and p.parent==self.work/"upload"/self.job/"video-variants" and p.name==self.attempt[len(self.job)+1:].split("-")[0]+".json")
        if not allowed or role not in READ_ROLES or not isinstance(expected_sha,str) or not HEX.fullmatch(expected_sha):
            raise ValueError("PROTECTED source not owned by same Job")
        rel=exact_file(self.work,p)
        key=self.key(p)
        if p in self.records and self.records[p][1].get("sha256")==expected_sha: return key
        pre=measured(self.work,p,expected_sha)
        self.event("ARTIFACT_CREATED",dict(relpath=rel,role=role,protected=True,regenerable=False,observation="PREEXISTING_INPUT_NOT_A_NEW_WRITE",**pre),key)
        token=self.store.acquire_use(key,self.owner,"read",self.ttl_s)
        try:
            info=measured(self.work,p,expected_sha)
            # Import exact identity on CREATED; do not invent previous write/QA transitions.
            if info != pre: raise ValueError("HASH_MISMATCH source changed at lease acquisition")
            self.records[p]=(role,info)
        finally:
            self.store.release_use(token)
        return key

    def edge(self,path,requires):
        child,parent=self.key(path),self.key(requires)
        if child==parent: raise ValueError("CONFLICT self dependency")
        if (child,parent) not in self.edges:
            self.event("DEPENDENCY_ADD",{"required_artifact_id":parent},child,tag=parent)
            self.edges.add((child,parent))

    def begin(self,path,role,inputs=()):
        p=Path(path); deps=tuple(map(Path,inputs))
        if self.done or role not in ROLES or not p.is_relative_to(self.target) or p.exists() or p in self.writers:
            raise ValueError("CONFLICT Attempt output requires unused exact path")
        if any(x not in self.records for x in deps):
            raise ValueError("UNKNOWN dependency")
        rel=exact_file(self.work,p,exists=False); key=self.key(p)
        self.event("ARTIFACT_CREATED",dict(relpath=rel,role=role,protected=role!="ENCODER_SCRATCH",regenerable=role in {"FRAME","THUMBNAIL","ENCODER_SCRATCH"}),key)
        tok=self.store.acquire_use(key,self.owner,"write",self.ttl_s)
        self.writers[p]=(tok,role)
        self.event("ARTIFACT_WRITING",dict(writer=self.owner),key)
        for x in deps: self.edge(p,x)
        return key

    def end(self,path,expected_sha=None):
        p=Path(path)
        token,role=self.writers[p]
        info=measured(self.work,p,expected_sha)
        self.event("ARTIFACT_PRODUCED",dict(**info,writer=None),self.key(p))
        self.store.release_use(token)
        del self.writers[p]
        self.records[p]=(role,info)
        return self.key(p)

    @contextmanager
    def use(self,paths,consumer):
        paths=tuple(map(Path,paths)); held=[]
        if not paths or len(set(paths))!=len(paths):raise ValueError("CONFLICT empty or duplicate read set")
        try:
            for p in paths:
                if p not in self.records:raise ValueError("UNKNOWN unregistered input")
                key=self.key(p)
                held.append(self.store.acquire_use(key,self.owner,"read",self.ttl_s))
                measured(self.work,p,self.records[p][1]["sha256"])
            yield
        finally:
            first=None
            for tok in reversed(held):
                try:self.store.release_use(tok)
                except Exception as error:first=first or error
            if first: raise first

    def verify_publication(self,final,qa_file,frame_ledger,frame_paths,*,decode_ok,probe_ok=True,decode_stage=None):
        final,qa_file,frame_ledger=map(Path,(final,qa_file,frame_ledger))
        frame_paths=tuple(map(Path,frame_paths))
        if not frame_paths or decode_ok is not True or probe_ok is not True or not isinstance(decode_stage,dict) or decode_stage.get("status")!="PASS" or not decode_stage.get("ended"):
            raise ValueError("UNKNOWN no successful native complete decode")
        if not (self.records.get(final,(None,))[0]=="MP4" and self.records.get(qa_file,(None,))[0]=="QA" and self.records.get(frame_ledger,(None,))[0]=="FRAME_LEDGER"):
            raise ValueError("CONFLICT wrong result roles")
        store=final.parent
        if not re.fullmatch(r"[0-9a-f]{64}",store.name) or store.parent!=self.target or qa_file!=store/"media-qa.json" or frame_ledger!=store/"frames.json" or final.suffix.lower()!=".mp4" or final.name.lower().endswith(".part.mp4"):
            raise ValueError("PROTECTED foreign or partial result")
        with self.use((final,qa_file,frame_ledger,*frame_paths),"publish-qa"):
            qa=json.loads(qa_file.read_bytes()); ledger=json.loads(frame_ledger.read_bytes())
            if qa.get("status")!="PASS" or qa.get("full_decode") is not True or type(qa.get("frames"))!=int or qa["frames"]!=len(frame_paths) or qa.get("video_sha256")!=self.records[final][1]["sha256"] or qa.get("frame_ledger_sha256")!=self.records[frame_ledger][1]["sha256"]:
                raise ValueError("HASH_MISMATCH native media QA")
            if len(ledger)!=len(frame_paths): raise ValueError("HASH_MISMATCH frame ledger length")
            for n,p in enumerate(frame_paths,1):
                rel=p.relative_to(store).as_posix(); match=FRAME.fullmatch(rel)
                if not match or int(match[1])!=1+30*((n-1)//30) or int(match[2])!=n or self.records[p][0]!="FRAME" or ledger.get(str(p.relative_to(store)),ledger.get(rel))!=self.records[p][1]["sha256"]:
                    raise ValueError("HASH_MISMATCH exact Attempt frame")
                self.edge(frame_ledger,p)
            self.edge(qa_file,frame_ledger)
            self.edge(final,qa_file); self.edge(final,frame_ledger)
            for p in (*frame_paths,frame_ledger,qa_file,final):
                payload={"qa_state":"PASS","sha256":self.records[p][1]["sha256"],"protected":True}
                if p==final:
                    template=self.attempt[len(self.job)+1:].split("-")[0]
                    payload.update(public_result_ref=f"/tasks/{self.job}/video-variants/{template}.mp4",permanent_result_dependency=True)
                self.event("ARTIFACT_QA_PASSED",payload,self.key(p))
            self.verified=True
            return self.records[final][1]["sha256"]

    def missing_frames(self, frame_ledger, count):
        """Read-only exact repair plan. Never rewrite a prior Attempt or mark missing as complete."""
        ledger=Path(frame_ledger); folder=ledger.parent
        if type(count)!=int or not 1<=count<=100000 or folder.parent!=self.target or not re.fullmatch(r"[0-9a-f]{64}",folder.name) or ledger.name!="frames.json":
            raise ValueError("CONFLICT invalid frame census")
        exact_file(self.work,ledger); refs=json.loads(ledger.read_bytes())
        if not isinstance(refs,dict): raise ValueError("UNKNOWN invalid frame manifest")
        indexed={}
        for raw,h in refs.items():
            name=raw.replace("\\","/"); match=FRAME.fullmatch(name)
            if not match or not isinstance(h,str) or not HEX.fullmatch(h) or name in indexed:raise ValueError("CONFLICT invalid frame reference")
            n=int(match[2]); chunk=int(match[1])
            if not 1<=n<=count or chunk!=1+30*((n-1)//30):raise ValueError("CONFLICT mismatched frame index")
            indexed[name]=h
        missing,changed=[],[]
        for n in range(1,count+1):
            name=f"frames-{1+30*((n-1)//30):06d}/{n:06d}.png"; p=folder/name
            if not p.exists() or name not in indexed:missing.append(n);continue
            exact_file(self.work,p)
            if sha(p)!=indexed[name]:changed.append(n)
        return {"missing":missing,"changed":changed,"expected":count,"attempt_id":self.attempt}

    def finish(self,status,reason=None,*,writers_exited=False):
        if self.done: raise ValueError("CONFLICT terminal attempt")
        if status=="PASS" and (not self.verified or self.writers or writers_exited is not True): raise ValueError("UNKNOWN incomplete video cannot pass")
        if status not in {"PASS","FAIL","BLOCKED","DEFERRED","CANCELLED","INTERRUPTED","TIMEOUT"}:raise ValueError("UNKNOWN terminal status")
        if writers_exited is True:
            for p,(tok,role) in list(self.writers.items()):
                self.store.release_use(tok)
                del self.writers[p]
        terminal={"DEFERRED":"HELD","BLOCKED":"REJECTED","INTERRUPTED":"ABORTED","TIMEOUT":"FAIL"}.get(status,status)
        self.event("ATTEMPT_FINISH",dict(final_state=terminal,native_state=status,failure_reason=reason,writer_exit_verified=writers_exited is True,unclosed_writers=len(self.writers)))
        self.done=True

