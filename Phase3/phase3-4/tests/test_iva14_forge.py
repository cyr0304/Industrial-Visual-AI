"""Native controller fence, immutable variant reopen, durable preclaim holds. No render."""
import json,os,subprocess,sys,tempfile,threading,unittest
from pathlib import Path
from types import SimpleNamespace
from iva14_runtime import Runtime
from worker_scheduler import controller_lock
from iva14_facts import FactError
J='upload-0000000000000001'
def build(base,lock=None):
    w=base/'work';w.mkdir(exist_ok=True);c=base/'control';c.mkdir(exist_ok=True)
    cfg=dict(schema=1,budget='PROD_ACTIVE',video='SHADOW',cleanup='OFF',canary_jobs=[],tiny_job=None,canary_artifacts=[],policy_version='IVA14_INTERNAL_TEMP_QUARANTINE_V1')
    (c/'operator.json').write_text(json.dumps(cfg),'utf8')
    return Runtime(w,Path(__file__).parents[1]/'src',c,'IVA14_FIXTURE',controller_fence=lock)
def seed(base,phase):
    rt=build(base);ev=rt.open(J,'one','video')
    ev('AUDIT_NATIVE_FENCE',{'birth':rt.store.owner,'state':phase})
    ev('RESOURCE_CLAIM',{'owner':rt.store.owner,'lane':'VIDEO','remaining_c_bytes':0,'remaining_d_bytes':24*(1<<30)})
class ForgeAcceptance(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=os.getenv('IVA14_C_FIXTURE_BASE'));self.addCleanup(tmp.cleanup);self.b=Path(tmp.name)
    def restart(self,phase):
        sp=subprocess.run([sys.executable,'-B','-c',"import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from test_iva14_forge import seed;seed(Path(sys.argv[2]),sys.argv[3])",str(Path(__file__).parent),str(self.b),phase],capture_output=True,text=True)
        self.assertEqual(sp.returncode,0,sp.stderr)
        self.assertEqual(build(self.b).restart[0]['status'],'HELD')
        with controller_lock(self.b/'work') as fence:
            self.assertTrue(fence.matches(self.b/'work'));state=build(self.b,fence)
        self.assertFalse(fence.matches(self.b/'work'))
        return state
    def test_dead_controller_known_no_writer_reconciles_only_with_native_lock(self):
        rt=self.restart('NO_CHILD_GRANTED');self.assertEqual(rt.restart[0]['status'],'RECONCILED',rt.restart);self.assertEqual(rt.store.list_resources(),[])
    def test_dead_controller_armed_writer_stays_held_despite_new_controller_lock(self):
        rt=self.restart('ARMED');self.assertEqual(rt.restart[0]['status'],'HELD');self.assertEqual(len(rt.store.list_resources()),1)
    def test_manual_variant_and_retry_keep_same_job_distinct_immutable_attempts(self):
        rt=build(self.b);orig=J+'-showcase-000000000001';ev=rt.open(J,orig,'video');ev('ATTEMPT_FINISH',{'final_state':'PASS'});ev('JOB_FINISH',{'final_state':'PASS'});prior=rt.store.read('attempt',(J,orig))
        for n,st in [(2,'FAIL'),(3,'PASS')]:
            nxt=J+'-turntable-'+str(n).zfill(12);rec=rt.work/'upload'/J/'video-variants/turntable.json';rec.parent.mkdir(parents=True,exist_ok=True);rec.write_text(json.dumps({'attempt':nxt,'status':'QUEUED'}),'utf8')
            ev=rt.open(J,nxt,'video');ev('ATTEMPT_FINISH',{'final_state':st});ev('JOB_FINISH',{'final_state':st})
            with self.assertRaises(FactError):rt.open(J,nxt,'video')
            self.assertEqual(rt.store.read('attempt',(J,orig)),prior)
        self.assertEqual(rt.store.read('job',J)['current_attempt'],nxt)
    def test_repeated_pressure_preclaim_records_one_reason_without_new_attempt(self):
        rt=build(self.b);rt.budget.sampler=lambda:{'ram_free':1,'ram_total':16<<30,'c_free':24<<30,'d_free':30<<30,'sample_utc':__import__('iva14_facts').utc()}
        scheduler=SimpleNamespace(stop=threading.Event(),dual_gate=SimpleNamespace(public_status=lambda:{}),_note_gate_hold=lambda *a:None)
        for i in range(2):
            with rt.slot(scheduler,'video',J,J+'-showcase-000000000001',False) as ok:self.assertFalse(ok)
        with rt.store._conn() as db:
            self.assertEqual(db.execute("select count(*) from ev where kind='RESOURCE_DECISION'").fetchone()[0],1)
            self.assertEqual(db.execute("select count(*) from attempts").fetchone()[0],0)
