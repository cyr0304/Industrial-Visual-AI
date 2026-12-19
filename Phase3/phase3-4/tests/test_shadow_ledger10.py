import threading,unittest
from shadow_ledger10 import *
class Safety(unittest.TestCase):
 def setUp(self):
  self.t=10
  self.l=Ledger('D-NTFS',now=lambda:self.t)
 def use(self):self.assertTrue(self.l.claim('CAD','A',63*G))
 def proof(self,amount,**kw):
  self.l.attach(('CAD','A'),'D-NTFS',self.t,[FileGrowth('id',amount,0,True)],**kw)
 def test_01_claim_atomic_race(self):
  z=[];b=threading.Barrier(3)
  def f(lane):
   b.wait();z.append(self.l.claim(lane,'X',57*G))
  two=[threading.Thread(target=f,args=(v,)) for v in LANES]
  for t in two:t.start()
  b.wait()
  for t in two:t.join()
  self.assertEqual(sorted(z),[False,True])
 def test_02_both_fit_when_safe(self):
  self.use();self.assertTrue(self.l.claim('VIDEO','B',80*G))
 def test_03_exact_remaining_and_known_dup(self):
  self.use();self.proof(2*G)
  x=self.l.advise(59*G)
  self.assertEqual(x['fixed_available_bytes'],3*G);self.assertEqual(x['shadow_available_bytes'],5*G)
 def test_04_unknown_is_no_credit(self):
  self.use()
  k=self.l.advise(59*G)['rows'][('CAD','A')]
  self.assertEqual(k['physical_attribution'],'UNKNOWN');self.assertIsNone(k['attributed_allocated_bytes'])
 def test_05_alias_cannot_double_count(self):
  self.use();self.assertTrue(self.l.claim('VIDEO','B',81*G));self.proof(G)
  self.l.attach(('VIDEO','B'),'D-NTFS',self.t,[FileGrowth('id',G,0,True)])
  self.assertEqual(self.l.advise(79*G)['delta_bytes'],0)
 def test_06_baseline_excluded(self):
  self.use();self.l.attach(('CAD','A'),'D-NTFS',self.t,[FileGrowth('id',4*G,3*G,True)])
  self.assertEqual(self.l.advise(59*G)['delta_bytes'],G)
 def test_07_overrun(self):
  self.use();self.proof(25*G);self.assertFalse(self.l.advise(99*G)['shadow_can_fit'])
 def test_08_upload_hold_and_transition(self):
  self.assertTrue(self.l.claim('CAD','A',57*G,upload=G))
  self.assertEqual(self.l.advise(57*G)['fixed_available_bytes'],0)
  self.l.handoff_upload(('CAD','A'))
  self.assertEqual(self.l.advise(56*G)['fixed_available_bytes'],0)
 def test_09_failure_and_unconfirmed_hold(self):
  self.use();self.proof(G);self.assertFalse(self.l.finish(('CAD','A')))
  self.assertTrue(self.l.advise(67*G)['rows'][('CAD','A')]['held_unconfirmed_exit'])
  self.assertEqual(self.l.advise(67*G)['delta_bytes'],0)
  self.assertTrue(self.l.finish(('CAD','A'),writer_tree_exit_verified=True));self.assertFalse(self.l.advise(65*G)['rows'])
 def test_10_same_attempt_replay_and_new_retry(self):
  self.use();self.use();self.assertEqual(len(self.l.items),1)
  self.assertFalse(self.l.claim('CAD','A2',100*G))
  self.l.finish(('CAD','A'),writer_tree_exit_verified=True)
  self.assertTrue(self.l.claim('CAD','A2',70*G))
 def test_11_restore_hold_loses_stale_credit(self):
  self.use();self.proof(G)
  r=Ledger.recover(self.l.snapshot(),'D-NTFS',now=lambda:self.t)
  self.assertEqual(r.advise(65*G)['delta_bytes'],0)
  self.assertFalse(r.claim('CAD','A',70*G))
  self.assertTrue(r.finish(('CAD','A'),writer_tree_exit_verified=True))
 def test_12_stale_bad_volume_and_max_required(self):
  self.use();self.proof(2*G,next_required=23*G);self.assertEqual(self.l.advise(59*G)['delta_bytes'],G)
  self.t+=5;self.assertEqual(self.l.advise(59*G)['delta_bytes'],0)
  self.l.attach(('CAD','A'),'WRONG',self.t,[FileGrowth('id',4*G,0,True)])
  self.assertEqual(self.l.advise(59*G)['delta_bytes'],0)
 def test_13_predicates_require_more_than_step_size(self):
  good=dict(instances=1,brep_faces=30,triangles=10000,width=1280,height=720,frames=600,calibrated_key='flange')
  self.assertEqual(model_class(**good),'S')
  self.assertEqual(model_class(**(good|{'calibrated_key':'customer'})),'U')
  self.assertEqual(model_class(**(good|{'width':1920})),'L')
  self.assertEqual(model_class(**(good|{'triangles':None})),'U')
