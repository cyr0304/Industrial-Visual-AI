from pathlib import Path
import sys,time,unittest,threading,types
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from candidate_runtime12 import feature,candidate_slot,verify,WORK,SRC
from dual_disk_budget import GIB,Sample,Lane
from production_gate_adapter import ProductionGate,HostSample,active_stage_gate,WorkerGateRequired
from resource_autonomy12 import CandidateAdmission,Profile
class T(unittest.TestCase):
 def setUp(self):
  self.f={'c_free':48*GIB,'d_free':100*GIB,'ram_free':12*GIB,'ram_total':16*GIB}
  self.owner=object();self.g=ProductionGate(probe=lambda:HostSample(Sample(self.f['c_free'],self.f['d_free'],time.monotonic()),self.f['ram_free'],self.f['ram_total']),owner_token=self.owner)
  self.rows=[];self.job='upload-9a36bc5066307bb3';self.s=types.SimpleNamespace(dual_gate=self.g,stop=threading.Event(),_resource_note_lock=threading.RLock(),_resource_notes={},journal=types.SimpleNamespace(write=lambda l,e,**k:self.rows.append((l,e,k))),_note_gate_hold=lambda *a:None)
  self.s.autonomy12=CandidateAdmission(self.g,self.owner,lambda:self.f,Profile(),scope='IVA12_ISOLATED_CANDIDATE')
 def test_worker_context_and_terminal_release(self):
  with patch('candidate_runtime12.admission_hold',return_value=None):
   with candidate_slot(self.s,WORK,self.job,'cad','cad-1',False) as accepted:
    self.assertTrue(accepted); native=active_stage_gate.get(); self.assertEqual(native.permit.lease.job,self.job);self.assertEqual(native.attempt,'cad-1');self.assertEqual(native.observe().disk.remaining.d,24*GIB)
   self.assertIsNone(active_stage_gate.get());self.assertEqual(self.g.public_status()['active_reserved_bytes'],0)
   self.assertEqual([x[1] for x in self.rows],['candidate12_admit','candidate12_release'])
 def test_new_native_attempt_required(self):
  with patch('candidate_runtime12.admission_hold',return_value=None):
   with candidate_slot(self.s,WORK,self.job,'cad','cad-2',False) as yes:self.assertTrue(yes)
   with candidate_slot(self.s,WORK,self.job,'cad','cad-2',False) as no:self.assertFalse(no)
   with candidate_slot(self.s,WORK,self.job,'cad','cad-3',False) as yes:self.assertTrue(yes)
 def test_guard_denies_no_charge(self):
  with patch('candidate_runtime12.admission_hold',return_value={'reason':'HOST_QUOTA'}):
   with candidate_slot(self.s,WORK,self.job,'video',self.job+'-showcase-000000000001',False) as accepted:self.assertFalse(accepted)
   self.assertEqual(self.g.public_status()['active_reserved_bytes'],0);self.assertEqual(self.rows,[])
 def test_wrong_port_and_namespace(self):
  with self.assertRaises(WorkerGateRequired):verify(WORK,SRC,5340)
  with self.assertRaises((OSError,WorkerGateRequired)):verify(WORK,Path('X:/wrong'),5382)
 def test_unknown_source_remains_unsized(self):
  f=feature(WORK,'upload-23c9a9bc63fd864e','video');self.assertEqual(f.grade,'U')
 def test_stage_hold_bounds_only_when_no_native_writer(self):
  from candidate_runtime12 import CandidateLease
  from production_gate_adapter import StagePressureHold
  from types import SimpleNamespace as NS
  h=CandidateLease.__new__(CandidateLease);h.job='j';h.attempt='a';h.permit=object();h._wait_since=None
  h.adapter=NS(before_stage=lambda *args:NS(allow_new_stage=False,reason='remaining_work_no_longer_fits'))
  h.writers_exited=lambda:True
  with patch('candidate_runtime12.time.monotonic',side_effect=[1,92]):
   self.assertFalse(h.before_stage().allow_new_stage)
   with self.assertRaises(StagePressureHold):h.before_stage()
  h.writers_exited=lambda:False
  self.assertFalse(h.before_stage().allow_new_stage)
if __name__=='__main__':unittest.main()
