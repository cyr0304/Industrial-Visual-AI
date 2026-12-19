import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cad-parser"))
from occt_reader import inspect

FIX = Path(os.getenv("IVA_STEP_FIXTURES", "X:/IVA-SAMPLE-STEP/fixtures"))

class D1Test(unittest.TestCase):
    @unittest.skipUnless((FIX / "SW-RH5_Assembly.step").is_file(), "set IVA_STEP_FIXTURES")
    def test_hand_rejected_before_export_with_distinct_root_causes(self):
        audit, _, _ = inspect(FIX / "SW-RH5_Assembly.step", [])
        self.assertEqual(audit["geometry_status"], "FAIL")
        self.assertIsNone(audit["root_geometry"][0]["bounds"])
        issues = audit["geometry_issues"]
        located = [i for i in issues if i["scope"] == "instance" and i["code"] == "INVALID_BOUNDS"]
        self.assertEqual(len(located), 5)
        self.assertEqual(len({i["instance_path"] for i in located}), 5)
        self.assertEqual(len({i["definition_xde_label"] for i in located}), 1)
        self.assertTrue(all(i["source_occurrence_step"] for i in located))
        shells = [i for i in issues if i["code"] == "UNSUPPORTED_OPEN_SHELL"]
        self.assertEqual(len(shells), 1)
        self.assertIn("#24019", shells[0]["source_open_shells"])
        self.assertEqual(shells[0]["source_occurrence_step"], "#29170")
        self.assertNotIn(shells[0]["instance_path"], {i["instance_path"] for i in located})
        mixed = [i for i in issues if i["code"] == "UNSUPPORTED_MIXED_SHELL"]
        self.assertEqual({i["instance_path"] for i in mixed}, {i["instance_path"] for i in located})
        self.assertTrue(all(i["open_shell_count"] == 2 for i in mixed))
        json.dumps(audit, allow_nan=False)

    def test_real_kernel_bounded_and_unbounded_planes(self):
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
        from OCP.gp import gp_Pln
        from bbox_guard import InvalidBounds
        from occt_reader import bounds
        with self.assertRaises(InvalidBounds):
            bounds(BRepBuilderAPI_MakeFace(gp_Pln()).Face())
        box = bounds(BRepBuilderAPI_MakeFace(gp_Pln(), -3, 3, -5, 5).Face())
        self.assertEqual(box["size"], [6, 10, 0])

    def test_void_open_sentinel_inverted_and_nonfinite_boxes(self):
        from bbox_guard import checked_box, InvalidBounds
        class Pt:
            def __init__(self, xyz): self.xyz = xyz
            def Coord(self): return self.xyz
        class Box:
            def __init__(self, lo, hi, flag=""): self.lo, self.hi, self.flag = lo, hi, flag
            def IsVoid(self): return self.flag == "void"
            def IsWhole(self): return self.flag == "whole"
            def IsOpen(self): return self.flag == "open"
            def CornerMin(self): return Pt(self.lo)
            def CornerMax(self): return Pt(self.hi)
        for hi, flag in [(float("nan"),""), (float("inf"),""), (1e100,""), (-2,""), (1,"open"), (1,"whole"), (1,"void")]:
            with self.subTest(hi=hi,flag=flag), self.assertRaises(InvalidBounds):
                checked_box(Box((0,0,0), (hi,1,1), flag))
        self.assertEqual(checked_box(Box((0,0,-5), (0,5,4)))["size"], [0,5,9])
        self.assertEqual(checked_box(Box((0,0,0), (1e8,1,1)))["size"][0], 1e8)

if __name__ == "__main__":
    unittest.main()
