"""Opt-in resident retention exercise for an isolated sealed fixture only.

This is not a registered service, scheduled task, or part of the upload runner.
No originals, release files, QA, or frame assets are deleted.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import math
import msvcrt
import os
import time
from uuid import uuid4
from zipfile import BadZipFile
from zlib import error as DecompressError
import stat

from retention_quarantine import ATTEMPT, TOKEN, quarantine, sealed
from storage_retention import read, safe
from worker_scheduler import controller_lock

FIELDS={"schema","enabled","interval_seconds","attempts"}
POLICY="resident-policy.json"
STOP="resident.stop"
EVENTS="resident-events.jsonl"
LEASE="resident.lock"
MAX_JOURNAL_BYTES=8*(1<<20)

def valid_config(root):
    """Missing policy is a closed failure; explicit enabled=false is a no-op."""
    def unique(pairs):
        obj={}
        for k,v in pairs:
            if k in obj:raise ValueError("Duplicate resident policy key")
            obj[k]=v
        return obj
    def no_constants(_):
        raise ValueError("Invalid resident numeric literal")
    p=safe(root,POLICY)
    if p.stat().st_size>8192 or p.stat().st_nlink!=1 or not p.is_file():raise ValueError("Policy exceeds size limit")
    c=json.loads(p.read_text(encoding="utf-8-sig"),object_pairs_hook=unique,parse_constant=no_constants)
    if (not isinstance(c,dict) or set(c)!=FIELDS or type(c["schema"]) is not int or c["schema"]!=1
        or type(c["enabled"]) is not bool or type(c["interval_seconds"]) not in (int,float)
        or not math.isfinite(c["interval_seconds"]) or not .25<=c["interval_seconds"]<=600
        or type(c["attempts"]) is not list or len(c["attempts"])>8
        or any(not isinstance(x,str) or not ATTEMPT.fullmatch(x) for x in c["attempts"])
        or len(set(c["attempts"]))!=len(c["attempts"])):
        raise ValueError("Invalid resident policy")
    return c

def safe_optional(root,name):
    candidate=root/name
    try:
        candidate.lstat()
    except FileNotFoundError:
        return candidate
    return safe(root,name)

def runtime_file(root,name):
    p=safe_optional(root,name)
    try:
        st=p.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
            raise ValueError("Unexpected retained runtime telemetry or lease file")
    except FileNotFoundError:
        pass
    return p

@contextmanager
def lease(root):
    """One resident process per seal, independent of the upload-controller lock."""
    path=runtime_file(root,LEASE)
    with path.open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:
            raise RuntimeError("Another isolated resident already holds the lease") from exc
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)

def record(log,boot,event,**data):
    row=dict(utc=datetime.now(timezone.utc).isoformat(),
             monotonic_ns=time.monotonic_ns(),boot=boot,event=event,**data)
    line=json.dumps(row,ensure_ascii=True,allow_nan=False)+"\n"
    # The isolated sweeper must never substitute output churn with an unbounded log.
    if os.fstat(log.fileno()).st_size+len(line)+1>MAX_JOURNAL_BYTES:
        raise OSError("Resident journal ceiling reached; pause and retain existing evidence")
    log.write(line)
    log.flush()
    os.fsync(log.fileno())

def previous(work,hold,attempt):
    """Never repeat or automatically repair an ambiguously journaled move.

    If a process dies after journal/fsync, the next process can classify the two
    dispositions unambiguously for continued processing of other attempts.
    """
    p=safe_optional(hold,attempt+".json")
    moved=safe_optional(hold,attempt)
    if not p.exists():
        if moved.exists():raise ValueError("Orphan quarantine directory")
        return None
    row=read(p)
    path=Path(row["candidate"])
    if (row.get("attempt")!=attempt or row.get("mode")!="PENDING_UNDOABLE_MOVE"
        or len(path.parts)!=5 or path.parts[:2]!=("jobs",attempt)
        or path.parts[-2:]!=("media","sequence") or path.is_absolute()
        or ".." in path.parts):
        raise ValueError("Invalid quarantine journal; no automatic action")
    parent=safe(work,str(path.parent))
    source=safe_optional(parent,"sequence")
    if source.exists() and not moved.exists():
        # Could be a successfully restored item or an interruption before rename.
        return "JOURNALED_OR_RESTORED_HOLD"
    if moved.is_dir() and not source.exists():
        return "ALREADY_QUARANTINED"
    return "INCONSISTENT_JOURNAL_HOLD"

def run(root, *, apply=False):
    return _run(root,apply=apply)

def _run(root, *, apply=False, maintenance=None, stop_event=None):
    root,work,extract,hold=sealed(root)
    halted=lambda: (stop_event is not None and stop_event.is_set()) or runtime_file(root,STOP).exists()
    cfg=valid_config(root)
    if not apply or not cfg["enabled"]:
        return {"status":"DISABLED","policy_enabled":cfg["enabled"],"opt_in":apply,"scans":0}
    boot=uuid4().hex
    with lease(root):
        logfile=runtime_file(root,EVENTS)
        with logfile.open("a+",encoding="utf-8") as log:
            # Standalone tail repair for an interrupted append, never overwrite prior evidence.
            log.seek(0,os.SEEK_END)
            tail=log.tell()
            if tail:
                # All lines emitted here are ASCII. Read a one-byte non-empty tail to separate
                # an interrupted append from newly appended audit events.
                with logfile.open("rb") as raw:
                    raw.seek(-1,os.SEEK_END)
                    if raw.read(1)!=b"\n":log.write("\n")
            record(log,boot,"startup",pid=os.getpid(),interval_seconds=cfg["interval_seconds"])
            index=0
            while not halted():
                try:
                    current=valid_config(root)
                    # No unattended hot reconfigure. A closed stop is auditable and cannot be
                    # disabled and instantly resumed under a different policy mid-sweep.
                    if current!=cfg:raise ValueError("Policy changed; explicit isolated restart required")
                except (OSError,ValueError):
                    record(log,boot,"policy_hold",cycle=index)
                    return {"status":"POLICY_HOLD","boot":boot,"scans":index}
                index+=1
                record(log,boot,"sweep_begin",cycle=index)
                for attempt in cfg["attempts"]:
                    if halted():break
                    if os.fstat(log.fileno()).st_size > MAX_JOURNAL_BYTES-8192:
                        record(log,boot,"journal_reserve_hold",cycle=index)
                        return {"status":"JOURNAL_HOLD","boot":boot,"scans":index}
                    try:
                        if valid_config(root)!=cfg:raise ValueError("Policy changed")
                    except (OSError,ValueError):
                        record(log,boot,"policy_hold",cycle=index)
                        return {"status":"POLICY_HOLD","boot":boot,"scans":index}
                    try:
                        # Quarantine itself rechecks all proof under the same workspace lock.
                        # Taking/releasing this classification lock first is read-only; a later
                        # concurrent maintenance action still cannot be overridden or repeated.
                        if maintenance is None:
                            with controller_lock(work):
                                old=previous(work,hold,attempt)
                            result=None if old else quarantine(root,attempt,enable=TOKEN)
                        else:
                            old,result=maintenance(work,extract,hold,attempt,cfg)
                        if old is None:
                            record(log,boot,"attempt",cycle=index,attempt=attempt,
                                   result=result["mode"],aliases=result["aliases"],
                                   archive_verified=result["archived_and_rechecked"],freed_bytes=0)
                        else:
                            record(log,boot,"attempt",cycle=index,attempt=attempt,result=old,freed_bytes=0)
                    except (OSError,ValueError,RuntimeError,TypeError,KeyError,AttributeError,BadZipFile,DecompressError,EOFError) as exc:
                        record(log,boot,"attempt",cycle=index,attempt=attempt,result="HOLD",
                               reason=str(exc),freed_bytes=0)
                record(log,boot,"sweep_end",cycle=index)
                # Use a monotonic deadline and remain responsive to an isolated stop sentinel.
                # To shorten the synthetic test poll, choose a smaller policy interval. This
                # never changes the 7-day wall-clock age check in quarantine().
                deadline=time.monotonic()+cfg["interval_seconds"]
                while not halted():
                    left=deadline-time.monotonic()
                    if left<=0:break
                    time.sleep(min(left,.25))
            record(log,boot,"stopped",scans=index)
            return {"status":"STOPPED","boot":boot,"scans":index}

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--resident-isolated",action="store_true",
                   help="Explicitly opt a sealed, configured synthetic fixture into a resident test run")
    a=p.parse_args()
    if a.resident_isolated:
        p.error("Standalone resident apply disabled; use the sealed upload_server profile")
    try:
        result=run(a.root)
        print(json.dumps(result,ensure_ascii=True))
        if result["status"]=="POLICY_HOLD":p.exit(2)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        p.exit(2,"Resident disabled/HOLD: "+str(exc)+"\n")
