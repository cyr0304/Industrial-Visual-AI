import copy
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from datetime import datetime, timezone, timedelta
from time import monotonic

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from iva14_budget import Budget, Hold, FALLBACK, GIB, native_features, utc
from resource_autonomy12 import Features, STANDARD, ObservedUse
from dual_disk_budget import Bytes

class Store:
    def __init__(self): self.ev={};self.rows={}
    def read(self,kind,key):
        if kind=="event":return self.ev.get(key)
        return self.rows.get(key)
    def list_resources(self,active_only=True): return [x for x in self.rows.values() if x["active"]]
    def emit(self,e):
        k=e["kind"];eid=e["event_id"];p=e["payload"];key=(e["job_id"],e["attempt_id"],p["lane"])
        if eid in self.ev:raise RuntimeError("duplicate")
        if k=="RESOURCE_CLAIM":
            if self.list_resources() or key in self.rows: raise RuntimeError("CONFLICT")
            self.rows[key]={**p,"active":True}
        if k in ("RESOURCE_SAMPLE","RESOURCE_RELEASE"):
            self.rows[key].update(p,active=k!="RESOURCE_RELEASE")
        self.ev[eid]=copy.deepcopy(e)
        return e

class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.s=Store()
        self.raw={"c_free":30*GIB,"d_free":90*GIB,"ram_free":5*GIB,"ram_total":16*GIB,
                  "commit_headroom_bytes":0,"sample_utc":utc()}
        self.b=Budget(self.s,"IVA14_FIXTURE",owner="999:abc",sampler=lambda:dict(self.raw))
    def q(self,features=None,**kwargs):
        return self.b.quote("job-A","attempt-A","video",features,**kwargs)
    def test_correct_grade_no_unearned_reduction(self):
        for ft, grade in [(Features("VIDEO",16,1,40,True,STANDARD,True),"S"),
                          (Features("VIDEO",200000,6,40,True,STANDARD,True),"M"),
                          (Features("VIDEO",9000000,300,900000,True,STANDARD,True),"L"),
                          (None,"U")]:
            q=self.q(ft)
            self.assertEqual((q.forecast.grade,q.forecast.disk.d,q.decision),(grade,FALLBACK,"ACCEPT"))
            self.assertEqual(q.payload["calibration_bank"],"PINNED_14")
            self.assertEqual(q.forecast.qualified_count,0)
    def test_floors_boundaries(self):
        self.raw["c_free"]=25*GIB-1; self.assertEqual(self.q().decision,"REJECT")
        self.raw["c_free"]=25*GIB; self.raw["d_free"]=32*GIB-1;self.assertEqual(self.q().decision,"REJECT")
        self.raw["d_free"]=56*GIB;self.assertEqual(self.q().decision,"ACCEPT")
        self.assertEqual(self.q(ingress_bytes=1).decision,"DEFER")
        self.raw["d_free"]=35*GIB;self.assertEqual(self.q().decision,"DEFER")
    def test_ram_and_commit_not_interchangeable(self):
        self.raw.update(ram_total=10*GIB,ram_free=2*GIB)
        self.assertEqual(self.q().decision,"DEFER")
        self.raw["ram_free"]+=1;self.assertEqual(self.q().decision,"ACCEPT")
        self.raw.update(ram_total=20*GIB,ram_free=3*GIB)
        self.assertEqual(self.q().decision,"DEFER")
        self.raw["ram_free"]+=1; self.assertEqual(self.q().decision,"ACCEPT")
        self.raw["ram_free"]=GIB; self.assertEqual(self.q().decision,"REJECT")
    def test_no_duplicate_on_recovery_and_no_new_writer_until_proof(self):
        q=self.q();self.b.claim(q)
        self.assertEqual(self.b.quote("job-B","attempt-B","CAD").decision,"DEFER")
        self.assertEqual(self.q().decision,"DEFER")
        with self.assertRaises(Hold): self.b.claim(q)
        b=Budget(self.s,"IVA14_FIXTURE",owner="998:def",sampler=lambda:self.raw)
        self.assertEqual(b.quote("job-B","attempt-B","CAD").decision,"DEFER")
        with self.assertRaises(Hold): b.release(q.job,q.attempt,q.lane,writers_exited=True)
        with self.assertRaises(Hold): self.b.release(q.job,q.attempt,q.lane,writers_exited=False)
        e=self.b.release(q.job,q.attempt,q.lane,writers_exited=True)
        self.assertEqual(self.b.release(q.job,q.attempt,q.lane,writers_exited=True),e)
        self.assertIsNone(e["payload"]["actual_reclaimed_bytes"])
        self.assertEqual(self.q().decision,"REJECT")
    def test_orphan_does_not_get_freed_on_pid_absence(self):
        q=self.q();self.b.claim(q)
        b=Budget(self.s,"IVA14_FIXTURE",owner="new:birth",sampler=lambda:self.raw)
        with self.assertRaises(Hold):b.reconcile(q.job,q.attempt,q.lane,probe=lambda r:{"all_writers_exited":True})
        self.assertEqual(len(self.s.list_resources()),1)
        f=lambda r:dict(owner=r["owner"],pid_birth_verified=True,all_writers_exited=True,
                        no_inflight_write=True,native_controller_fenced=True)
        b.reconcile(q.job,q.attempt,q.lane,probe=f)
        self.assertEqual(len(self.s.list_resources()),0)
        self.assertEqual(b.reconcile(q.job,q.attempt,q.lane,probe=f),"NO_OPEN_RESERVATION")
    def test_verified_allocation_only_counts_once(self):
        q=self.q(); self.b.claim(q)
        fn=lambda obs:self.b.sample(q.job,q.attempt,q.lane,stage="chunk",observation=obs)["payload"]
        x=ObservedUse(q.job,q.attempt,Bytes(0,2*GIB),monotonic(),"QUALIFIED")
        self.assertEqual(fn(x)["remaining_d_bytes"],22*GIB)
        self.assertEqual(fn(x)["remaining_d_bytes"],22*GIB)
        self.assertEqual(fn(replace(x,sample_monotonic=monotonic()-10))["remaining_d_bytes"],24*GIB)
        self.assertEqual(fn(None)["credit_coverage"],"UNKNOWN_NO_CREDIT")
        with self.assertRaises(Hold): fn(replace(x,attempt="alien"))
        with self.assertRaises(Hold): fn(replace(x,volume_credit=Bytes(0,25*GIB)))
        with self.assertRaises(Hold): fn(replace(x,disagreement=True))
    def test_decision_not_claim_and_no_log_poll_spam(self):
        q=self.q(); e=self.b.record_decision(q,result="SHADOW"); self.b.record_decision(self.q(),result="SHADOW")
        self.assertEqual(len(self.s.ev),1); self.assertEqual(self.s.rows,{})
        self.assertEqual(e["payload"]["effective_decision"],"SHADOW")
    def test_missing_stale_or_corrupt_capacity(self):
        for k,v in (("ram_total",False),("d_free",-1),("sample_utc","yesterday"),
                    ("sample_utc",(datetime.now(timezone.utc)-timedelta(seconds=8)).isoformat())):
            old=self.raw[k]; self.raw[k]=v; self.assertEqual(self.q().decision,"REJECT"); self.raw[k]=old
        self.assertEqual(self.q(ingress_bytes=False).decision,"DEFER")
    def test_uncalibrated_no_gpu_bypass_concurrency(self):
        q=self.q(); self.assertEqual(q.decision,"ACCEPT"); self.b.claim(q)
        self.assertEqual(self.b.quote("job-B","attempt-B","CAD").decision,"DEFER")
        with self.assertRaises(ValueError):native_features(Path("."),"../evil","VIDEO")
    def test_actual_inflight_not_counted_twice(self):
        self.raw["d_free"]=56*GIB
        self.assertEqual(self.q().payload["projected_d_bytes"],32*GIB)
        self.b.claim(self.q());self.raw["d_free"]-=2*GIB
        self.b.sample("job-A","attempt-A","VIDEO",stage="render",
            observation=ObservedUse("job-A","attempt-A",Bytes(0,2*GIB),monotonic(),"QUALIFIED"))
        row=self.s.list_resources()[0]
        self.assertEqual(self.raw["d_free"]-row["remaining_d_bytes"],32*GIB)
if __name__=="__main__":unittest.main()
