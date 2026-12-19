"""Local red/green tests using acknowledged prior isolated diagnostics, never production."""
import hashlib,json,shutil,sys,tempfile,unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
UPSTREAM=ROOT.parent/'outputs/phase3-1-r1/tools/cad-pipeline'
sys.path[:0]=[str(ROOT/'src'),str(UPSTREAM)]
from glb_validator import load_glb,node_matrix
from common import GLTF_TO_SOURCE,SOURCE_TO_GLTF,IDENTITY,multiply,translation_scale
from cad_rotation import normalize_glb_rotation
try:
    from cad_pose_export import preserve_rigid_cad_poses
except ImportError:
    preserve_rigid_cad_poses=None

P=Path(r'X:\IVA-SAMPLE-STEP')/'mirror/Phase3/phase3-4/work/A/cad'
E=Path(r'X:\IVA-SAMPLE-QA')/'EVIDENCE'
POSES={'weldment':'upload-8feb3c901270f413','rear':'upload-d2b73f9cfa7031cd'}
def read(p):return json.loads(p.read_text(encoding='utf-8-sig'))
def ex(node):return multiply(multiply(SOURCE_TO_GLTF,translation_scale(node['local_transform_mm'],.001)),GLTF_TO_SOURCE)

class Poser(unittest.TestCase):
    def check_case(self,name):
        mf=read(P/POSES[name]/'geometry/draft-manifest.json')
        with tempfile.TemporaryDirectory() as ts:
            f=Path(ts)/'subject.glb';shutil.copyfile(E/name/'raw-reexport.glb',f)
            before,bin1=load_glb(f)
            proof={'input_sha256':mf['input_sha256'],'objects':read(E/name/'blend-matrices.json')['objects']}
            proof_path=f.with_suffix('.json');proof_path.write_text(json.dumps(proof),encoding='utf8')
            if preserve_rigid_cad_poses:
                preserve_rigid_cad_poses(f,mf,proof_path,node_matrix)
            else:
                normalize_glb_rotation(f,{n['id']:ex(n) for n in mf['nodes']},node_matrix)
            normalize_glb_rotation(f,{n['id']:ex(n) for n in mf['nodes']},node_matrix)
            after,bin2=load_glb(f)
            self.assertEqual(bin1,bin2)
            by_id={n['id']:n for n in mf['nodes']}
            def verify(i,parent):
                n=after['nodes'][i];orig=before['nodes'][i]
                self.assertEqual(orig['extras'],n['extras']);self.assertEqual(orig.get('mesh'),n.get('mesh'))
                row=by_id[n['extras']['cad_node_id']];actual=node_matrix(n);world=multiply(parent,actual)
                for a,b in ((actual,ex(row)),(world,ex({**row,'local_transform_mm':row['world_transform_mm']}))):
                    self.assertLessEqual(max(abs(x-y) for aa,bb in zip(a,b) for x,y in zip(aa,bb)),2e-7,n['extras']['cad_node_id'])
                for child in n.get('children',[]):verify(child,world)
            for i in after['scenes'][after.get('scene',0)]['nodes']:verify(i,IDENTITY)
    def test_weldment_small_translation(self):self.check_case('weldment')
    def test_rear_child_world_pose(self):self.check_case('rear')

    def test_scene_binding_mismatch_is_not_corrected(self):
        if not preserve_rigid_cad_poses: self.skipTest("pre-fix baseline")
        name='weldment'
        mf=read(P/POSES[name]/'geometry/draft-manifest.json')
        with tempfile.TemporaryDirectory() as ts:
            f=Path(ts)/'subject.glb';shutil.copyfile(E/name/'raw-reexport.glb',f)
            proof={'input_sha256':mf['input_sha256'],'objects':read(E/name/'blend-matrices.json')['objects']}
            proof_path=f.with_suffix('.json');payload=f.read_bytes()
            proof['objects'][mf['nodes'][1]['id']]['parent']=None
            proof_path.write_text(json.dumps(proof),encoding='utf8')
            with self.assertRaisesRegex(ValueError,'parent mismatch'):
                preserve_rigid_cad_poses(f,mf,proof_path,node_matrix)
            self.assertEqual(payload,f.read_bytes())
            proof['objects'][mf['nodes'][1]['id']]['parent']=mf['nodes'][1]['parent_id']
            proof['objects'][mf['nodes'][1]['id']]['world'][0][3] += .001
            proof_path.write_text(json.dumps(proof),encoding='utf8')
            with self.assertRaisesRegex(ValueError,'scene did not preserve'):
                preserve_rigid_cad_poses(f,mf,proof_path,node_matrix)
            self.assertEqual(payload,f.read_bytes())

if __name__=='__main__':unittest.main()
