"""Never publish a partial assembly even if all mesh checks are green."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from cad_batch import compatibility_disposition

class TestPublication(unittest.TestCase):
    def test_missing_partial_proof_blocks_even_green_mesh(self):
        with self.assertRaises(ValueError):
            compatibility_disposition({"assembly_status":"PARTIAL"}, {}, {"status":"PASS"})

    def test_coherent_partial_artifact_remains_private(self):
        status=compatibility_disposition({"assembly_status":"PARTIAL"},
            {"legacy_assembly_compatibility":{"assembly_status":"PARTIAL","publish_authorized":False}},
            {"status":"PASS","assembly_compatibility":"PARTIAL","publish_authorized":False})
        self.assertEqual(status["status"],"BLOCKED")
        self.assertIs(status["publish_authorized"],False)

    def test_normal_verified_assembly_stays_publishable(self):
        self.assertEqual(compatibility_disposition({"assembly_status":"PASS"},{},{"status":"PASS"}),{"status":"PASS"})


    def test_explicit_glb_veto_never_looks_like_ordinary_pass(self):
        with self.assertRaises(ValueError):
            compatibility_disposition({"assembly_status":"PASS"},{},
                                      {"status":"PASS","publish_authorized":False})
