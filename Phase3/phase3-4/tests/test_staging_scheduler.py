import hashlib
import json
from pathlib import Path
from queue import Queue
import sys
from tempfile import TemporaryDirectory
from threading import Event, RLock, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import upload_server as server
from upload_variants import Variant
from worker_scheduler import Journal, controller_lock


DATA = b"ISO-10303-21;\nEND-ISO-10303-21;\n"
HASH = hashlib.sha256(DATA).hexdigest()


def until(predicate, seconds=5):
    end = monotonic() + seconds
    while monotonic() < end:
        if v := predicate():
            return v
        sleep(.01)
    raise AssertionError("Queue did not reach the expected condition")


class FakeVariants:
    def __init__(self):
        self.jobs = Queue(maxsize=8)
        self.lock = RLock()
        self.records = {}
        self.started = Event()
        self.release = Event()
        self.recovered = 0

    def recover_interrupted(self):
        self.recovered += 1
        return []

    def next_automatic(self, job):
        if job not in self.records:
            self.records[job] = "RUNNING"
            return Variant(job, "showcase", job+"-showcase-000000000001")
        return None

    def describe(self, job):
        return {"variants": [{"template": "showcase", "status": self.records.get(job, "QUEUED")}]}

    def process(self, item):
        self.started.set()
        self.release.wait(15)
        self.records[item.job] = "PASS"
        return "PASS"


