"""Small Windows worker-boundary tests; no CAD/render processes and no production paths."""
from pathlib import Path
import ctypes
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SLOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SLOT/"src"), str(SLOT.parent/"tools/orchestrator")]
import limits
import process_limits as pl


class ProofKernel:
    def __init__(self, queried=True, active=0):
        self.queried, self.active = queried, active
        self.closed = 0

    def __getattr__(self, key):
        return lambda *args: 1

    def QueryInformationJobObject(self, _job, info, dest, _len, _):
        if info == 1:
            if self.queried:
                ctypes.cast(dest, ctypes.POINTER(limits.Accounting)).contents.active = self.active
            return self.queried
        return True

    def CloseHandle(self, _):
        self.closed += 1


class WorkerProof(unittest.TestCase):
    def check_run(self, *, queried=True, count=0, tracked=True):
        k = ProofKernel(queried, count)
        start, settle = Mock(), Mock()
        p = Mock()
        p.poll.return_value = 0
        p.returncode = 0
        p._handle = 8
        m = []
        with tempfile.TemporaryDirectory() as out:
            root = Path(out)
            with patch.object(limits, "kernel", k), patch.object(limits.ntdll, "NtResumeProcess", return_value=0), \
                 patch.object(limits.subprocess, "Popen", return_value=p), patch.object(limits.time, "sleep"):
                cb = {"writer_started":start,"writer_settled":settle} if tracked else {}
                run = lambda: limits.run(["mock-only"], root, root/"log", lambda:False, m, **cb)
                if tracked and (not queried or count):
                    with self.assertRaisesRegex(RuntimeError, "lease remains charged"):
                        run()
                else:
                    run()
        self.assertEqual(k.closed,1)
        if tracked:
            start.assert_called_once()
            self.assertEqual(m[-1]["writer_tree_exit_verified"],bool(queried and not count))
            self.assertEqual(settle.call_count,int(queried and not count))
        else:
            self.assertNotIn("writer_tree_exit_verified",m[-1])

    def test_verified_zero_retires(self):
        self.check_run()

    def test_query_error_or_live_descendant_retains(self):
        self.check_run(queried=False)
        self.check_run(count=1)

    def test_legacy_metrics_shape_remains_unchanged(self):
        self.check_run(queried=False, tracked=False)


class PressureBoundaries(unittest.TestCase):
    def test_running_video_ignores_global_pressure_preserves_private_quota(self):
        active = Mock()
        quota = Mock(limit=1024)
        cfg={"quota_poll_seconds":1}
        work=Path("synthetic-test-work")
        target=work/"jobs"/"synthetic-test-attempt"
        sequence=[]
        def run(_cmd,_folder,_log,cancel,metrics,**kwargs):
            sequence.append("running")
            self.assertFalse(cancel())  # host has now changed; no host query is permitted in this callback.
            self.assertIn("writer_started",kwargs)
            metrics.append({})
        with patch.object(pl,"policy",return_value=cfg), patch.object(pl,"owned_quota",return_value=quota), \
             patch.object(pl,"require_worker_start",return_value=active), \
             patch.object(pl,"check_stage_boundary",side_effect=lambda *a:sequence.append("start boundary")), \
             patch.object(pl,"guard_local") as local, patch.object(pl,"guard_volume",side_effect=AssertionError("legacy guard called")), \
             patch.object(pl.limits,"run",side_effect=run):
            pl.run_video([],target,target/"log",lambda:False,[],work=work,target=target,timeout=3)
        self.assertEqual(sequence,["start boundary","running"])
        self.assertGreaterEqual(local.call_count,3)
        self.assertGreaterEqual(quota.check.call_count,4)


