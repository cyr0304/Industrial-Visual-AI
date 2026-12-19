"""Native Windows subprocess test; generated data, workspace I/O and ZIP only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

import test_retention_quarantine as fixtures

ATTEMPT,TOKEN=fixtures.ATTEMPT,fixtures.TOKEN
from retention_quarantine import undo, quarantine, sealed
from storage_retention import sha
from resource_guard import policy
from worker_scheduler import controller_lock
from retention_worker import valid_config, previous, POLICY, STOP, EVENTS, MAX_JOURNAL_BYTES

SCRIPT=Path(__file__).resolve().parents[1]/"src"/"retention_worker.py"
ENABLED={"schema":1,"enabled":True,"interval_seconds":.30,"attempts":[ATTEMPT]}

class ResidentExercise(fixtures.QuarantineExercise):
    # Base method cases run only in their dedicated module, not redundantly here.
    test_reversible_preserves_the_real_originals_and_formal_artifacts=None
    test_lock_or_late_expiry_disables_action=None
    test_changed_archive_or_recreated_sequence_never_overwritten=None
    test_queued_or_missing_original_vetoes_opt_in=None
    test_opt_in_is_explicit_and_small_scope_only=None

    def setUp(self):
        super().setUp()
        self.put(self.root/POLICY,ENABLED)
        self.trace=[]
    def args(self,enabled=True):
        if not enabled:
            return [sys.executable,"-B",str(SCRIPT),str(self.root)]
        helper=("from pathlib import Path; import runpy,sys,json; "
                "sys.path.insert(0,str(Path(sys.argv[1]).parent)); "
                "from retention_worker import _run; "
                "result=_run(Path(sys.argv[2]),apply=True);"
                "print(json.dumps(result)); sys.exit(2 if result.get('status')=='POLICY_HOLD' else 0)")
        wrapper=("try:\n "+helper+"\nexcept (OSError,ValueError,TypeError,RuntimeError,KeyError) as e:\n sys.exit(2) if not print(str(e),file=sys.stderr) else None")
        return [sys.executable,"-B","-c",wrapper,str(SCRIPT),str(self.root)]
    def call(self,enabled=True):
        return subprocess.run(self.args(enabled),capture_output=True,text=True,timeout=10,check=False)
    def start(self):
        p=subprocess.Popen(self.args(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        def clean():
            if p.poll() is None:
                (self.root/STOP).touch()
                try:p.wait(3)
                except subprocess.TimeoutExpired:p.kill();p.wait(3)
            p.stdout.close();p.stderr.close()
        self.addCleanup(clean)
        return p
    def rows(self):
        p=self.root/EVENTS
        if not p.exists():return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()
                if x.endswith("}")]
    def wait_row(self,p,condition,timeout=6):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            for row in self.rows():
                if condition(row):return row
            if p.poll() is not None:
                raise AssertionError("Resident exited unexpectedly: "+repr(p.communicate()))
            time.sleep(.025)
        raise AssertionError("Expected evidence not recorded "+repr(self.rows()))
    def stop(self,p):
        (self.root/STOP).touch()
        out,e=p.communicate(timeout=5)
        self.assertEqual(p.returncode,0,e)
        value=json.loads(out);self.assertEqual(value["status"],"STOPPED")
        (self.root/STOP).unlink() # isolated sentinel only
        return value
    def test_disabled_with_or_without_opt_in(self):
        a=self.call(enabled=False); self.assertEqual(a.returncode,0,a.stderr)
        self.assertEqual(json.loads(a.stdout)["scans"],0)
        self.put(self.root/POLICY,{**ENABLED,"enabled":False})
        b=self.call();self.assertEqual(b.returncode,0,b.stderr)
        self.assertEqual(json.loads(b.stdout)["status"],"DISABLED")
        self.assertFalse((self.root/EVENTS).exists());self.assertTrue(self.seq.exists())
    def test_bad_schema_cannot_act(self):
        for c in ({**ENABLED,"schema":True},{**ENABLED,"interval_seconds":float("nan")},
                  {**ENABLED,"attempts":[ATTEMPT,ATTEMPT]},{**ENABLED,"attempts":["../bad"]},
                  {**ENABLED,"enabled":"true"},{**ENABLED,"twenty":20}):
            self.put(self.root/POLICY,c)
            with self.assertRaises(ValueError):valid_config(self.root)
        (self.root/POLICY).write_text('{"schema":1,"schema":1}')
        a=self.call()
        self.assertEqual(a.returncode,2)
        self.assertFalse((self.root/EVENTS).exists());self.assertTrue(self.seq.exists())
    def test_lost_cutpoint_ambiguity_does_not_rerun_move(self):
        a=quarantine(self.root,ATTEMPT)
        self.put(self.root/"quarantine"/(ATTEMPT+".json"),{**a,"mode":"PENDING_UNDOABLE_MOVE"})
        _,work,_,hold=sealed(self.root)
        self.assertEqual(previous(work,hold,ATTEMPT),"JOURNALED_OR_RESTORED_HOLD")
        self.assertTrue(self.seq.exists())
    def test_native_lock_deadline_period_stop_restart_and_restore(self):
        default_age=policy()["fail_debug_days"]
        self.assertEqual(default_age,7)
        originals={k:sha(self.original/k) for k in self.originals}
        artifacts=[self.source,self.final,self.cad/"export/model.glb",self.cad/"qa/glb-qa.json",
                   self.cad/"blender/model.blend",self.base/"frames.json",self.base/"media-qa.json"]
        before={p.relative_to(self.work).as_posix():sha(p) for p in artifacts}
        os.utime(self.state,None) # fresh fixture; default 7d retention still in effect
        # Demonstrate actual separate OS process cannot acquire the existing lock.
        with controller_lock(self.work):
            p=self.start()
            blocked=self.wait_row(p,lambda r:r.get("result")=="HOLD" and "already has" in r.get("reason",""))
            lease=self.call()
            self.assertEqual(lease.returncode,2);self.assertIn("already holds the lease",lease.stderr)
            self.assertTrue(self.seq.is_dir())
        hold=self.wait_row(p,lambda r:r.get("result")=="HOLD" and "interval not elapsed" in r.get("reason",""))
        self.assertGreater(hold["cycle"],blocked["cycle"])
        # Only fixture timestamp is positioned near its true 7-day boundary.
        # Neither wall clock, policy age nor executable is patched.
        about_to_expire=time.time()-default_age*86400+1.5
        os.utime(self.state,(about_to_expire,about_to_expire))
        # At least one actual periodic sweep sees the retained item before crossing the threshold.
        another=self.wait_row(p,lambda r:r.get("result")=="HOLD" and r["cycle"]>hold["cycle"]
                              and "interval not elapsed" in r.get("reason",""))
        moved=self.wait_row(p,lambda r:r.get("result")=="QUARANTINED")
        self.assertGreater(moved["cycle"],another["cycle"])
        self.assertEqual(moved["aliases"],30);self.assertFalse(self.seq.exists())
        self.assertEqual(moved["boot"],hold["boot"])
        first=self.stop(p)
        p=self.start()
        idempotent=self.wait_row(p,lambda r:r.get("result")=="ALREADY_QUARANTINED" and r["boot"]!=first["boot"])
        self.assertEqual(idempotent["attempt"],ATTEMPT)
        # Exercise a real abrupt stop only for this directly owned isolated Python subprocess.
        p.kill();p.communicate(timeout=5)
        self.assertIsNotNone(p.returncode)
        second={"status":"INTERRUPTED_FIXTURE_SUBPROCESS","boot":idempotent["boot"]}
        p=self.start()
        self.wait_row(p,lambda r:r.get("result")=="ALREADY_QUARANTINED"
                      and r["boot"] not in (first["boot"],second["boot"]))
        third=self.stop(p)
        self.assertEqual(undo(self.root,ATTEMPT,enable=TOKEN)["mode"],"RESTORED")
        p=self.start()
        respected=self.wait_row(p,lambda r:r.get("result")=="JOURNALED_OR_RESTORED_HOLD")
        last=self.stop(p)
        rows=self.rows()
        self.assertEqual(sum(r.get("result")=="QUARANTINED" for r in rows),1)
        after={p.relative_to(self.work).as_posix():sha(p) for p in artifacts}
        self.assertEqual(before,after)
        self.assertEqual(originals,{k:sha(self.original/k) for k in self.originals})
        self.assertTrue(all((self.original/k).samefile(self.seq/k) for k in self.originals))
        if evidence:=os.environ.get("IVA_RESIDENT_EVIDENCE"):
            Path(evidence).write_text(json.dumps({"report":"PASS","fixture":True,
              "configuration":ENABLED,"runtime_default_retention_days":default_age,
              "releases_unmodified":before,"releases_after":after,
              "original_png_hashes_unchanged":len(originals),"restored_aliases":len(originals),
              "pressure":"no Blender or CAD invoked","stop_restart":[first,second,third,last],
              "restored_hold":respected,"events":rows,"net_real_bytes_freed":0},
              indent=2),encoding="utf-8")
    def test_bad_hot_policy_closes_resident(self):
        # Fresh hold keeps the guard from moving at setup even before the invalid edit.
        os.utime(self.state,None)
        p=self.start()
        self.wait_row(p,lambda r:r.get("result")=="HOLD")
        self.put(self.root/POLICY,{**ENABLED,"schema":77})
        out,e=p.communicate(timeout=5)
        self.assertEqual(p.returncode,2,e)
        self.assertEqual(json.loads(out)["status"],"POLICY_HOLD")
        self.assertTrue(self.seq.exists())


    def test_bounded_journal_refuses_any_action_when_full(self):
        path=self.root/EVENTS
        with path.open("wb") as f:
            f.seek(MAX_JOURNAL_BYTES-1)
            f.write(b"\n")
        # Mocking disabled: the real filesystem reports this logical size; sparse contents
        # are irrelevant and no resident scans begin because journaling cannot be completed.
        a=self.call()
        self.assertEqual(a.returncode,2,a.stderr)
        self.assertIn("journal ceiling",a.stderr)
        self.assertIsNone(next((self.root/"quarantine").iterdir(),None))
        self.assertTrue(self.seq.exists())
