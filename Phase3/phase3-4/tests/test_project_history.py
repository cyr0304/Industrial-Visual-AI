"""Queue status is independent of list visibility and cannot infer a release."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from project_history import History, classify

JOB="upload-9a36bc5066307bb3"

class TestQueueHistory(unittest.TestCase):
    def test_classifier_respects_both_lanes(self):
        for viewer,video,url,active,cad,bucket,state in [
            ("PASS","PASS","/published",False,{},"success","PASS"),
            ("PASS","PASS",None,False,{},"archive","INCOMPLETE"),
            ("PASS","FAIL",None,False,{},"archive","FAIL"),
            ("REJECTED","BLOCKED",None,False,{},"archive","REJECTED"),
            ("CANCELLED","BLOCKED",None,False,{},"archive","CANCELLED"),
            ("QUEUED","QUEUED",None,True,{},"active","QUEUED"),
            ("RUNNING","QUEUED",None,True,{},"active","RUNNING"),
            ("RETRYING","FAIL",None,True,{},"active","RETRYING"),
            ("PASS","PASS","/published",False,{"assembly_compatibility":"PARTIAL"},"archive","PARTIAL"),
            ("PASS","PASS","/published",False,{"publish_authorized":False},"archive","BLOCKED"),
        ]:
            with self.subTest(viewer=viewer,video=video,cad=cad):
                self.assertEqual(classify(dict(viewer=viewer,video=video,video_url=url,cad=cad),active=active)[:2],(bucket,state))
        self.assertEqual(classify(dict(viewer="PASS",video="IDLE"),cad_only=True)[0],"success")

    def test_visibility_preserves_original_file_and_invalidates_old_confirmation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); evidence=root/"original.step"; evidence.write_bytes(b"unaltered")
            h=History(root)
            self.assertEqual(h.states(),{})
            self.assertFalse(h.preview(JOB)["eligible"])
            self.assertFalse(h.db.exists())
            h.visibility(JOB,"remove")
            self.assertEqual(History(root).states()[JOB],"REMOVED")
            h.previews["old"]=(JOB,"abc",1e20)
            h.visibility(JOB,"restore")
            self.assertEqual(History(root).states()[JOB],"NORMAL")
            self.assertNotIn("old",h.previews)
            with self.assertRaises(ValueError):h.purge(JOB,"old")
            self.assertEqual(evidence.read_bytes(),b"unaltered")

    @unittest.skipUnless(sys.platform=="win32","Windows production path guard")
    def test_fixture_cannot_bind_production(self):
        with self.assertRaises(ValueError):
            History(r"X:\IVA_EXAMPLE_DATA\Production\anything",isolated=True)
