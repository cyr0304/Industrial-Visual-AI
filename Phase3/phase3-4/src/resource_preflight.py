"""Read-only production-upgrade preflight. Samples the chosen real existing volume; starts no service.
Exit: 0 both lanes available, 2 videos deferred, 3 new work refused, 4 invalid policy/path/probe.
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime,timezone
from pathlib import Path
from resource_guard import DEFAULT, GIB, Monitor, policy
import os

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work",type=Path,required=True,help="Existing path on the intended work volume")
    p.add_argument("--policy",type=Path,help="JSON policy; defaults to IVA_RESOURCE_POLICY or adjacent resource-policy.json")
    a=p.parse_args(argv)
    try:
        base=a.work.resolve(strict=True)
        if not base.is_dir():raise ValueError("work is not a directory")
        pf=(a.policy or Path(os.environ.get("IVA_RESOURCE_POLICY",DEFAULT))).resolve(strict=True)
        cfg=policy(pf)
        s=Monitor(base,cfg).sample()
        out={"source":"real machine", "utc":datetime.now(timezone.utc).isoformat(),"volume":base.anchor,
             "policy_file":str(pf),"policy_sha256":hashlib.sha256(pf.read_bytes()).hexdigest(),"effective":cfg,
             "resource":s,"deployed":False,"preflight_only":True}
        if not s["pressure_observed"]:code=4
        else:
            out["free_pct"]={k:100*s[k+"_free"]/s[k+"_total"] for k in ("memory","disk")}
            # Free must be strictly GREATER than either critical threshold at the exact boundary.
            critical_floor=int(max(cfg["disk_critical_gib"]*GIB,cfg["disk_critical_pct"]*.01*s["disk_total"]))+1
            normal_floor=int(max(cfg["disk_warning_gib"]*GIB,cfg["disk_warning_pct"]*.01*s["disk_total"]))+1
            legacy=int(cfg["legacy_disk_floor_gib"]*GIB)
            out["additional_bytes_to_clear_disk_reject"]=max(0,max(legacy,critical_floor)-s["disk_free"])
            out["additional_bytes_to_clear_disk_warning"]=max(0,max(legacy,normal_floor)-s["disk_free"])
            code=3 if s["cad"]=="REJECT" else (2 if s["video"]!="ACCEPT" else 0)
        out["exit_code"]=code
        print(json.dumps(out,indent=2,ensure_ascii=True,allow_nan=False));return code
    except (ValueError,OSError,TypeError) as e:
        print(json.dumps({"preflight_only":True,"exit_code":4,"error":str(e)},ensure_ascii=True))
        return 4

if __name__=="__main__":sys.exit(main())
