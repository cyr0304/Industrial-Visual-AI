"""Canonical IVA12 observations; maintenance never infers authority from an observation."""
from __future__ import annotations
import hashlib, json, os, re, uuid
from pathlib import Path
from retention12_support import facts

facts.SCOPES.add("CANDIDATE_VIDEO")
facts.SCOPES.add("CANDIDATE_CAD")
facts.SCOPES.add("CANDIDATE_MAINTENANCE")
DIGEST = re.compile(r"[0-9a-f]{64}")

def canonical_bytes(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()

def checksum(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()

def observe_artifact(work, rel_posix, *, scope="CANDIDATE_VIDEO", job_id, attempt_id, role,
                     qa="PENDING", phase="WRITING", writer_state="UNKNOWN", writer_id=None,
                     consumers=(), dependencies=(), completed_at=None, archive_verified=False,
                     protected=True, include_sha=False, regenerable=None, dependency_proof="UNKNOWN"):
    row = facts.artifact(Path(work), rel_posix, scope=scope, job_id=job_id, attempt_id=attempt_id, role=role,
                         qa=qa, phase=phase, writer_state=writer_state, writer_id=writer_id,
                         consumers=consumers, completed_at=completed_at, archive_verified=archive_verified,
                         protected=protected, include_sha=include_sha)
    return validate(dict(row, dependencies=sorted(dependencies), regenerable=regenerable,
                         dependency_proof=dependency_proof))

def validate(row):
    facts.validate(row)
    dep = row.get("dependencies", [])
    if not isinstance(dep, list) or not all(isinstance(x,str) and DIGEST.fullmatch(x) for x in dep) or len(set(dep)) != len(dep):
        raise ValueError("invalid dependency IDs")
    if row["artifact_id"] in dep or row["artifact_id"] in row["consumers"]:
        raise ValueError("self-reference")
    if row.get("regenerable") is not None and type(row["regenerable"]) is not bool:
        raise ValueError("invalid regenerable flag")
    if row.get("dependency_proof","UNKNOWN") not in {"UNKNOWN","DECLARED","VERIFIED"}:
        raise ValueError("invalid dependency proof")
    return row

def check_rows(rows):
    rows = [validate(row) for row in rows]
    if len({row["artifact_id"] for row in rows}) != len(rows):
        raise ValueError("duplicate artifact identity")
    return rows

def publish_artifact_snapshot(path, rows):
    path = Path(path)
    if not path.is_absolute() or not path.parent.is_dir():
        raise ValueError("snapshot requires absolute existing producer directory")
    rows = check_rows(rows)
    payload = {"schema": 1, "observed_at": facts.iso(), "artifacts": rows}
    packet = dict(payload, sha256=checksum(payload))
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".pending")
    with temp.open("xb") as f:
        f.write(canonical_bytes(packet))
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)
    return packet

def load_artifact_snapshot(path):
    path = Path(path)
    if path.stat().st_size > 32 * 1024**2:
        raise ValueError("snapshot too large")
    def unique(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicated snapshot key")
            out[key] = value
        return out
    payload = json.loads(path.read_bytes(), object_pairs_hook=unique)
    expected = payload.pop("sha256", None)
    if set(payload) != {"schema","observed_at","artifacts"} or payload["schema"] != 1 or checksum(payload) != expected:
        raise ValueError("snapshot checksum mismatch")
    return check_rows(payload["artifacts"])

def allocated_distinct(rows):
    return facts.allocated_distinct(check_rows(rows))