class StagingSchedulerTests(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.work = Path(t.name)
        self.upload = self.work / "upload"
        self.upload.mkdir()
        # Existing scheduler isolation tests mock both volume and machine admission.
        # Independent pressure tests exercise the real Monitor and scheduler under all states.
        from resource_guard import Monitor, GIB
        def healthy_monitor(work, emit=None):
            return Monitor(work, probe=lambda _: dict(memory_free=8*GIB, memory_total=16*GIB,
                                  disk_free=80*GIB, disk_total=100*GIB), emit=emit)
        p = patch.multiple(server, WORK=self.work, UPLOAD=self.upload, guard_volume=lambda *a: None,
                           Monitor=healthy_monitor)
        p.start()
        self.addCleanup(p.stop)
        self.variants = FakeVariants()
        self.scheduler = server.UploadScheduler(self.variants)
        self.scheduler.recover()

    def submit(self):
        return self.scheduler.submit("f.step", DATA, HASH, "standard")

    def state(self, job):
        return server.load(server.receipt(job))

    def events(self):
        path = self.work / "queue-events.jsonl"
        return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]

    def run_lanes(self):
        lanes = [Thread(target=self.scheduler.cad_loop, name="test-cad"),
                 Thread(target=self.scheduler.video_loop, name="test-video")]
        for t in lanes:
            t.start()
        def cleanup():
            self.scheduler.stop.set()
            self.scheduler.wake_video.set()
            self.variants.release.set()
            for t in lanes:
                t.join(3)
                self.assertFalse(t.is_alive())
        self.addCleanup(cleanup)

    def test_blocking_film_lane_does_not_delay_cad_or_charge_its_admission(self):
        converter = lambda *a, **kw: {"status": "PASS"}
        p = patch.object(server, "convert", converter)
        p.start()
        self.addCleanup(p.stop)
        self.run_lanes()
        first = self.submit()
        self.assertTrue(self.variants.started.wait(3))
        # The video still owns the render after CAD has released its admission.
        # A separate receipt patch during rendering must survive the film's final commit.
        with self.scheduler.lock:
            first_receipt = self.state(first)
            server.update(first, first_receipt, independent_marker="retain")
            admitted = [self.submit() for _ in range(self.scheduler.MAX_CAD_PENDING)]
            self.assertTrue(all(admitted))
            self.assertIsNone(self.submit())  # only actual CAD slots exhausted
        next_job = admitted[-1]
        until(lambda: self.state(next_job)["viewer"] == "PASS")
        self.assertFalse(self.state(next_job)["done"])
        self.assertIsNotNone(self.submit())
        self.variants.release.set()
        until(lambda: self.state(first)["done"])
        self.assertEqual(self.state(first)["independent_marker"], "retain")
        events = self.events()
        movie_start = next(x for x in events if x["lane"] == "video" and x["event"] == "start")
        cad_finish = next(x for x in events if x["lane"] == "cad" and x["event"] == "finish" and x["job"] == next_job)
        movie_finish = next(x for x in events if x["lane"] == "video" and x["event"] == "finish")
        self.assertLess(movie_start["monotonic_ns"], cad_finish["monotonic_ns"])
        self.assertLess(cad_finish["monotonic_ns"], movie_finish["monotonic_ns"])
        self.assertNotEqual(movie_start["thread_id"], cad_finish["thread_id"])
        self.assertEqual(movie_start["boot_id"], cad_finish["boot_id"])

    def test_restart_budget_manual_retry_and_input_identity(self):
        job = self.submit()
        initial = self.state(job)
        server.update(job, initial, viewer="RUNNING", cad_attempt=2, cad_cycle_starts=2)
        self.scheduler = server.UploadScheduler(self.variants, cad_only=True)
        self.scheduler.recover()
        self.assertEqual(self.state(job)["viewer"], "QUEUED")
        with patch.object(server, "convert", side_effect=AssertionError("must not convert")):
            self.scheduler.process_cad(job)
        self.assertEqual(self.state(job)["viewer"], "FAIL")
        self.assertEqual(self.state(job)["cad_attempt"], 2)
        source = server.receipt(job).parent / initial["name"]
        source.write_bytes(b"corrupted")
        with self.assertRaises(ValueError):
            self.scheduler.retry(job)
        source.write_bytes(DATA)
        self.assertEqual(self.scheduler.retry(job)[1], 202)
        self.assertEqual(self.scheduler.retry(job)[1], 409)
        with patch.object(server, "convert", return_value={"status":"BLOCKED", "stages":{}}):
            self.scheduler.process_cad(job)
        self.assertEqual(self.state(job)["viewer"], "BLOCKED")
        self.assertEqual(self.state(job)["cad_attempt"], 3)
        self.assertEqual(self.scheduler.retry(job)[1], 409)

    def test_recover_preserves_partial_and_writes_fresh_attempt(self):
        job = self.submit()
        server.update(job, self.state(job), viewer="RUNNING", cad_attempt=1, cad_cycle_starts=1)
        cad = self.work / "cad" / job
        cad.mkdir(parents=True)
        (cad / "partial.marker").write_text("old")
        self.scheduler = server.UploadScheduler(self.variants, cad_only=True)
        self.scheduler.recover()
        def convert(input, target, **_):
            self.assertFalse(target.exists())
            self.assertEqual(hashlib.sha256(input.read_bytes()).hexdigest(), HASH)
            return {"status":"PASS"}
        with patch.object(server, "convert", convert):
            self.scheduler.process_cad(job)
        self.assertEqual(self.state(job)["viewer"], "PASS")
        self.assertEqual(self.state(job)["cad_attempt"], 2)
        self.assertEqual(self.scheduler.retry(job)[1], 409)
        archives = list(cad.parent.glob(job+"-incomplete-*/partial.marker"))
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0].read_text(), "old")
        self.assertFalse(self.state(job)["done"], "CAD-only service must not clear the film plan")

    def test_completed_cad_adoption_requires_every_artifact_and_stage(self):
        job = self.submit()
        cad = self.work / "cad" / job
        cad.mkdir(parents=True)
        artifacts = {}
        for name in ("manifest", "blend", "glb", "glb_qa", "reopen", "source_qa"):
            filename = name + ".json"
            f = cad / filename
            f.write_text('{"status":"PASS"}', encoding="utf-8")
            artifacts[name] = {"path": filename, "sha256": hashlib.sha256(f.read_bytes()).hexdigest()}
        result = {"status": "PASS", "input_sha256": HASH, "artifacts": artifacts,
                  "stages": {name: {"status": "PASS"} for name in server.CAD_STAGE_LABELS}}
        server.save_retry(cad / "state.json", result)
        self.assertTrue(server.completed_cad(cad, self.state(job)))
        # A mirrored/partially recovered state must not outrank the explicit
        # no-publication decision from GLB QA even if hashes match.
        veto = cad / artifacts["glb_qa"]["path"]
        previous = veto.read_bytes()
        veto.write_text('{"status":"PASS","publish_authorized":false}', encoding="utf-8")
        artifacts["glb_qa"]["sha256"] = hashlib.sha256(veto.read_bytes()).hexdigest()
        server.save_retry(cad / "state.json", result)
        self.assertFalse(server.completed_cad(cad, self.state(job)))
        veto.write_bytes(previous)
        artifacts["glb_qa"]["sha256"] = hashlib.sha256(previous).hexdigest()
        server.save_retry(cad / "state.json", result)
        f = cad / artifacts["reopen"]["path"]
        pristine = f.read_bytes()
        f.write_text("corrupted")
        self.assertFalse(server.completed_cad(cad, self.state(job)))
        f.write_bytes(pristine)
        server.update(job, self.state(job), viewer="RUNNING", cad_attempt=2, cad_cycle_starts=2)
        self.scheduler = server.UploadScheduler(self.variants, cad_only=True)
        self.scheduler.recover()
        with patch.object(server, "convert", side_effect=AssertionError("must not rebuild accepted GLB")):
            self.scheduler.process_cad(job)
        self.assertEqual(self.state(job)["viewer"], "PASS")
        self.assertEqual(self.state(job)["cad_attempt"], 2)
        self.assertEqual(list(cad.parent.glob(job+"-incomplete-*")), [])

    def test_controller_lock_exclusive_and_journal_torn_tail_isolated(self):
        with controller_lock(self.work):
            with self.assertRaises(RuntimeError):
                with controller_lock(self.work):
                    self.fail("controller directories must have exclusive ownership")
        with controller_lock(self.work):
            p = self.work / "torn.jsonl"
            p.write_bytes(b'{"torn":')
            Journal(p).write("cad", "start", job="upload-test", attempt=1, status="RUNNING")
            rows = p.read_text().splitlines()
            self.assertEqual(rows[0], '{"torn":')
            self.assertEqual(json.loads(rows[1])["status"], "RUNNING")


if __name__ == "__main__":
    unittest.main()
