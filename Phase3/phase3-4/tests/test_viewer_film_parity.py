from pathlib import Path
from copy import deepcopy
import unittest,sys
s=Path(__file__).resolve().parents[1]/'src';sys.path[:0]=[str(s),str(s.parents[1]/'tools/orchestrator')]
from showcase_structure import structure_plan,verified_duration
from showcase_parity import bind,V2,BUNDLE,audit_poses
from test_showcase_structure import make
class Parity(unittest.TestCase):
 def setUp(self):
  self.g='a'*64;self.m='b'*64;self.man=make(3,False,3);self.man['artifacts']={'glb':{'sha256':self.g}}
  for i,n in enumerate(self.man['nodes']):n.update(glb_node_index=i,source_brep={'step_entity':'#'+str(i)})
  self.l=dict(schema='iva.viewer.displacements/v2',glb=self.g,manifest=self.m,can_expand=True,rows=[[str(i),True,i,'s'+str(i),'#'+str(i),[i*.1,-i*.3,i*.2]] for i in range(3)])
  self.base=structure_plan(self.man);self.p,self.v=bind(self.man,self.l,self.base,self.g,self.m)
  self.cfg=dict(seconds=self.p['seconds'],showcase_plan=self.p,viewer_layout=self.l,scene_manifest_sha256=self.m,glb_sha256=self.g)
  self.q=dict(frames=720,viewer_parity=dict(layout=self.p['layout_sha256'],solver=BUNDLE,frames=720,restored=True,full_expansion=True))
 def test_verified(self):
  self.assertTrue(verified_duration(self.cfg,self.q,self.man));self.assertEqual(self.v['1'],[.1,-.2,-.3])
 def test_old_result_still_playable(self):
  self.assertTrue(verified_duration(dict(seconds=24,showcase_plan=self.base),dict(frames=720),self.man));self.assertTrue(verified_duration(dict(seconds=36),dict(frames=1080),self.man))
 def test_wrong_qa(self):
  for patch in ({'restored':False},{'solver':'x'},{'layout':'x'},{'full_expansion':False},{'frames':719}):
   self.assertFalse(verified_duration(self.cfg,dict(self.q,viewer_parity={**self.q['viewer_parity'],**patch}),self.man))
 def test_manifest_or_layout_forgery(self):
  for i,val in [(0,'bad'),(1,1),(2,42),(3,'stranger'),(4,'wrong'),(5,[float('nan'),0,0])]:
   l=deepcopy(self.l);l['rows'][0][i]=val
   self.assertFalse(verified_duration({**self.cfg,'viewer_layout':l},self.q,self.man))
 def test_inaccurate_duplicate_or_missing(self):
  for rows in (self.l['rows'][:-1],self.l['rows'][:-1]+[self.l['rows'][0]]):
   self.assertFalse(verified_duration({**self.cfg,'viewer_layout':{**self.l,'rows':rows}},self.q,self.man))
 def test_downgrade_rejected(self):
  self.assertFalse(verified_duration({**self.cfg,'showcase_plan':self.base},self.q,self.man))
  self.assertFalse(verified_duration(dict(seconds=36),dict(frames=1080,viewer_parity={}),self.man))
 def test_wrong_bounds_or_secondary_claim(self):
  self.assertFalse(verified_duration({**self.cfg,'seconds':16},self.q,self.man))
  for a in ({'tier':'L'},{'eligible':0},{'chapter':'assembly explosion'}):
   self.assertFalse(verified_duration({**self.cfg,'showcase_plan':{**self.p,**a}},self.q,self.man))
 def test_nested_descendant_actual_offset_remains_bound(self):
  l=deepcopy(self.l);l['rows'][1][1]=False
  p,v=bind(self.man,l,self.base,self.g,self.m);self.assertEqual(p['eligible'],2);self.assertEqual(len(v),3)
 def test_pose_trace_refuses_unseen_all_frames_or_nonrestored(self):
  q=dict(path='exact_viewer_geometric',layout_sha256=self.p['layout_sha256'],pieces=3,expansion=0,viewer_max_matrix_error=0,projected_width=.85,projected_height=.81)
  poses=[dict(frame=i,shot=q,restoration_error=0) for i in range(1,721)]
  with self.assertRaises(ValueError):audit_poses(self.p,poses,720)
  poses[503]['shot']={**q,'expansion':1};self.assertTrue(audit_poses(self.p,poses,720)['full_expansion'])
  for patch in ({'viewer_max_matrix_error':1e-5},{'projected_width':1.1},{'path':'cad_centers_stable_id'}):
   poses[300]['shot']={**q,**patch}
   with self.assertRaises(ValueError):audit_poses(self.p,poses,720)
   poses[300]['shot']=q
  poses[-1]['restoration_error']=.1
  with self.assertRaises(ValueError):audit_poses(self.p,poses,720)
if __name__=='__main__':unittest.main()
