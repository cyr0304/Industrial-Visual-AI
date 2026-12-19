"""Targeted IVA12 production refusal, finite stop/hold and NTFS operation proof."""
from pathlib import Path
import importlib, json, subprocess, sys, time, unittest, uuid

if str(Path(__file__).resolve().parents[1]/"src") not in sys.path:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import retention12 as ledger
import retention12_control as dispatch
from retention12_support import transaction as tx

class Retention12(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.roots = []
        for _ in range(5):
            name="proof-"+uuid.uuid4().hex[:12]
            pin=tx.prepare(name)
            cls.roots.append((tx.runroot(name),pin))
        time.sleep(1.15)
        cls.evidence={}
        for root,pin in cls.roots:
            tx.refresh_resources(root)
            dispatch.launch_policy(root,pin)
    @classmethod
    def tearDownClass(cls):
        p=tx.HOME.parent/("retention12-ntfs-proof-"+uuid.uuid4().hex[:12]+".json")
        tx.fsync_file(p,tx.blob(cls.evidence))
        print(p)
    def test_lifecycle_disagrees_even_if_resource_matches(self):
        root,pin=self.roots[4]
        file=root/"manifest/canonical-snapshot.json"
        rows=ledger.load_artifact_snapshot(file)
        rows[0]["dependencies"]=["f"*64]
        ledger.publish_artifact_snapshot(file,rows)
        a=dispatch.auto_cycle(root,pin)
        self.assertIn("unified_canonical_or_dependency_disagreement",a["reason"])
        self.assertFalse((root/"hold/encoder-scratch.bin").exists())
        self.evidence["canonical_dependency_refused"]=a

    def test_scope_refuses_mutation(self):
        proc=subprocess.run([sys.executable,"-B",str(Path(dispatch.__file__)),"candidate-auto",
                            str(dispatch.PROD),"--seal-sha","0"*64],capture_output=True,text=True,check=False)
        self.assertEqual(proc.returncode,3)
        self.assertEqual(json.loads(proc.stdout)["reason"],"not_managed_run_name")
        self.evidence["formal_path_refused"]=json.loads(proc.stdout)
    def test_canonical_accounting_and_quarantine_restore(self):
        root,pin=self.roots[0]
        old=tx.parse(tx.small(root/"manifest/fact.json"))
        rel=old["relative_path"]
        file=root/rel
        fact=ledger.observe_artifact(root,rel,scope="CANDIDATE_MAINTENANCE",job_id=old["job_id"],
              attempt_id=old["attempt_id"],role="ENCODER_SCRATCH",writer_state="EXIT_VERIFIED",
              writer_id="fixture",qa="PASS",phase="QA_PASSED",include_sha=True,protected=False,regenerable=True,
              dependency_proof="VERIFIED")
        self.assertEqual(fact["sha256"],old["sha256"])
        self.assertEqual(fact["allocated_bytes"],old["allocated_bytes"])
        self.assertEqual(fact["size_bytes"],old["size_bytes"])
        snap=root/"manifest/canonical-snapshot.json"
        ledger.publish_artifact_snapshot(snap,[fact])
        self.assertEqual(ledger.load_artifact_snapshot(snap),[fact])
        with self.assertRaisesRegex(ValueError,"duplicate artifact"):
            ledger.publish_artifact_snapshot(snap,[fact,fact])
        result=dispatch.auto_cycle(root,pin)
        self.assertEqual(result["phase"],"QUARANTINED",result)
        self.assertFalse(file.exists())
        self.assertEqual(result["observations"]["guaranteed_reclaim_bytes"],0)
        self.assertEqual(dispatch.auto_cycle(root,pin)["event"],"idempotent_hold")
        after=tx.tick(root,pin,"restore")
        self.assertEqual(after["phase"],"RESTORED",after)
        snap_restored=ledger.load_artifact_snapshot(snap)[0]
        self.assertEqual(snap_restored["phase"],"RESTORED")
        self.assertTrue(snap_restored["archive_verified"])
        restored=ledger.observe_artifact(root,rel,scope=fact["scope"],job_id=fact["job_id"],
              attempt_id=fact["attempt_id"],role="ENCODER_SCRATCH",phase="RESTORED",include_sha=True)
        self.assertTrue(ledger.facts.same_artifact(fact,restored))
        self.evidence["native_quarantine_restore"]={"move":result,"restore":after,"fact":fact,"restored":restored}
    def test_stop_and_latched_hold(self):
        root,pin=self.roots[1]
        stop=root/"manifest/stop"
        tx.fsync_file(stop,b"1")
        self.assertEqual(dispatch.auto_cycle(root,pin)["phase"],"STOPPED")
        self.assertFalse((root/"hold/encoder-scratch.bin").exists())
        root,pin=self.roots[2]
        tx.refresh_resources(root,divergent=True)
        result=dispatch.auto_cycle(root,pin)
        self.assertEqual(result["phase"],"HOLD",result)
        self.assertIn("resource_ledger_identity",result["reason"])
        tx.refresh_resources(root)
        final=dispatch.auto_cycle(root,pin)
        self.assertEqual(final["reason"],"closed.json")
        self.evidence["stop_latch"]={"hold":result,"final":final}
    def test_native_process_and_lease_exclusion(self):
        root,pin=self.roots[3]
        with tx.lease(root):
            rc=subprocess.run([sys.executable,"-B",str(Path(dispatch.__file__)),"candidate-auto",
                                root.name,"--seal-sha",pin],capture_output=True,text=True,check=False)
        self.assertEqual(rc.returncode,3)
        a=json.loads(rc.stdout)
        self.assertIn("maintenance_lease_busy",a["reason"])
        # A separate occupied target defeats native read-share and DELETE access; no rename occurs.
        f=root/"active/jobs/fixture-encoder/attempt-01/encoder-scratch.bin"
        with tx.nt.exclusive(f):
            b=tx.tick(root,pin)
        self.assertIn("exclusive_open_refused",b["reason"])
        self.assertTrue(f.is_file())
        self.evidence["cross_process_exclusion"]={"maintenance":a,"file":b}

if __name__=="__main__":
    unittest.main(verbosity=2)
