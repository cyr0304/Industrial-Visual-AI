"""Process telemetry tests: no server, CAD, renderer, output files, or production tasks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import production_memory_telemetry as m


def metrics(birth=10):
    return {"created_filetime": birth, "private_bytes": 1024, "working_set_bytes": 2048,
            "peak_working_set_bytes": 4096, "peak_process_commit_bytes": 3072,
            "cpu_100ns": 52, "handle_count": 3}


class FakeNative:
    def __init__(self, rows, measurements):
        self.rows = [m._Row(*r) for r in rows]
        self.measurements = measurements
        self.asked = []

    def list_processes(self):
        return self.rows, 1000

    def metrics(self, pid):
        self.asked.append(pid)
        return self.measurements.get(pid)


class Shapes(unittest.TestCase):
    def test_nested_processes_and_privacy(self):
        root = os.getpid()
        native = FakeNative(
            [(root, 7, "secret-controller.exe"), (12, root, "PYTHON.EXE"), (13, 12, "FFMPEG.EXE"),
             (14, 12, "blender.exe"), (15, 14, "customer-secret.exe"), (18, 13, "ffprobe.exe"),
             (16, 7, "blender.exe"), (17, 16, "ffmpeg.exe")],
            {k: metrics(v) for k, v in [(root, 2), (12, 3), (13, 4), (14, 4), (15, 5), (18, 5)]})
        with patch.object(m, "_native", return_value=native), patch.object(m.os, "name", "nt"):
            snap = m.sample_process_memory({"cad": {"lease": "active"}, "video": {"lease": "token=secret"}})
        self.assertEqual(snap["service"]["pid"], root)
        self.assertEqual(snap["service"]["role"], "service")
        self.assertEqual(snap["memory_coverage"], "sampled")
        self.assertEqual({r["role"] for r in snap["descendants"]},
                         {"blender", "ffmpeg", "ffprobe", "python_or_ocp", "other_descendant"})
        self.assertNotIn(16, native.asked)
        self.assertNotIn(17, native.asked)
        self.assertNotIn("secret", json.dumps(snap))
        self.assertEqual(snap["lanes"]["cad"]["lease"], "ACTIVE")
        self.assertIsNone(snap["lanes"]["video"]["lease"])

    def test_exited_and_reused_nodes_do_not_anchor_children(self):
        f = FakeNative(
            [(100, 5, "python"), (101, 100, "blender.exe"), (102, 101, "ffmpeg.exe"),
             (103, 100, "python.exe"), (104, 103, "ffmpeg.exe"),
             (105, 100, "python.exe"), (106, 105, "blender.exe"),
             (107, 100, "python.exe"), (108, 107, "ffmpeg.exe")],
            {100: metrics(5), 101: None, 103: metrics(1001), 105: metrics(3), 107: metrics(11), 108: metrics(12)})
        records, missing, cut = m._collect(f, 100)
        self.assertEqual([r["pid"] for r in records], [100, 107, 108])
        self.assertEqual(missing, 3)
        self.assertFalse(cut)
        self.assertTrue({102, 104, 106}.isdisjoint(f.asked))

    def test_missing_counters_are_not_zero(self):
        root = os.getpid()
        f = FakeNative([(root, 30, "python.exe"), (11, root, "python.exe")],
                       {root: metrics(2), 11: dict(metrics(3), private_bytes=None, handle_count=None)})
        with patch.object(m, "_native", return_value=f), patch.object(m.os, "name", "nt"):
            snap = m.sample_process_memory()
        self.assertEqual(snap["memory_coverage"], "partial")
        self.assertEqual(snap["missing_observations"], 1)
        self.assertIsNone(snap["descendants"][0]["private_bytes"])

    def test_snapshot_error_and_platform_unavailable(self):
        with patch.object(m, "_native", side_effect=OSError("privileged path never exposed")), \
                patch.object(m.os, "name", "nt"):
            snap = m.sample_process_memory()
        self.assertEqual(snap["memory_coverage"], "unavailable")
        self.assertIsNone(snap["service"])
        self.assertNotIn("privileged path", json.dumps(snap))
        with patch.object(m.os, "name", "posix"):
            self.assertEqual(m.sample_process_memory()["unavailable_reason"], "windows_only")

    def test_descendant_reads_bounded(self):
        rows = [(100, 5, "python.exe")] + [(i, 100, "child.exe") for i in range(101, 201)]
        f = FakeNative(rows, {row[0]: metrics(i + 1) for i, row in enumerate(rows)})
        records, missing, cut = m._collect(f, 100)
        self.assertEqual(len(records), 1 + m._MAX_DESCENDANTS)
        self.assertEqual(missing, 0)
        self.assertTrue(cut)

    def test_lane_state_is_not_memory(self):
        exit_event = threading.Event()
        t = threading.Thread(target=exit_event.wait, daemon=True)
        t.start()
        try:
            states = m._lanes({"cad": {"thread": t, "lease": True}, "video": {"lease": "idle"}})
            self.assertEqual(states["cad"], {"thread_alive": True, "thread_native_id": t.native_id,
                                             "lease": True, "memory_scope": "shared_service_process"})
            self.assertIsNone(states["video"]["thread_alive"])
            self.assertEqual(states["video"]["lease"], "IDLE")
        finally:
            exit_event.set()
            t.join(2)


@unittest.skipUnless(os.name == "nt", "live process probe requires Windows")
class Live(unittest.TestCase):
    def test_live_worker_nested_python_and_exit(self):
        payload = ("import subprocess,sys; p=subprocess.Popen([sys.executable,'-B','-c',"
                   "'import time; time.sleep(1.5)']); print(p.pid,flush=True); p.wait()")
        with subprocess.Popen([sys.executable, "-B", "-c", payload], stdout=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW, text=True) as owned:
            grandchild = int(owned.stdout.readline())
            snap = m.sample_process_memory()
            self.assertEqual(snap["service"]["pid"], os.getpid())
            self.assertGreater(snap["service"]["private_bytes"], 0)
            self.assertGreater(snap["service"]["working_set_bytes"], 0)
            self.assertGreater(snap["service"]["peak_working_set_bytes"], 0)
            self.assertGreater(snap["service"]["handle_count"], 0)
            found = {r["pid"]: r for r in snap["descendants"]}
            self.assertIn(owned.pid, found)
            self.assertEqual(found[grandchild]["role"], "python_or_ocp")
            self.assertIn(found[grandchild]["ppid"], found)
            self.assertEqual(owned.wait(timeout=5), 0)
        after = m.sample_process_memory()
        old_identities = {(q["pid"], q["created_filetime"]) for q in snap["descendants"]}
        self.assertFalse(old_identities & {(q["pid"], q["created_filetime"]) for q in after["descendants"]})


if __name__ == "__main__":
    unittest.main(verbosity=2)
