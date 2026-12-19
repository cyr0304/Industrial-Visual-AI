import sys
import os
import tempfile
import unittest
import uuid
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from iva14_budget import Budget,Hold,utc,GIB
from iva14_budget_disk import census,file_facts
try:from iva14_facts import Store
except ImportError:Store=None

class Round14(unittest.TestCase):
    def test_bounded_metadata_census_exposes_real_growth_not_credit(self):
        if os.name!="nt":self.skipTest("NTFS native measurements")
        with tempfile.TemporaryDirectory() as d:
            work=Path(d);root=work/"jobs"/"attempt"/"frames-000001";root.mkdir(parents=True)
            p=root/"one.png";p.write_bytes(b"a"*18000)
            try:os.link(p,root/"two.png")
            except OSError:self.skipTest("no hardlinks")
            row=census(work,"job","attempt","VIDEO",seconds=3)
            self.assertEqual(row["coverage"],"METADATA_CENSUS",row)
            self.assertEqual(row["allocated_distinct_bytes"],file_facts(p)[1])
            self.assertEqual(row["temporary_allocated_bytes"],row["allocated_distinct_bytes"])
            self.assertEqual(row["distinct_files"],1)
            self.assertIsNone(row["reclaimed_bytes"])
            os.link(p,work/"outside")
            self.assertEqual(census(work,"job","attempt","VIDEO",seconds=3)["coverage"],"PARTIAL")
    @unittest.skipIf(Store is None,"Forge shared Store required in integrated checkout")
    def test_real_sqlite_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp).absolute();work=p/"work";work.mkdir()
            store=Store(p/"facts.sqlite3","IVA14_FIXTURE",work)
            scope=store.scope
            b=Budget(store,scope,owner=store.owner,sampler=lambda:dict(c_free=30*GIB,
                   d_free=96*GIB,ram_free=5*GIB,ram_total=16*GIB,sample_utc=utc()))
            def open_(kind,a=None):
                store.emit(dict(schema=1,scope=scope,event_id=str(uuid.uuid4()),kind=kind,
                      job_id="job",attempt_id=a,artifact_id=None,occurred_utc=utc(),payload={}))
            open_("JOB_OPEN");open_("ATTEMPT_OPEN","att")
            q=b.quote("job","att","VIDEO"); self.assertEqual(q.decision,"ACCEPT",q.reason)
            b.record_decision(q); b.claim(q); b.sample("job","att","VIDEO",stage="boundary")
            self.assertEqual(store.list_resources()[0]["remaining_d_bytes"],24*GIB)
            self.assertEqual(b.quote("different","other","CAD").decision,"DEFER")
            b.release("job","att","VIDEO",writers_exited=True)
            self.assertEqual(store.list_resources(),[])
            self.assertEqual(b.quote("job","att","VIDEO").decision,"REJECT")
if __name__=="__main__":unittest.main()

