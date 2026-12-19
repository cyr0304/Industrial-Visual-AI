"""Geometry/source-QA checks using untouched, hash-pinned input fixtures."""
import hashlib
import os
from pathlib import Path
import sys
import unittest

PHASE = Path(__file__).resolve().parents[2]
PIPE = PHASE / "outputs/phase3-1-r1/tools/cad-pipeline"
sys.path[:0] = [str(PIPE), str(PHASE / "cad-parser")]
from cad_reader import extract
from input_manager import inspect_file
from source_qa import source_qa

class TestCompatibilityOriginals(unittest.TestCase):
    def fixture(self, name, sha):
        fixture_dir = os.getenv("IVA_CAD_COMPAT_ORIGINALS")
        if not fixture_dir:
            self.skipTest("Set IVA_CAD_COMPAT_ORIGINALS to the original test files")
        p = Path(fixture_dir) / name
        data = p.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(),sha)
        info = inspect_file(p,data)
        record = {"reference_baseline":False,"input_id":"compat_fixture","sha256":sha,"file_name":name}
        manifest, mesh = extract(p,data,info,record,{"linear_mm":0.12,"angular_rad":0.25},{})
        checks=source_qa(p,data,manifest,None,None,mesh)
        self.assertTrue(checks and all(x["status"]=="PASS" for x in checks.values()),checks)
        return manifest

    def test_nist_reference_edges_do_not_become_solid_or_change_part_bounds(self):
        m=self.fixture("nist_ctc_01_asme1_rd.stp","707d5816b1a8d31b02e2518fff2f6f70a6f8636963a23a30034ffee06069cbb9")
        self.assertEqual(sum(bool(n["mesh_id"]) for n in m["nodes"]),1)
        self.assertEqual([round(x) for x in m["cad_bounds_mm"]["size"]],[800,450,150])
        self.assertEqual([round(x) for x in m["source_overall_bounds_mm"]["size"]],[1170,650,150])
        ref,=m["reference_geometry"]
        self.assertEqual(ref["edge_count"],78)
        self.assertEqual(ref["sources"][0]["curve_set"]["step_entity"],"#95")
        self.assertFalse(next(n for n in m["nodes"] if n["id"]==ref["node_id"])["mesh_id"])

    def test_moon_has_verified_placements_without_claiming_ambiguous_nauo_ids(self):
        m=self.fixture("moon_buggy_asm.stp","20a2084d5401362898d8ae9e018521d3cde58cfa1e17af080acae962185227bc")
        p=m["legacy_assembly_compatibility"]
        self.assertEqual((p["mapped_definitions"],p["world_solid_count"],p["ambiguous_nauo_count"]),(23,19,4))
        self.assertEqual(p["assembly_status"],"PARTIAL")
        self.assertFalse(p["publish_authorized"])
        self.assertLessEqual(p["max_world_bounds_error_mm"],1e-5)
        self.assertLessEqual(p["max_world_matrix_error"],1e-8)
        self.assertTrue(all(n["source_occurrence"] is None for n in m["nodes"]))
        self.assertEqual(sum(bool(n["mesh_id"]) for n in m["nodes"]),19)