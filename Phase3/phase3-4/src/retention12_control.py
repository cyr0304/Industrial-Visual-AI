"""Opt-in candidate quarantine dispatch. Formal production is scan-only."""
from __future__ import annotations
import argparse, json, os, re, subprocess, sys, time
from pathlib import Path
from retention12_support import transaction as engine

AUDIT=Path(r"X:\IVA-SAMPLE-VERIFY\evidence\retention")
MODE={ "schema":1, "enabled":True, "scope":"CANDIDATE_MAINTENANCE", "interval_seconds":3, "max_entries":1 }
EXIT=Path(__file__).resolve()
PROD=Path(r"X:\IVA_EXAMPLE_DATA\Production\Release\IVA04-08\Phase3\phase3-4\work\A")

def read_only_production():
    """No destructive command is reachable through this production entry."""
    ps=AUDIT/"Get-IVA-5340-Retention12.ps1"
    if not ps.is_file(): raise engine.Hold("audited_sidecar_missing")
    execution=subprocess.run(["powershell.exe","-NoProfile","-File",str(ps),"-ReadOnly"],check=True)
    return execution.returncode

def root_for(run):
    if os.name!="nt": raise engine.Hold("native_NTFS_required")
    return engine.runroot(run)

def launch_policy(root, pin):
    with engine.lease(root):
        engine.bound(root,pin)
        engine.fsync_file(root/"manifest/finite-policy.json",engine.blob(MODE))

def auto_cycle(root,pin):
    # Fresh direct ledger; age, hashes, owner, real available resources and native
    # share=0 are checked inside tick under its transaction lease.
    with engine.lease(root,name="auto"):
        hold_path=root/"manifest/closed.json"
        stop_path=root/"manifest/stop"
        for p in (stop_path,hold_path):
            if p.exists() or p.is_symlink(): return {"phase":"STOPPED","reason":p.name}
        current=engine.parse(engine.small(root/"manifest/finite-policy.json"))
        if current!=MODE: return {"phase":"STOPPED","reason":"explicit_policy_not_enabled"}
        result=engine.tick(root,pin,halt_if=(stop_path,hold_path))
        if result["phase"]=="HOLD":
            engine.fsync_file(hold_path,engine.blob({"recorded_utc":engine.now(),"result":result}))
        return result

def main():
    p=argparse.ArgumentParser()
    p.add_argument("op",choices=("production-scan","fixture-create","fixture-observe","candidate-enable","candidate-auto","candidate-restore"))
    p.add_argument("run",nargs="?")
    p.add_argument("--cycles",type=int,default=1)
    p.add_argument("--seal-sha")
    ns=p.parse_args()
    if ns.op=="production-scan":
        if ns.run is not None or ns.seal_sha is not None: raise engine.Hold("production_scan_takes_no_target")
        return read_only_production()
    if not ns.run or not engine.RUN.fullmatch(ns.run): raise engine.Hold("not_managed_run_name")
    if ns.op=="fixture-create":
        print(json.dumps({"seal_sha":engine.prepare(ns.run)}))
        return 0
    root=root_for(ns.run)
    if ns.op=="fixture-observe":
        with engine.lease(root):
            engine.bound(root,ns.seal_sha)
            engine.refresh_resources(root)
        return 0
    if ns.op=="candidate-enable":
        launch_policy(root,ns.seal_sha)
        return 0
    if not 1<=ns.cycles<=20 or (ns.op!="candidate-auto" and ns.cycles!=1):
        raise engine.Hold("bounded_candidate_cycles_only")
    if ns.op=="candidate-auto":
        for cycle in range(ns.cycles):
            if cycle: time.sleep(MODE["interval_seconds"])
            result=auto_cycle(root,ns.seal_sha)
            if result["phase"] in {"HOLD","STOPPED"}: break
    else:
        result=engine.tick(root,ns.seal_sha,"restore")
    print(json.dumps(result,ensure_ascii=True))
    return 3 if result["phase"] in {"HOLD","STOPPED"} else 0

if __name__=="__main__":
    try: sys.exit(main())
    except (engine.Hold, OSError, ValueError, TypeError, subprocess.CalledProcessError) as e:
        print(json.dumps({"phase":"HOLD","reason":str(e)},ensure_ascii=True))
        sys.exit(3)
