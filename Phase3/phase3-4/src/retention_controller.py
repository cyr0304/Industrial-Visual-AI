"""Controller-owned integration for an expressly sealed, read-only test maintenance profile."""
from contextlib import contextmanager
from datetime import datetime,timezone
import msvcrt
import os
from pathlib import Path
import stat
from threading import Event, Lock

from retention_quarantine import ATTEMPT, sealed, verify_aliases, _quarantine_under_controller
from retention_worker import _run, previous, safe_optional, valid_config, runtime_file, STOP
from storage_retention import ID, read, safe
from retention_archive import ZIP, pin, proof_for

TERMINAL={"PASS","BLOCKED","FAIL","CANCELLED"}
MAX_OWNED_BYTES=128*(1<<20)
MAX_OWNED_ENTRIES=5000

def scope(root,source):
    repo=source.resolve().parents[2]
    slot=repo.parent
    lex=Path(root).absolute()  # do not erase junction/reparse components before checking them
    if repo.name!="repo" or slot.name!="retention-candidate" or not lex.is_relative_to(slot) or lex.is_relative_to(repo):
        raise ValueError("Only the separate retention-candidate fixture namespace is allowed")
    # The full path below the independent slot (not only the last directory) is checked.
    target=safe(slot,lex.relative_to(slot).as_posix())
    if target.resolve(strict=True)!=lex or target==slot:
        raise ValueError("Unexpected fixture route")
    return sealed(target)

def bound(root):
    """Finite metadata probe; no recursive unbounded audit or traversal of a junction."""
    pending=[root];files=0;total=0
    while pending:
        d=pending.pop()
        with os.scandir(d) as rows:
            for row in rows:
                found=row.stat(follow_symlinks=False)
                files+=1
                if getattr(found,"st_file_attributes",0)&0x400 or stat.S_ISLNK(found.st_mode):
                    raise ValueError("Fixture contains a reparse point")
                if stat.S_ISDIR(found.st_mode):
                    pending.append(row.path)
                elif stat.S_ISREG(found.st_mode):
                    total+=found.st_size
                else:
                    raise ValueError("Unsupported fixture entry")
                if files>MAX_OWNED_ENTRIES or total>MAX_OWNED_BYTES:
                    raise ValueError("Isolated fixture exceeds guarded audit envelope")

@contextmanager
def render_fence(work):
    # Same byte/lock file used by direct rendering, not a replacement lock.
    path=safe_optional(work,"queue.lock")
    if path.exists() and (not path.is_file() or path.stat().st_nlink!=1):
        raise ValueError("Unexpected fixture render lock")
    with path.open("a+b") as f:
        f.seek(0)
        try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:raise RuntimeError("Direct render lock busy; no maintenance") from exc
        try:yield
        finally:f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)

def quiescent(work):
    uploads=safe(work,"upload")
    for job in uploads.iterdir():
        if not ID.fullmatch(job.name):raise ValueError("Unknown object in sealed upload namespace")
        d=safe(uploads,job.name)
        row=read(safe(d,"receipt.json"))
        if (row.get("id")!=d.name or row.get("done") is not True
            or row.get("viewer") not in TERMINAL or row.get("video") not in TERMINAL):
            raise ValueError("Fixture has active or unknown upload receipts")
        variant=safe_optional(d,"video-variants")
        if variant.exists():
            for r in variant.glob("*.json"):
                one=read(safe(variant,r.name))
                if (r.stem not in {"showcase","turntable","exploded"} or one.get("status") not in TERMINAL
                    or one.get("retry_automatic") is True):
                    raise ValueError("Fixture has active or unknown video variants")

    jobs=safe(work,"jobs")
    for path in jobs.iterdir():
        if not ATTEMPT.fullmatch(path.name):
            raise ValueError("Unclassified direct-render attempt in maintenance work")
        d=safe(jobs,path.name)
        job=read(safe(d,"state.json"))
        if (job.get("job")!=d.name or job.get("status") not in TERMINAL
            or job.get("publish_pending") is True or job.get("retry_automatic") is True):
            raise ValueError("Pending or unknown direct-render attempt")

class MaintenanceProfile:
    def __init__(self,root,*,source):
        self.root,self.work,self.extract,self.hold=scope(root,source)
        self.stop=Event();self.guard=Lock()
        self.state="STARTING"
        self.pinned_archive=None
        self.replay_verified={ }
    def snapshot(self):
        with self.guard:
            return {"profile":"SEALED_READ_ONLY_MAINTENANCE","state":self.state,
                    "business_writes":False,"production_cleanup":False}
    def set(self,name):
        with self.guard:self.state=name
    def act(self,work,extract,hold,attempt,cfg):
        if (work,extract,hold)!=(self.work,self.extract,self.hold):
            raise ValueError("Maintenance scope changed")
        if self.stop.is_set():raise RuntimeError("Maintenance is stopping")
        # Both fences respected. Main already holds the true upload-controller lock.
        # Direct render queue.lock additionally protects the dry checks/move.
        with render_fence(work):
            bound(work);bound(extract);bound(hold)
            quiescent(work)
            old=previous(work,hold,attempt)
            if old=="ALREADY_QUARANTINED":
                row=read(safe(hold,attempt+".json"))
                archive=row.get("archive_proof")
                if not archive or archive.get("pin_sha256")!=self.pinned_archive:
                    raise ValueError("Already-isolated state has no matching archive pin")
                verified_zip=safe(self.root,ZIP)
                verified_manifest=safe(extract,"sha256.json")
                signature=tuple((st.st_dev,st.st_ino,st.st_mtime_ns,st.st_size)
                                for st in (p.stat() for p in (verified_zip,verified_manifest)))
                if self.replay_verified.get(attempt)!=signature:
                    if proof_for(self.root,extract,self.pinned_archive,archive["members"])!=archive:
                        raise ValueError("Committed archive proof no longer matches")
                    self.replay_verified[attempt]=signature
                verify_aliases(work,safe(hold,attempt),row,attempt)
            if old is not None:return old,None
            if self.stop.is_set():raise RuntimeError("Maintenance is stopping")
            def proof(paths):
                if self.pinned_archive is None:
                    self.pinned_archive=pin(self.root,extract)
                return proof_for(self.root,extract,self.pinned_archive,paths)
            def still_authorized():
                if self.stop.is_set() or runtime_file(self.root,STOP).exists():
                    raise RuntimeError("Maintenance stopped before quarantine commit")
                if valid_config(self.root)!=cfg:
                    raise ValueError("Policy changed before quarantine commit")
            return None,_quarantine_under_controller(work,extract,hold,attempt,
                                      datetime.now(timezone.utc),apply=True,archive_check=proof,
                                      pre_move=still_authorized)
    def run(self):
        self.set("RUNNING")
        try:
            # Anchor the archive at sealed-service startup, not first cleanup.
            # Explicitly disabled/unconfigured policies still report their primary status.
            if valid_config(self.root)["enabled"]:
                self.pinned_archive=pin(self.root,self.extract)
            finding=_run(self.root,apply=True,maintenance=self.act,stop_event=self.stop)
            self.set(finding["status"])
        except (OSError,ValueError,RuntimeError,TypeError,AttributeError,KeyError):
            # HTTP remains for read operations. No fallback may grant maintenance authority.
            self.set("POLICY_OR_RUNTIME_HOLD")
