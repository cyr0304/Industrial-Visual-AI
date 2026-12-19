"""Focused candidate checks; no CAD, rendering or asset deletion."""
import os
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))
from video_lifecycle12 import VideoFacts

ROOT = Path(r"X:\IVA-SAMPLE-VERIFY\candidate\Phase3\phase3-4\work\A")
JOB="upload-f12205a8f37a96a9"
CFG={"product_id":JOB,"template":"showcase"}

class VideoLifecycle12Test(unittest.TestCase):
    def test_default_off(self):
        with patch.dict(os.environ, {"IVA_VIDEO_FACTS12":"0"}):
            self.assertIsNone(VideoFacts.attach(ROOT, ROOT/"jobs"/"attempt", CFG, True))

    def test_candidate_does_not_authorize_other_work_roots(self):
        with patch.dict(os.environ, {"IVA_VIDEO_FACTS12":"1"}):
            with self.assertRaisesRegex(ValueError, "candidate-only"):
                VideoFacts.attach(ROOT.parent, ROOT/"jobs"/"attempt", CFG, True)

    def test_attempt_bound_to_job_template_and_nonce(self):
        with patch.dict(os.environ, {"IVA_VIDEO_FACTS12":"1"}):
            for attempt in [JOB,"upload-0000000000000000-showcase-17432ac6ac67",f"{JOB}-exploded-17432ac6ac67"]:
                with self.subTest(attempt=attempt), self.assertRaisesRegex(ValueError, "Job/Attempt"):
                    VideoFacts.attach(ROOT, ROOT/"jobs"/attempt, CFG, True)
            f=VideoFacts.attach(ROOT,ROOT/"jobs"/f"{JOB}-showcase-17432ac6ac67",CFG,True)
            self.assertEqual((f.job,f.scope), (JOB,"CANDIDATE_VIDEO"))

if __name__ == "__main__":
    unittest.main()
