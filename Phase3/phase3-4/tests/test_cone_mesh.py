"""Real STEP regression. Supply the immutable public fixture via IVA_BOXY_STEP."""
import json,math,os,sys,unittest
from collections import Counter
from pathlib import Path
P=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(P/'outputs/phase3-1-r1/tools/cad-pipeline'),str(P/'cad-parser')]
import mesher as subject
from mesher import tessellate
from unittest.mock import patch
from OCP.STEPControl import STEPControl_Reader
from OCP.IFSelect import IFSelect_RetDone
from OCP.TopAbs import TopAbs_SOLID, TopAbs_FACE
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from occt_reader import shape_items
from common import cross,sub,dot

@unittest.skipUnless(os.getenv('IVA_BOXY_STEP'),'set IVA_BOXY_STEP to run real STEP regression')
class Boxy(unittest.TestCase):
 def test_closed_cone_preserves_every_face_and_direction(self):
    reader=STEPControl_Reader()
    self.assertEqual(reader.ReadFile(os.environ['IVA_BOXY_STEP']),IFSelect_RetDone)
    reader.SetSystemLengthUnit(1.);reader.TransferRoots();solids=shape_items(reader.OneShape(),TopAbs_SOLID)
    self.assertEqual(len(solids),1);solid=solids[0]
    settings={'linear_mm':.12, 'angular_rad':.25}
    mesh=tessellate(solid,settings,lambda face:{})
    self.assertEqual(mesh['opposing_normal_triangles'],0)
    self.assertEqual(mesh['refinement']['initial_opposing'],30)
    self.assertEqual(mesh['refinement']['initial_face_indices'],[37])
    self.assertEqual(mesh['refinement']['attempts'],1)
    self.assertEqual(len(mesh['faces']),len(shape_items(solid,TopAbs_FACE)))
    self.assertEqual(len(mesh['faces']),80)
    p=GProp_GProps();BRepGProp.VolumeProperties_s(solid,p)
    self.assertLess(abs(mesh['mesh_signed_volume_mm3']/p.Mass()-1),.02)
    vs=mesh['vertices_mm'];ns=mesh['normals']
    for u,v,w in mesh['triangles']:
        normal=cross(sub(vs[v],vs[u]),sub(vs[w],vs[u]))
        self.assertGreater(sum(dot(normal,ns[i]) for i in (u,v,w)),0)
    # Weld coincident copies of face-boundary vertices only for an independent closure audit.
    pts=[tuple(round(v,7) for v in p) for p in vs]; edges=Counter()
    for a,b,c in mesh['triangles']:
        for u,v in ((a,b),(b,c),(c,a)):edges[pts[u],pts[v]]+=1
    self.assertEqual(sum(1 for (a,b),v in edges.items() if v!=1 or edges[b,a]!=1),0)
    bounds=[[h(v[j] for v in vs) for j in range(3)] for h in (min,max)]
    for got,exp in zip(bounds,[[-40,-40,0],[40,40,80]],strict=True):
        self.assertLess(max(abs(a-b) for a,b in zip(got,exp)),0.01)
    print(json.dumps(dict(triangles=len(mesh['triangles']),faces=len(mesh['faces']),bounds=bounds,source_volume=p.Mass(),mesh_volume=mesh['mesh_signed_volume_mm3'],recovery=mesh.get('refinement')),ensure_ascii=False))
class ConservativeRefinement(unittest.TestCase):
 def test_other_failures_cannot_trigger_a_retry(self):
    with patch.object(subject, "_mesh_once", side_effect=ValueError("unrelated")) as once:
        with self.assertRaisesRegex(ValueError, "unrelated"):
            tessellate(None, {}, lambda f:{})
        self.assertEqual(once.call_count,1)
 def test_budget_without_second_mesh(self):
    with patch.object(subject,"_mesh_once",side_effect=subject._ConeChordConflict([1],1,50_001)) as once:
        with self.assertRaisesRegex(ValueError,"exceeds retry budget"):
            tessellate(None,{},lambda f:{})
        self.assertEqual(once.call_count,1)
 def test_second_failure_still_blocks(self):
    with patch.object(subject,"_mesh_once",side_effect=[subject._ConeChordConflict([1],1,10),ValueError("still opposing")]) as once, patch.object(subject,"BRepTools"):
        with self.assertRaisesRegex(ValueError,"still opposing"):
            tessellate(None,{'linear_mm':.12,'angular_rad':.25},lambda f:{})
        self.assertEqual(once.call_count,2)
        self.assertFalse(once.call_args.kwargs['allow_cone_retry'])
 def test_unclosed_mesh_rejected(self):
    with self.assertRaisesRegex(ValueError,"closed two-manifold"):
        subject._verify_refined_closure({'vertices_mm':[(0,0,0),(1,0,0),(0,1,0)],'triangles':[(0,1,2)]})
if __name__=='__main__':unittest.main()
