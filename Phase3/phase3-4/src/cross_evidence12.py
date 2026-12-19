"""Bind candidate video facts to a native lease without minting allocation credit."""
from datetime import datetime, timezone
from hmac import compare_digest
from pathlib import PurePosixPath
import re
from time import monotonic

from dual_disk_budget import Bytes, Lane
from resource_autonomy12 import ObservedUse
from retention12 import check_rows, checksum

SCOPE="CANDIDATE_VIDEO"
MATCH=re.compile(r"[a-zA-Z0-9_.:-]{1,96}")
ROLE_DEPS={"FRAME_ALIAS"}


def audit_packet(packet, *, scope, job, attempt, replay=False):
    """Reconcile a single owner and every declared link; pure calculation."""
    if not isinstance(packet,dict) or set(packet)!={"schema","observed_at","artifacts","sha256"}:
        raise ValueError("snapshot_schema")
    if type(packet["schema"]) is not int or packet["schema"]!=1:
        raise ValueError("snapshot_schema")
    payload={k:v for k,v in packet.items() if k!="sha256"}
    digest=packet["sha256"]
    if (not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}",digest)
        or not compare_digest(digest,checksum(payload))):
        raise ValueError("snapshot_checksum")
    t=datetime.fromisoformat(packet["observed_at"])
    if t.tzinfo is None or not replay and abs((datetime.now(timezone.utc)-t).total_seconds())>10:
        raise ValueError("snapshot_clock")
    if not isinstance(packet["artifacts"],list) or not 0<len(packet["artifacts"])<=16384:
        raise ValueError("snapshot_count")
    rows=check_rows(packet["artifacts"])
    groups={}
    paths=set()
    unknown_names=0
    for row in rows:
        if (row["scope"],row["job_id"],row["attempt_id"])!=(scope,job,attempt):
            raise ValueError("snapshot_attempt")
        path=row["relative_path"]
        if (not path or path.startswith("/") or ":" in path or "\\" in path or
                any(v in ("",".","..") for v in path.split("/")) or
                PurePosixPath(path).as_posix()!=path):
            raise ValueError("snapshot_path")
        parts=path.split("/")
        video=parts[:2]==["jobs",attempt]
        source=parts[:2]==["cad",job] and (replay or row["role"] in {"STEP","BLEND","GLB","QA"})
        upload=replay and parts[:2]==["upload",job]
        if len(parts)<3 or not(video or source or upload):
            raise ValueError("snapshot_path_owner")
        if path.casefold() in paths:
            raise ValueError("snapshot_duplicate_path")
        paths.add(path.casefold())
        k=(row.get("volume_id"),row.get("file_id"))
        n=row.get("link_count")
        a=row.get("allocated_bytes")
        if not(all(k) and n is not None and a is not None):
            unknown_names+=1
            if row["role"] in ROLE_DEPS:
                raise ValueError("encoder_alias_unverified")
            continue
        if type(n) is not int or n<1:
            raise ValueError("snapshot_link_count")
        groups.setdefault(k,[]).append(row)
    bytes_by_volume={}
    aliases=0
    incomplete_links=0
    for (volume,_id),g in groups.items():
        stat={(r["allocated_bytes"],r["size_bytes"],r["link_count"]) for r in g}
        known_hashes={r["sha256"] for r in g if r.get("sha256")}
        if len(stat)!=1 or len(known_hashes)>1:
            raise ValueError("snapshot_physical_disagreement")
        a,_logical,n=next(iter(stat))
        if n<len(g):
            raise ValueError("snapshot_link_count")
        if n>len(g):
            incomplete_links+=1
        originals={r["artifact_id"] for r in g if r["role"]!="FRAME_ALIAS"}
        for alias in (r for r in g if r["role"]=="FRAME_ALIAS"):
            if not(set(alias.get("dependencies",[])) & originals):
                raise ValueError("encoder_alias_owner_disagreement")
        bytes_by_volume[volume]=bytes_by_volume.get(volume,0)+a
        aliases+=len(g)-1
    return {"scope":scope,"job_id":job,"attempt_id":attempt,"snapshot_sha256":digest,
            "artifact_names":len(rows),"known_files":len(groups),"deduplicated_aliases":aliases,
            "observed_physical_bytes":sum(bytes_by_volume.values()),"by_volume_id":bytes_by_volume,
            "unknown_names":unknown_names,"incomplete_link_census":incomplete_links,
            "allocation_coverage":"KNOWN_TRACKED_PHYSICAL_ONLY" if unknown_names or incomplete_links
                                  else "TRACKED_PHYSICAL_IDENTITIES_VERIFIED",
            "credit_c_bytes":0,"credit_d_bytes":0,"cleanup_eligible":False,
            "disk_released_bytes":None}


def hold(active):
    """The lambda / packet never choose a lease; only current native authority is used."""
    if active is not None and getattr(active,"adapter",None) is not None:
        now=monotonic()
        x=ObservedUse(active.job,active.attempt,Bytes(),now,"UNKNOWN",disagreement=True)
        active.adapter.refresh(active.job,active.attempt,active.permit,x,now=now)


def ingest(active,packet,stage):
    """Record checked physical allocation, current native reservation and no stale-credit escape."""
    job,attempt=getattr(active,"job",None),getattr(active,"attempt",None)
    try:
        if (getattr(active,"adapter",None) is None or active.lane is not Lane.VIDEO
                or active.permit.lease.job!=job or not all(isinstance(x,str) and MATCH.fullmatch(x)
                                                             for x in (stage,job,attempt))):
            raise ValueError("snapshot_lease")
        report=audit_packet(packet,scope=SCOPE,job=job,attempt=attempt)
        if bool(getattr(active,"cross_evidence12_held",False)):
            raise ValueError("snapshot_previously_held")
        h=active.observe()
        disk=h.disk.host_pressure
        sample=disk.sample
        if sample is None or not h.disk.local_budget_ok:
            raise ValueError("snapshot_native_host_or_budget")
        forecast=active.permit.lease.forecast
        if h.disk.remaining!=forecast:
            raise ValueError("snapshot_unproven_native_credit")
        report.update(stage=stage,result="OBSERVED_NO_CREDIT",
                      native_remaining_c=h.disk.remaining.c,native_remaining_d=h.disk.remaining.d,
                      native_real_free_c=sample.c_free,native_real_free_d=sample.d_free)
        return report
    except (ValueError,KeyError,TypeError,AttributeError,OSError,OverflowError):
        if getattr(active,"adapter",None) is not None:
            active.cross_evidence12_held=True
            hold(active)
        raise
