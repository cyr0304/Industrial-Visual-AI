import os,sys,unittest
from pathlib import Path
R=Path(__file__).resolve().parents[2];sys.path.insert(0,str(R/'outputs/phase3-1-r1/tools/cad-pipeline'))
from pmi_reader import extract_pmi,bind_scene_pmi,supply_cad_units
F=Path(os.environ.get('IVA_QA_FIXTURES',r'X:\IVA-SAMPLE-STEP\fixtures'))/'boxy_with_diamsize.stp'
def grab(b):
    p=extract_pmi(b);supply_cad_units(p,1.);return p['annotations']
class PMI(unittest.TestCase):
    def test_real_ap203e2(self):
        a=grab(F.read_bytes());self.assertEqual(len(a),4)
        dim=next(z for z in a if z['kind']=='diameter')
        self.assertEqual((dim['nominal_mm'],dim['lower_deviation_mm'],dim['upper_deviation_mm']), (12.7,-.01,.01))
        self.assertEqual(dim['face_refs'],['#2045']);self.assertEqual(dim['solid_owners'],['#26'])
        self.assertEqual(dim['geometry_diameter_mm'],26.);self.assertTrue(dim['diameter_mismatch'])
        self.assertEqual({z['label']:z['face_refs'] for z in a if z['kind']=='datum'}, {'A':['#2009'],'B':['#2014'],'C':['#2019']})
    def test_no_unit_guess(self):
        data=F.read_bytes().replace(b'SI_UNIT(.MILLI.,.METRE.)',b'SI_UNIT($,.STERADIAN.)');dim=next(z for z in grab(data) if z['kind']=='diameter')
        self.assertIsNone(dim['nominal_mm'])
    def test_ambiguous_face_not_chosen(self):
        data=F.read_bytes().replace(b"(#2045),#2046",b"(#2045,#2019),#2046")
        dim=next(z for z in grab(data) if z['kind']=='diameter')
        self.assertEqual(set(dim['face_refs']),{'#2045','#2019'});self.assertIsNone(dim['geometry_diameter_mm'])
    def test_not_a_markup(self):
        d=b"ISO-10303-21;HEADER;ENDSEC;DATA;#1=PRODUCT('pmi faked: #2=DATUM(...)','', '', ());/*#2=DATUM();*/ENDSEC;END-ISO-10303-21;"
        self.assertFalse(grab(d))
    def test_missing_mesh_binding_does_not_publish_annotation(self):
        p=extract_pmi(F.read_bytes());node={'id':'x','source_brep':{'step_entity':'#26'},'mesh_id':'m','world_transform_mm':[[int(i==j) for j in range(4)] for i in range(4)]}
        bind_scene_pmi(p,[node],{'m':{'faces':[]}});self.assertFalse(node.get('pmi_annotations'))
if __name__=='__main__':unittest.main()
