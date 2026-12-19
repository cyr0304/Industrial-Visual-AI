"""Pure read-side proof for the one explicit same-owner CAD1 FAIL -> CAD2 transition."""
import base64
import hashlib
import json
import re

from iva14_facts import _plain
from production_gate_adapter import WorkerGateRequired

KEY = "cad_manual_retry_proof"
LIMIT = 65536


def require(condition):
    if not condition:
        raise WorkerGateRequired("manual CAD retry lacks a verified terminal/queue/owner boundary")


def exact_int(value, expected):
    return type(value) is int and value == expected


def bounded(path, limit):
    _plain(path, check_file=True)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit)
    return raw


def queued_fields(old):
    return {**old, "viewer": "QUEUED", "video": "QUEUED", "done": False,
            "message": None, "diagnostic": None, "cad_cycle_starts": 0,
            "cad_recovery_pending": False, "cad_manual_retries": 1}


def prove(runtime, job, proposed, *, queued):
    """Return exact preserved terminal bytes for the explicit HTTP commit, never write or retry."""
    require(isinstance(job, str) and re.fullmatch(r"upload-[a-f0-9]{16}", job) and proposed == "cad-2")
    folder = runtime.work / "upload" / job
    data = bounded(folder / "receipt.json", LIMIT * 2)
    rec = json.loads(data.decode("utf-8-sig"))
    if queued:
        witness = rec.pop(KEY, None)
        require(isinstance(witness, str) and len(witness) <= 4*((LIMIT+2)//3))
        terminal = base64.b64decode(witness, validate=True)
        require(0 < len(terminal) <= LIMIT)
    else:
        require(len(data) <= LIMIT)
        terminal = data

    old = json.loads(terminal.decode("utf-8-sig"))
    require(isinstance(old, dict) and old.get("id") == job and old.get("name") in ("input.step", "input.stp")
            and old.get("local_processing") is True and old.get("viewer") == "FAIL"
            and old.get("video") == "BLOCKED" and old.get("done") is True
            and exact_int(old.get("cad_attempt"), 1) and exact_int(old.get("cad_manual_retries"), 0)
            and KEY not in old and old.get("cad_recovery_pending") is False)
    if queued:
        # All fields (including source identity, mode, timestamps, and integer types)
        # match exactly the only transition the existing explicit endpoint writes.
        require(json.dumps(rec, sort_keys=True) == json.dumps(queued_fields(old), sort_keys=True))

    prior = runtime.store.read("job", job) or {}
    require(prior.get("scope") == runtime.scope and prior.get("job_id") == job
            and prior.get("kind") == "CAD_VIDEO" and prior.get("input_ref") == f"upload/{job}/receipt.json"
            and not prior.get("legacy_readonly") and prior.get("final_state") == "FAIL"
            and prior.get("receipt_sha256") == hashlib.sha256(terminal).hexdigest())
    # Crash after JOB_REOPEN but before ATTEMPT_OPEN can use the same signed-by-hash
    # receipt only. No automatic retry is minted; never reuse an existing Attempt.
    closed = prior.get("status") == "FAIL" and prior.get("finished_utc") and prior.get("current_attempt") == "cad-1"
    reopening = (queued and prior.get("status") == "OPEN" and prior.get("previous_finished_utc")
                 and prior.get("current_attempt") is None and not prior.get("finished_utc"))
    require(closed or reopening)
    att = runtime.store.read("attempt", (job, "cad-1")) or {}
    lease = runtime.store.read("resource", (job, "cad-1", "CAD")) or {}
    require(att.get("finished_utc") and att.get("scope") == runtime.scope and att.get("job_id") == job
            and att.get("attempt_id") == "cad-1" and att.get("lane") == "cad"
            and att.get("native_status") == "FAIL" and att.get("final_state") == "FAIL"
            and lease.get("active") is False and lease.get("writers_exited") is True)
    with runtime.store._conn() as db:
        if reopening:
            hit = db.execute("select body from ev where kind='JOB_REOPEN' and json_extract(body,'$.job_id')=? order by rowid desc limit 1", (job,)).fetchone()
            event = json.loads(hit[0]) if hit else {}
            payload = event.get("payload", {})
            require(event.get("attempt_id") == proposed and payload.get("native_queued_attempt") == proposed
                    and payload.get("reason") == "EXPLICIT_SAME_SOURCE_CAD_RETRY" and payload.get("previous_attempt") == "cad-1"
                    and payload.get("previous_finished_utc") == prior.get("previous_finished_utc")
                    and payload.get("terminal_receipt_sha256") == prior.get("receipt_sha256"))
        require(db.execute("select count(*) from attempts where j=?", (job,)).fetchone()[0] == 1)
        require(not db.execute("select 1 from resources where j=? and active=1", (job,)).fetchone())
        require(not db.execute("select 1 from ev where kind='AUDIT_PUBLICATION_READY' and json_extract(body,'$.job_id')=?", (job,)).fetchone())
        require(not db.execute("select 1 from intents i join artifacts x on x.k=i.k where x.j=? and i.state='PENDING'", (job,)).fetchone())
    # Any staged variants are inconsistent with a first CAD failure. Never discard them.
    variants = folder / "video-variants"
    _plain(variants)
    require(not variants.exists() or variants.is_dir() and not any(variants.iterdir()))
    raw_path = _plain(folder / old["name"], check_file=True)
    require(isinstance(old.get("input_sha256"), str) and re.fullmatch("[a-f0-9]{64}", old["input_sha256"]))
    with raw_path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    require(digest.hexdigest() == old["input_sha256"])
    return base64.b64encode(terminal).decode("ascii")
