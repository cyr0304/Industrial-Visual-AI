from pathlib import Path
from unittest.mock import patch
import queue
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT.parent / "tools/orchestrator")]
import limits
from config import digest, load, save
from process_limits import VIDEO_STAGE_CAP, run_video, video_cpu_policy
from upload_variants import Variants

JOB = "upload-6e02a0485c15842c"
TEMPLATE = "showcase"
SOURCE = "a" * 64

class DurableAttempts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.data = self.work / "upload" / JOB
        self.data.mkdir(parents=True)
        self.cad = self.work / "cad" / JOB
        self.cad.mkdir(parents=True)
        self.jobs = self.work / "jobs"
        self.jobs.mkdir()
        save(self.data / "receipt.json", dict(id=JOB, input_sha256=SOURCE, local_processing=True,
                                              viewer="PASS", display_mode="standard", done=True))
        save(self.cad / "scene.json", {"input_sha256": SOURCE, "nodes": [
             {"id": "solid", "solid_id": "s", "mesh_id": "m", "glb_mesh_index": 0}]})
        save(self.cad / "qa.json", {"status": "PASS"})
        paths = {"manifest": "scene.json", "glb_qa": "qa.json", "blend": "model.blend", "glb": "final.glb"}
        (self.cad / "model.blend").write_bytes(b"isolated-state")
        (self.cad / "final.glb").write_bytes(b"isolated-cohort")
        self.artifacts = {n: dict(path=p, sha256=digest(self.cad / p)) for n, p in paths.items()}
        save(self.cad / "state.json", dict(status="PASS", artifacts=self.artifacts, input_sha256=SOURCE))
        self.queue = queue.Queue(maxsize=1)
        self.v = self.worker(self.queue)

    def worker(self, q=None, render=None):
        return Variants(self.work, q or queue.Queue(), render or (lambda *_: {"status": "FAIL"}))

    def enqueue(self):
        snapshot, status = self.v.submit(JOB, TEMPLATE)
        self.assertEqual(status, 202)
        self.assertEqual(next(x for x in snapshot["variants"] if x["template"] == TEMPLATE)["status"], "QUEUED")
        return self.queue.get_nowait()

    def state(self, item, *, publish_pending=False, final=False, partial=False, status="RUNNING"):
        dest = self.jobs / item.attempt
        dest.mkdir(exist_ok=True)
        st = dict(job=item.attempt, status=status, publish_pending=publish_pending,
                  stages={"render-1": dict(status="PASS"), "render-2": dict(status="RUNNING")})
        if final or partial:
            # The upload layer is testing integrity/binding, not codec decode.
            # A separately run render supplies the trusted full-decode receipt.
            clip = dest / ("final.mp4" if final else "review.part.mp4")
            clip.write_bytes(b"test payload for binding")
            keys = ("scene_manifest_sha256", "glb_qa_sha256", "blend_sha256", "glb_sha256")
            cfg = dict(product_id=JOB, template=TEMPLATE, input_sha256=SOURCE, **{
                k: self.artifacts[t]["sha256"] for k, t in zip(keys, self.artifacts)})
            st.update(config=cfg, media_qa={"status": "PASS", "full_decode": True, "video_sha256": digest(clip)},
                      candidate=clip.name)
        save(dest / "state.json", st)
        return dest

    def test_manual_queued_survives_as_retryable_after_restart(self):
        old = self.enqueue()
        v = self.worker()
        self.assertEqual(v.recover_interrupted()[0]["recovery"], "never_started")
        self.assertEqual(v.recover_interrupted(), [])
        self.assertEqual(load(v.record_path(JOB,TEMPLATE))["status"], "FAIL")
        self.assertEqual(v.submit(JOB, TEMPLATE)[1], 202)
        new = v.jobs.get_nowait()
        self.assertNotEqual(old.attempt, new.attempt)
        self.assertEqual(load(self.data / "video-variants" / "attempts" / (old.attempt + ".json"))["status"], "FAIL")

    def test_manual_running_terminalizes_old_job_and_preserves_old_files(self):
        old = self.enqueue()
        d = self.state(old)
        (d / "batch.png").write_bytes(b"unpublished old work")
        p = self.v.record_path(JOB,TEMPLATE)
        save(p, {**load(p), "status": "RUNNING"})
        v = self.worker()
        self.assertEqual(v.recover_interrupted()[0]["recovery"], "interrupted")
        self.assertEqual(load(d/"state.json")["stages"]["render-2"]["status"], "FAIL")
        self.assertEqual(load(d/"state.json")["stages"]["render-1"]["status"], "PASS")
        self.assertEqual(v.submit(JOB, TEMPLATE)[1], 202)
        self.assertEqual((d / "batch.png").read_bytes(), b"unpublished old work")

    def test_rename_then_crash_recovers_verified_media_without_retry(self):
        old = self.enqueue()
        d = self.state(old, publish_pending=True, final=True)
        v = self.worker()
        self.assertEqual(v.recover_interrupted()[0]["status"], "PASS")
        self.assertEqual(load(d/"state.json")["status"], "PASS")
        self.assertEqual(v.video(JOB, TEMPLATE), d / "final.mp4")
        self.assertEqual(v.submit(JOB, TEMPLATE)[1], 200)
        self.assertTrue(v.jobs.empty())

    def test_valid_historical_pass_is_not_modified_on_restart(self):
        old = self.enqueue()
        d = self.state(old, final=True, status="PASS")
        p = self.v.record_path(JOB, TEMPLATE)
        save(p, {**load(p), "status": "PASS"})
        previous = (d.joinpath("state.json").read_bytes(), (d/"final.mp4").read_bytes(), p.read_bytes())
        v = self.worker()
        self.assertEqual(v.recover_interrupted(), [])
        self.assertEqual((d.joinpath("state.json").read_bytes(), (d/"final.mp4").read_bytes(), p.read_bytes()), previous)

    def test_part_and_changed_sha_never_recover_as_pass(self):
        old = self.enqueue()
        d = self.state(old, publish_pending=True, partial=True)
        v = self.worker()
        self.assertEqual(v.recover_interrupted()[0]["status"], "FAIL")
        self.assertTrue((d / "review.part.mp4").is_file())
        v.submit(JOB, TEMPLATE)
        d2 = self.state(v.jobs.get_nowait(), publish_pending=True, final=True)
        (d2 / "final.mp4").write_bytes(b"truncated")
        restart = self.worker()
        self.assertEqual(restart.recover_interrupted()[0]["status"], "FAIL")
        self.assertIsNone(restart.video(JOB, TEMPLATE))

    def test_auto_restart_uses_bounded_attempts_even_when_recovery_interrupted(self):
        p = self.data / "receipt.json"
        save(p, {**load(p), "done": False})
        first = self.v.next_automatic(JOB)
        d = self.state(first)
        # Simulate restart dying between terminal job save and terminal variant save.
        st = load(d / "state.json")
        save(d / "state.json", {**st, "status": "FAIL", "reason": "controller_interrupted"})
        v = self.worker()
        row, = v.recover_interrupted()
        self.assertEqual(row["status"], "FAIL")
        self.assertTrue(row["retry_automatic"])
        second = v.next_automatic(JOB)
        self.assertNotEqual(first.attempt, second.attempt)
        v2 = self.worker()
        self.assertFalse(v2.recover_interrupted()[0]["retry_automatic"])
        self.assertIsNone(v2.next_automatic(JOB))
        self.assertEqual(load(v2.record_path(JOB,TEMPLATE))["automatic_count"], 2)

    def test_archive_and_return_new_status_on_python_failure(self):
        old = self.enqueue()
        self.v.render = lambda *_: 1/0
        self.assertEqual(self.v.process(old), "FAIL")
        self.assertEqual(load(self.v.record_path(JOB,TEMPLATE))["status"], "FAIL")
        self.assertEqual(self.v.recover_interrupted(), [])
        self.assertEqual(self.v.submit(JOB,TEMPLATE)[1], 202)

    def test_queue_full_does_not_create_ghost(self):
        self.queue.put("dummy")
        self.assertEqual(self.v.submit(JOB,TEMPLATE)[1], 503)
        self.assertFalse(self.v.record_path(JOB,TEMPLATE).exists())

class Limits(unittest.TestCase):
    def test_shared_stage_threshold_not_mutated(self):
        with patch("process_limits.guard_volume"), patch("process_limits.os.cpu_count", return_value=28), patch("limits.run") as run:
            before = limits.MAX_STAGE
            metrics = []
            run_video(["ffmpeg"], Path("folder"), Path("log"), lambda: False, metrics,
                      work=Path("work"), target=Path("target"), timeout=20, cpu_budget=6)
            self.assertEqual(limits.MAX_STAGE, before)
            self.assertEqual(run.call_args.kwargs, dict(timeout=20,max_stage_bytes=VIDEO_STAGE_CAP,
                                                        cpu_rate=2142,below_normal=True))
            self.assertIs(run.call_args.args[-1], metrics)

    def test_video_cpu_headroom_on_small_and_large_hosts(self):
        for cpus, budget, threads, cap in [(28,8,8,2857),(28,2,2,714),(4,8,3,7500),(2,8,1,5000),(1,8,1,None)]:
            self.assertEqual(video_cpu_policy(cpus,budget), (threads,cap))

if __name__ == "__main__":
    unittest.main()