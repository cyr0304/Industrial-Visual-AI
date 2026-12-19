"""Regression for the public new-uploads policy, isolated asset route and fail-closed HD publication."""
import hashlib,inspect,json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
SOURCE=Path(__file__).resolve().parents[1]/'src';sys.path.insert(0,str(SOURCE))
import video_job as v
from upload_variants import DISPLAY_PLANS,SPECS,Variants
import upload_server as u
from iva14_budget import native_features
from showcase_catalog_b2 import geometry,PIN
class Showcase(unittest.TestCase):
    def test_new_and_old_plans(self):
        self.assertEqual(DISPLAY_PLANS['unified'],('unified',));self.assertEqual(SPECS['unified'],('全面展示',36))
        self.assertEqual(set(DISPLAY_PLANS['complete']),{'turntable','exploded','showcase'})
        self.assertEqual(u.primary_template({'display_mode':'unified'}),'unified');self.assertEqual(u.primary_template({'display_mode':'complete'}),'showcase')
    def test_single_public_control(self):
        html=(SOURCE/'upload_web/index.html').read_text('utf-8')
        self.assertEqual(html.count('name="display-mode"'),1);self.assertIn('value="unified"',html)
    def test_profile_and_worker_gates(self):
        self.assertTrue(35<=SPECS['unified'][1]<=60);self.assertEqual(v.PROFILES['1080'],(1920,1080))
        with self.assertRaises(v.Blocked): v.run_job(Path('.'),{'template':'unified'},'720','abc',local_upload=True)
        with self.assertRaises(v.Blocked): v.run_job(Path('.'),{'template':'unified'},'1080','abc',local_upload=True)
    def test_b2_pin_rejects_any_other_binary(self):
        with tempfile.TemporaryDirectory() as t:
            f=Path(t)/'other.glb';f.write_bytes(b'glTF-invalid')
            with self.assertRaises(AssertionError):geometry(f)
    def test_new_budget_is_not_measured_600_frame_bank(self):
        from resource_autonomy12 import Features
        f=native_features(Path('.'),'upload-9a36bc5066307bb3','video',template='unified',tmp_verified=True)
        self.assertEqual(f,Features("VIDEO"))
    def test_public_film_never_falls_back_to_older_type(self):
        class Result:
            def describe(self,job,*,only):
                self.key=only
                return {'variants':[{'status':'QUEUED','video_url':None}]}
        r=Result();self.assertEqual(u.current_video({'id':'upload-9a36bc5066307bb3','display_mode':'unified','viewer':'PASS','video':'QUEUED'},r),('QUEUED',None));self.assertEqual(r.key,'unified')
if __name__=='__main__':unittest.main()