class DirectEntrypoints(unittest.TestCase):
    def test_profile_blocks_three_official_writers_before_state(self):
        import json
        import cad_batch
        import video_job
        import video_queue
        from production_gate_adapter import PROFILE, PROFILE_FILE, WorkerGateRequired
        with tempfile.TemporaryDirectory() as tmp:
            slot=Path(tmp)
            work=slot/"work/A"
            work.mkdir(parents=True)
            (work/PROFILE_FILE).write_text(json.dumps(PROFILE),encoding="utf8")
            source=slot/"fixture.step"
            source.write_bytes(b"only used to resolve path, never parsed")
            target=work/"cad"/"upload-aaaaaaaaaaaaaaaa"
            with patch.object(cad_batch,"ROOT",slot), self.assertRaises(WorkerGateRequired):
                cad_batch.convert(source,target)
            self.assertFalse(target.exists())
            with patch.object(video_job,"WORK",work):
                with self.assertRaises(WorkerGateRequired):
                    with video_job.render_lock():
                        self.fail("unexpected lease")
                with self.assertRaises(WorkerGateRequired):
                    video_job.run_job(target,{},"720","q-test")
            self.assertFalse((work/"queue.lock").exists())
            self.assertFalse((work/"jobs").exists())
            with patch.object(video_queue,"WORK",work), patch.object(video_queue,"QUEUE",work/"queue"):
                with self.assertRaises(WorkerGateRequired):
                    video_queue.run_once()
            self.assertFalse((work/"queue").exists())

    def test_cad_active_samples_only_local_quota_and_persists_deferred_diagnostic(self):
        import json
        import cad_batch
        from production_gate_adapter import StagePressureHold
        cfg={"quota_poll_seconds": 1}
        quota=Mock(limit=2048,peak=0)
        quota.evidence.return_value={}
        visits=[]
        def boundary(*_args):
            visits.append("boundary")
            if visits.count("boundary")==3:
                raise StagePressureHold("test: wait for capacity")
        def external(_cmd,_folder,_log,cancel,metrics,**kwargs):
            visits.append("external")
            self.assertFalse(cancel())
            self.assertIn("writer_started",kwargs)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            stage=root/"work/A/cad/upload-aaaaaaaaaaaaaaaa"
            source=root/"fixture.step"
            source.write_bytes(b"used only to exercise local stage boundaries")
            active=Mock()
            # First stage can finish; pressure stops the next stage without relabeling the completed stage.
            with patch.object(cad_batch,"ROOT",root), patch.object(cad_batch,"require_worker_start",return_value=active), patch.object(cad_batch,"policy",return_value=cfg), patch.object(cad_batch,"owned_quota",return_value=quota), patch.object(cad_batch,"check_stage_boundary",side_effect=boundary), patch.object(cad_batch,"guard_local") as local, patch.object(cad_batch.shutil,"disk_usage",side_effect=AssertionError("active CAD checked legacy host volume")), patch.object(cad_batch,"run",side_effect=external):
                with self.assertRaises(StagePressureHold):
                    cad_batch.convert(source,stage)
            r=json.loads((stage/"state.json").read_text("utf8"))
            self.assertEqual(r["status"],"DEFERRED")
            self.assertEqual(r["stages"]["receive"]["status"],"PASS")
            self.assertEqual(r["stages"]["audit"]["status"],"DEFERRED")
            self.assertEqual(visits.count("external"),1)
            self.assertGreaterEqual(local.call_count,4)

    def test_next_stage_hold_is_before_child_start(self):
        from production_gate_adapter import StagePressureHold
        cfg={"quota_poll_seconds":1}
        quota=Mock(limit=1024)
        work=Path("synthetic-test-work")
        with patch.object(pl,"policy",return_value=cfg), patch.object(pl,"owned_quota",return_value=quota), patch.object(pl,"require_worker_start",return_value=Mock()), patch.object(pl,"guard_local"), patch.object(pl,"check_stage_boundary",side_effect=StagePressureHold("paused")), patch.object(pl.limits,"run") as run:
            with self.assertRaises(StagePressureHold):
                pl.run_video([],work,work/"log",lambda:False,[],work=work,target=work/"attempt",timeout=3)
        run.assert_not_called()


if __name__=="__main__":
    unittest.main()
