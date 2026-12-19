"""Read-only packaging contract. These are byte/identity tests, not a conversion."""
import json,sys,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops14'))
from verify_packaged_cad_refs import GOLD,IDS,validate
BASE=Path(__file__).resolve().parents[2]
class PackagedCAD(unittest.TestCase):
 def test_five_authenticated_objects_and_registry(self):
  self.assertEqual(validate(BASE),IDS)
 def test_missing_swapped_and_mutated_references_fail_closed(self):
  original=Path.read_bytes
  for k in GOLD:
   p=BASE/'outputs/phase3-1-r1/glb'/(k+'.glb')
   for how in ('missing','swapped','corrupt'):
    def substitute(path):
     if path!=p:return original(path)
     if how=='missing':raise FileNotFoundError(str(path))
     if how=='swapped':return original(next(f for f in p.parent.glob('cad-*.glb') if f!=p))
     data=original(path);return data[:-1]+bytes([data[-1]^1])
    with self.subTest(k=k,how=how),patch.object(Path,'read_bytes',substitute),self.assertRaises((ValueError,FileNotFoundError)):validate(BASE)
 def test_added_known_source_cannot_silently_lack_its_glb(self):
  orig=Path.read_bytes;reg=BASE/'CAD-Inputs/CAD-Input-Registry.json'
  def sub(p):
   b=orig(p)
   if p!=reg:return b
   z=json.loads(b.decode('utf-8-sig'));z['files'].append({'input_id':'cad-6e02a0485c15842c','sha256':'0123456789abcdef'*4});return json.dumps(z).encode('utf-8')
  with patch.object(Path,'read_bytes',sub),self.assertRaisesRegex(ValueError,'known input'):validate(BASE)
if __name__=='__main__':unittest.main()
