import sys,json,unittest,hashlib,subprocess,tempfile
from pathlib import Path
s=Path(__file__).resolve().parents[1]/'src';sys.path[:0]=[str(s),str(s.parents[1]/'tools/orchestrator')]
from showcase_structure import structure_plan,verified_duration
from video_job import score_filter,SCORE,SCORE_SHA
def make(n,graph,defs,assembly_count=1):
    rows=[dict(id=str(i),mesh_id='m'+str(i),solid_id='s'+str(i),glb_mesh_index=i,kind='source_solid',definition_id='d'+str(i%defs),source_occurrence=({'id':str(i)} if graph else None),cad_world_bounds_mm={'min':[i,0,0],'max':[i+1,1,1]}) for i in range(n)]
    if graph:rows +=[dict(id='assembly'+str(i),kind='assembly') for i in range(assembly_count)]
    return dict(nodes=rows,step_occurrence_count=n if graph else 0)
class Test(unittest.TestCase):
 def test_S(self):p=structure_plan(make(1,False,1));self.assertEqual((p['tier'],p['seconds'],p['explode']),('S',16,False))
 def test_M(self):p=structure_plan(make(6,True,3));self.assertEqual((p['tier'],p['seconds'],p['explode']),('M',28,True))
 def test_monolithic_compound(self):p=structure_plan(make(9,False,9));self.assertEqual((p['tier'],p['seconds'],p['explode']),('M',24,False))
 def test_genuine_L(self):p=structure_plan(make(108,True,34));self.assertEqual((p['tier'],p['seconds'],p['explode']),('L',36,True))
 def test_bytes_do_not_count(self):a=make(1,False,1);self.assertEqual(structure_plan(a),structure_plan({**a,'file_bytes':200000000}))
 def test_no_objects(self):self.assertRaises(ValueError,structure_plan,make(0,False,0))
 def test_colocated(self):
    a=make(9,True,9)
    for n in a['nodes']:n['cad_world_bounds_mm']={'min':[0,0,0],'max':[1,1,1]}
    self.assertFalse(structure_plan(a)['explode'])
 def test_public_duration(self):
    a=make(1,False,1);p=structure_plan(a);q={'frames':480}
    self.assertTrue(verified_duration({'seconds':16,'showcase_plan':p},q,a))
    self.assertFalse(verified_duration({'seconds':16},q,a))
    self.assertFalse(verified_duration({'seconds':16,'showcase_plan':{**p,'tier':'M'}},q,a))
    self.assertFalse(verified_duration({'seconds':16,'showcase_plan':p},{'frames':479},a))
    self.assertFalse(verified_duration({'seconds':1},{'frames':30},a))
    self.assertTrue(verified_duration({'seconds':36},{'frames':1080},a))
 def test_score(self):
    self.assertEqual(hashlib.sha256(SCORE.read_bytes()).hexdigest(),SCORE_SHA)
    for sec in (16,24,28,36,60):
        f=score_filter(sec);self.assertIn('afade',f);self.assertIn('acrossfade',f) if sec>=36 else self.assertNotIn('acrossfade',f)
    self.assertRaises(ValueError,score_filter,1)
if __name__=='__main__':unittest.main()
