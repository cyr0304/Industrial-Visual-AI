"""Pure diagnostic tests: relationship identities cannot be manufactured from repeated placements."""
import os
from pathlib import Path
import sys, unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'cad-parser'))
from occurrence_provenance import audit_mapped_items

GEOM=b"""
#1=PRODUCT_DEFINITION('parent','','','');
#2=PRODUCT_DEFINITION('child','','','');
#3=PRODUCT_DEFINITION_SHAPE('','',#1);
#4=SHAPE_DEFINITION_REPRESENTATION(#3,#8);
#5=PRODUCT_DEFINITION_SHAPE('','',#2);
#6=SHAPE_DEFINITION_REPRESENTATION(#5,#7);
#7=ADVANCED_BREP_SHAPE_REPRESENTATION('',(#20),#100);
#8=ADVANCED_BREP_SHAPE_REPRESENTATION('',(#50,#51,#20),#100);
#9=REPRESENTATION_MAP(#20,#7);
#11=NEXT_ASSEMBLY_USAGE_OCCURRENCE('a','', '',#1,#2,$);
#12=NEXT_ASSEMBLY_USAGE_OCCURRENCE('b','', '',#1,#2,$);
#20=AXIS2_PLACEMENT_3D('',#21,#22,#23);
#21=CARTESIAN_POINT('',(0.,0.,0.));
#22=DIRECTION('',(0.,0.,1.));
#23=DIRECTION('',(1.,0.,0.));
#30=AXIS2_PLACEMENT_3D('',#31,#22,#23);
#31=CARTESIAN_POINT('',(1.,2.,3.));
#50=MAPPED_ITEM('',#9,#20);
#51=MAPPED_ITEM('',#9,#30);
"""
class TestProof(unittest.TestCase):
 def test_symmetric_pair_never_commits_a_permutation(self):
  a=audit_mapped_items(GEOM)
  self.assertEqual([r['status'] for r in a['rows']],['AMBIGUOUS','AMBIGUOUS'])
  self.assertEqual([r['candidates'] for r in a['rows']],[['#50','#51']]*2)
  self.assertFalse(any(r.get('selected') for r in a['rows']))
 def test_no_entity_order_fallback(self):
  a=audit_mapped_items(GEOM)
  b=audit_mapped_items(b';'.join(reversed(GEOM.strip().rstrip(b';').split(b';')))+b';')
  self.assertEqual(a['rows'],b['rows'])
 def test_singleton_is_structural_not_explicit(self):
  b=GEOM.replace(b'#12=NEXT_ASSEMBLY_USAGE_OCCURRENCE',b'#12=OTHER').replace(b'(#50,#51,#20)',b'(#50,#20)')
  a=audit_mapped_items(b)
  self.assertEqual(a['rows'][0]['status'],'SINGLE_STRUCTURAL_CANDIDATE')
  self.assertEqual(a['rows'][0]['candidates'],['#50']); self.assertFalse(a['publish_authorized'])
 def test_mismatched_counts_do_not_collapse(self):
  a=audit_mapped_items(GEOM.replace(b'(#50,#51,#20)',b'(#50,#20)'))
  self.assertTrue(all(r['status']=='CARDINALITY_MISMATCH' for r in a['rows']))
 def test_identical_pose_even_more_ambiguous(self):
  a=audit_mapped_items(GEOM.replace(b"#51=MAPPED_ITEM('',#9,#30)",b"#51=MAPPED_ITEM('',#9,#20)"))
  self.assertTrue(all(r['status']=='AMBIGUOUS' for r in a['rows']))
 def test_input_strings_not_tokens(self):
  a=audit_mapped_items(GEOM.replace(b"'parent'", b"'parent; ''#888=NEXT_ASSEMBLY_USAGE_OCCURRENCE(''''#1,#2);'"))
  self.assertEqual(len(a['rows']),2)
 def test_authentic_moon_reference_pairs(self):
  home=os.environ.get('IVA_STEP_TEST_FIXTURES')
  if not home:self.skipTest('Set IVA_STEP_TEST_FIXTURES to the original STEP fixture directory')
  data=(Path(home)/'moon_buggy_asm.stp').read_bytes()
  import hashlib
  self.assertEqual(hashlib.sha256(data).hexdigest(),'20a2084d5401362898d8ae9e018521d3cde58cfa1e17af080acae962185227bc')
  a=audit_mapped_items(data)
  self.assertEqual(a['occurrence_count'],23);self.assertEqual(a['mapped_item_count'],23);self.assertEqual(a['cdsr_count'],0)
  self.assertFalse(a['unsupported'])
  rows=[r for r in a['rows'] if r['status']=='AMBIGUOUS']
  self.assertEqual({r['occurrence']:r['candidates'] for r in rows},
    {'#9400':['#8110','#8120'],'#9700':['#8110','#8120'],'#11300':['#10010','#10020'],'#11600':['#10010','#10020']})
  self.assertEqual(sum(r['status']=='SINGLE_STRUCTURAL_CANDIDATE' for r in a['rows']),19)
  self.assertTrue(all(r['incoming_entity_types']==['CC_DESIGN_SECURITY_CLASSIFICATION'] for r in rows))
  self.assertFalse(a['publish_authorized'])
if __name__=='__main__':unittest.main()
