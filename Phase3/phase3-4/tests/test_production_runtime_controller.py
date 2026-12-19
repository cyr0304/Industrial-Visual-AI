"""Actual scheduler with explicitly injected dual-volume samples. Never starts heavy tools."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event,Thread
from unittest.mock import patch
import json
import unittest

import test_staging_scheduler as base
import upload_server as server
from dual_disk_budget import Bytes,GIB,Lane,Sample
from production_gate_adapter import (HostSample,ProductionGate,WorkerGateRequired,
    active_stage_gate,production_profile_required,require_worker_start)
from resource_guard import AdmissionPaused

TEST_HOME=Path(__file__).resolve().parents[4]/"gate-prototype"


class Host:
    def __init__(self):
        self.d=50*GIB;self.c=26*GIB;self.ram=8*GIB;self.step=0
    def __call__(self):
        self.step+=1
        return HostSample(Sample(self.c,self.d,self.step),self.ram,16*GIB)


class RuntimeController(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory(dir=TEST_HOME)
        self.addCleanup(t.cleanup)
        self.work=Path(t.name);self.upload=self.work/"upload";self.upload.mkdir()
        (self.work/"iva-dual-volume-profile.json").write_text(
            '{"schema":1,"profile":"prod07-dual-disk","auto_cleanup_enabled":false}')
        self.host=Host()
        self.owner=object()
        self.gate=ProductionGate(self.host,owner_token=self.owner)
        p=patch.multiple(server,WORK=self.work,UPLOAD=self.upload)
        p.start();self.addCleanup(p.stop)
        self.variants=base.FakeVariants()
        self.sched=server.UploadScheduler(self.variants,dual_gate=self.gate,dual_owner=self.owner,
                                          test_forecasts={"cad":Bytes(d=8*GIB),"video":Bytes(d=8*GIB)})

    def submit(self):
        return self.sched.submit("ok.step",base.DATA,base.HASH,"standard")

    def test_ingress_shares_budget_before_any_receipt_or_heavy_start(self):
        self.host.d=40*GIB
        job="upload-0000000000000001"
        with self.sched.start_slot("cad",job,blocking=False) as started:
            self.assertTrue(started)
            with self.assertRaises(AdmissionPaused) as stopped:
                self.submit()
            self.assertEqual(stopped.exception.info["code"],"RESOURCE_REJECT")
            self.assertFalse(list(self.upload.iterdir()))
        with self.sched.ingress(len(base.DATA)) as reserved:
            self.assertGreater(self.sched.resource_snapshot()["upload_reserved_bytes"],len(base.DATA))
            with self.sched.start_slot("cad",job,blocking=False) as started:
                self.assertFalse(started)
            accepted=self.sched.submit("ok.step",base.DATA,base.HASH,"standard",ingress=reserved)
            self.assertEqual(server.load(server.receipt(accepted))["viewer"],"QUEUED")
        self.assertEqual(self.sched.resource_snapshot()["upload_reserved_bytes"],0)

    def test_cad_final_pre_start_probe_leaves_durable_attempt_unspent(self):
        job=self.submit()
        old=self.sched.source
        def during_validation(state):
            self.host.d=31*GIB
            return old(state)
        with patch.object(self.sched,"source",side_effect=during_validation),patch.object(server,"convert") as build:
            with self.sched.start_slot("cad",job,blocking=False) as started:
                self.assertTrue(started)
                self.assertFalse(self.sched.process_cad(job))
            build.assert_not_called()
        row=server.load(server.receipt(job))
        self.assertEqual((row["viewer"],row["cad_attempt"],row["cad_cycle_starts"]),("QUEUED",0,0))

    def test_auto_video_does_not_claim_when_volume_cannot_reserve(self):
        job=self.submit()
        row=server.load(server.receipt(job))
        server.update(job,row,viewer="PASS")
        self.sched.enqueue_film(row,"test")
        with patch.object(self.variants,"next_automatic",wraps=self.variants.next_automatic) as claimed:
            self.host.d=37*GIB # physically normal but no room for its complete forecast
            self.assertFalse(self.sched.auto_video())
            claimed.assert_not_called()
            self.host.d=50*GIB
            self.variants.release.set()
            self.assertTrue(self.sched.auto_video())
            claimed.assert_called_once_with(job)
        self.assertEqual(self.variants.records[job],"PASS")

    def test_context_targets_and_unproven_writer_stay_charged(self):
        job="upload-0000000000000001"
        self.assertTrue(production_profile_required(self.work))
        with self.assertRaises(WorkerGateRequired):require_worker_start("cad",self.work,self.work/"cad"/job)
        with self.sched.start_slot("cad",job,blocking=False) as started:
            self.assertTrue(started)
            held=active_stage_gate.get()
            self.assertIs(held,require_worker_start("cad",self.work,self.work/"cad"/job))
            with self.assertRaises(WorkerGateRequired):
                require_worker_start("cad",self.work,self.work/"cad"/"upload-0000000000000002")
            with self.assertRaises(WorkerGateRequired):require_worker_start("video",self.work,None)
            held.writer_started() # fake missing kernel proof; no native/real child.
        self.assertIsNone(active_stage_gate.get())
        self.assertEqual(self.sched.resource_snapshot()["active_reserved_bytes"],8*GIB)
        self.assertTrue((self.work/"dual-volume-writer-hold.json").is_file())
        with self.sched.start_slot("cad","upload-0000000000000002",blocking=False) as started:
            self.assertFalse(started)

    def test_resource_monitor_records_first_state_without_starting_jobs(self):
        t=Thread(target=self.sched.dual_pressure_loop);t.start()
        try:
            evidence=self.work/"queue-events.jsonl"
            base.until(lambda:evidence.is_file() and evidence.stat().st_size)
            self.assertEqual(json.loads(evidence.read_text().splitlines()[0])["event"],"dual_volume_pressure_change")
            self.host.d=32*GIB-1
            base.until(lambda:len(evidence.read_text().splitlines())>=2)
            changed=json.loads(evidence.read_text().splitlines()[1])
            self.assertEqual((changed["disk_d"],changed["cad"]),("CRITICAL","REJECT"))
            self.assertFalse(self.sched.cad_pending)
        finally:self.sched.stop.set();t.join(3)
        self.assertFalse(t.is_alive())
