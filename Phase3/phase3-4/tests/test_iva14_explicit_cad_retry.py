"""Isolated native Store + real UploadScheduler.retry/Runtime.open; no production access."""
import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace as NS
import queue
import tempfile
import threading
import unittest
import uuid
from unittest.mock import Mock, patch

from iva14_facts import Store, utc
from iva14_manual_retry import KEY
from iva14_runtime import Runtime
from production_gate_adapter import WorkerGateRequired
import upload_server as srv


class ExplicitCadRetry(unittest.TestCase):
    job = "upload-0000000000000001"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.rt = Runtime.__new__(Runtime)
        self.rt.work, self.rt.scope = root/"work", "IVA14_ISOLATED"
        self.rt.store = Store(root/"db.sqlite", self.rt.scope, self.rt.work)
        self.folder = self.rt.work/"upload"/self.job
        self.folder.mkdir(parents=True)
        self.source = self.folder/"input.step"
        self.source.write_bytes(b"isolated CAD failure sample")
        self.receipt = self.folder/"receipt.json"
        self.old = dict(created="2026-12-01T00:00:00Z", id=self.job, name="input.step", input_sha256=hashlib.sha256(self.source.read_bytes()).hexdigest(),
                        local_processing=True, done=True, viewer="FAIL", video="BLOCKED", display_mode="unified",
                        cad_attempt=1, cad_cycle_starts=1, cad_manual_retries=0, cad_recovery_pending=False,
                        message="test failure", diagnostic="logs/geometry.log")
        self.save(self.old)
        self.raw = self.receipt.read_bytes()
        self.emit("JOB_OPEN", dict(kind="CAD_VIDEO",input_ref=f"upload/{self.job}/receipt.json"))
        self.emit("ATTEMPT_OPEN", dict(lane="cad"))
        self.emit("RESOURCE_CLAIM",dict(lane="CAD",owner="test"))
        self.emit("ATTEMPT_FINISH", dict(final_state="FAIL",native_status="FAIL"))
        self.emit("RESOURCE_RELEASE",dict(lane="CAD",owner="test",writers_exited=True))
        self.emit("JOB_FINISH",dict(final_state="FAIL",receipt_sha256=hashlib.sha256(self.raw).hexdigest()))
        self.s = srv.UploadScheduler.__new__(srv.UploadScheduler)
        self.s.runtime14 = self.rt
        self.s.lock = threading.RLock()
        self.s.admission = lambda _lane: None
        self.s._public_closed = lambda: False
        self.s.cad_pending, self.s.cad_jobs, self.s.journal = set(), queue.Queue(), Mock()
        mapping = patch.multiple(srv, WORK=self.rt.work, UPLOAD=self.rt.work/"upload")
        mapping.start(); self.addCleanup(mapping.stop)

    def emit(self,kind, payload, attempt="cad-1"):
        self.rt.store.emit(dict(schema=1, scope=self.rt.scope,event_id=uuid.uuid4().hex,kind=kind,job_id=self.job,
                                attempt_id=attempt,artifact_id=None,occurred_utc=utc(),payload=payload))

    def save(self,row):
        self.receipt.write_text(json.dumps(row), encoding="utf8")

    def expect_held(self):
        with self.assertRaises((WorkerGateRequired,ValueError)):
            self.rt.open(self.job,"cad-2","cad")
        self.assertFalse(self.rt.store.read("attempt",(self.job,"cad-2")))

    def test_explicit_same_owner_once_preserves_raw_history_and_native_ledger(self):
        ledger=self.rt.store.read("attempt",(self.job,"cad-1"))
        with self.assertRaises(WorkerGateRequired):
            self.rt.open(self.job,"cad-2","cad")
        self.assertEqual(self.s.retry(self.job)[1],202)
        self.assertEqual(self.s.cad_jobs.get_nowait(),self.job)
        self.assertEqual(self.s.retry(self.job)[1],409)
        self.assertEqual(base64.b64decode(json.loads(self.receipt.read_text(encoding="utf8"))[KEY]),self.raw)
        self.rt.open(self.job,"cad-2","cad")
        self.assertEqual(self.rt.store.read("attempt",(self.job,"cad-1")),ledger)
        self.assertEqual(self.rt.store.read("job",self.job)["current_attempt"],"cad-2")
        with self.assertRaises(WorkerGateRequired):
            self.rt.open(self.job,"cad-2","cad")
        with self.rt.store._conn() as db:
            self.assertEqual(db.execute("select count(*) from ev where kind='JOB_REOPEN'").fetchone()[0],1)
        self.assertEqual(self.s.cad_jobs.qsize(),0)

    def test_queue_without_explicit_witness_denied(self):
        self.save({**self.old,"viewer":"QUEUED","done":False,"cad_manual_retries":1})
        self.expect_held()

    def test_runtime_rechecks_source_and_queue_identity(self):
        self.s.retry(self.job)
        queued=json.loads(self.receipt.read_text(encoding="utf8"))
        for field,value in (("id","upload-0000000000000002"),("display_mode","standard"),
                            ("cad_attempt",True),("cad_manual_retries",0),("viewer","RUNNING"),(KEY,"bogus")):
            with self.subTest(field=field):
                self.save({**queued,field:value});self.expect_held()
        self.save(queued); self.source.write_bytes(b"different"); self.expect_held()

    def test_stale_ledger_or_success_not_enqueued(self):
        self.save({**self.old,"viewer":"PASS"})
        self.assertEqual(self.s.retry(self.job)[1],409)
        self.save({**self.old,"message":"not the exact terminal receipt"})
        self.assertEqual(self.s.retry(self.job)[1],409)
        self.assertEqual(self.s.cad_jobs.qsize(),0)

    def test_wrong_attempt_target_denied(self):
        self.s.retry(self.job)
        for target in ("cad-1","cad-3",self.job+"-cad-2"):
            with self.subTest(target=target), self.assertRaises(WorkerGateRequired):
                self.rt.open(self.job,target,"cad")

    def test_outbox_and_existing_variants_held_without_consuming_retry(self):
        self.emit("AUDIT_PUBLICATION_READY",{"test":"simulates conflicting durable intent"})
        self.assertEqual(self.s.retry(self.job)[1],409)
        self.assertEqual(self.receipt.read_bytes(),self.raw)

    def test_old_variant_pointer_conflict(self):
        (self.folder/"video-variants").mkdir()
        (self.folder/"video-variants"/"unified.json").write_text("{}")
        self.assertEqual(self.s.retry(self.job)[1],409)

    def test_native_receipt_gate_still_applies(self):
        self.s.admission=lambda _lane:{"reason":"RESOURCE_STRESS"}
        self.assertEqual(self.s.retry(self.job)[1],503)
        self.assertEqual(self.receipt.read_bytes(),self.raw)
        self.s.admission=lambda _lane:None;self.s._public_closed=lambda:True
        self.s._frozen_error=lambda:{"code":"CLOSED"}
        self.assertEqual(self.s.retry(self.job)[1],503)

    def test_interruption_after_reopen_before_attempt_open_requires_same_proof(self):
        self.s.retry(self.job)
        prior=self.rt.store.read("job",self.job)
        self.emit("JOB_REOPEN",{"native_queued_attempt":"cad-2","reason":"EXPLICIT_SAME_SOURCE_CAD_RETRY",
                                "previous_attempt":"cad-1","previous_finished_utc":prior["finished_utc"],
                                "terminal_receipt_sha256":prior["receipt_sha256"]},attempt="cad-2")
        queued=json.loads(self.receipt.read_text(encoding="utf8"))
        self.save({**queued,"viewer":"PASS"});self.expect_held()
        self.save(queued);self.rt.open(self.job,"cad-2","cad")
        self.assertEqual(self.rt.store.read("job",self.job)["current_attempt"],"cad-2")

    def test_unrelated_reopen_cannot_claim_interrupted_cad_boundary(self):
        self.s.retry(self.job)
        self.emit("JOB_REOPEN",{"native_queued_attempt":"other"},attempt="other")
        self.expect_held()

    def boot(self):
        # Actual disk recovery; all mutable state is private to this test.
        self.s.cad_jobs=queue.Queue()
        self.s.cad_pending.clear()
        self.s.cad_only=True
        self.s.recover()

    def test_real_runtime_slot_late_defer_never_requeues_allocated_cad2(self):
        from dual_disk_budget import Lane
        self.s.retry(self.job)
        self.s.cad_jobs.get_nowait()
        self.rt.lock=threading.RLock()
        self.rt.config=lambda:{"tiny_job":None,"budget":"SHADOW","video":"SHADOW","canary_jobs":[]}
        self.rt.budget=Mock()
        self.s.stop=threading.Event()
        self.s.dual_owner=object()
        gate=self.s.dual_gate=Mock()
        gate.public_status.return_value={}
        gate.try_start.return_value=NS(permit=NS(lease=NS(lane=Lane.CAD,job=self.job)))
        gate.before_new_stage.side_effect=[NS(allow_new_stage=True),NS(allow_new_stage=False,reason="MEMORY_LOW")]
        self.s._note_gate_hold=Mock()
        with patch.object(srv,"convert",side_effect=AssertionError("no writer may start")) as convert:
            with self.rt.slot(self.s,"cad",self.job,"cad-2",False) as ok:
                self.assertTrue(ok)
                self.assertIsNone(self.s.process_cad(self.job))
            self.assertFalse(convert.called)
        row=json.loads(self.receipt.read_text(encoding="utf8"))
        self.assertEqual((row["viewer"],row["video"],row["done"],row["cad_attempt"]),("BLOCKED","BLOCKED",True,2))
        self.assertEqual(row["cad_retry_operator_hold"],"LATE_GATE_AFTER_CAD2_ALLOCATION")
        self.assertFalse(self.rt.store.read("resource",(self.job,"cad-2","CAD"))["active"])
        self.assertEqual(self.rt.store.read("attempt",(self.job,"cad-2"))["final_state"],"REJECTED")
        self.boot()
        self.assertTrue(self.s.cad_jobs.empty())
        self.assertEqual(self.s.retry(self.job)[1],409)
        self.assertFalse(self.rt.store.read("attempt",(self.job,"cad-3")))

    def test_boot_after_attempt_open_before_receipt_claim(self):
        self.s.retry(self.job); self.rt.open(self.job,"cad-2","cad")
        self.boot();self.boot()
        row=json.loads(self.receipt.read_text(encoding="utf8"))
        self.assertEqual(row["cad_retry_operator_hold"],"RESTART_AFTER_CAD2_ALLOCATION")
        self.assertEqual((row["viewer"],row["done"]),("BLOCKED",True))
        self.assertEqual(self.rt.store.read("attempt",(self.job,"cad-2"))["final_state"],"HELD")
        self.assertTrue(self.s.cad_jobs.empty())
        self.assertFalse(self.rt.store.read("attempt",(self.job,"cad-3")))
        self.assertEqual(self.s.retry(self.job)[1],409)

    def test_boot_with_active_unreconciled_cad2_claim_never_releases_it(self):
        self.s.retry(self.job);self.rt.open(self.job,"cad-2","cad")
        self.emit("RESOURCE_CLAIM",{"lane":"CAD","owner":"unknown-worker"},attempt="cad-2")
        self.boot()
        self.assertTrue(self.rt.store.read("resource",(self.job,"cad-2","CAD"))["active"])
        self.assertIsNone(self.rt.store.read("attempt",(self.job,"cad-2")).get("finished_utc"))
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf8"))["viewer"],"BLOCKED")
        self.assertTrue(self.s.cad_jobs.empty())

    def test_boot_after_running_cad2_never_starts_third_attempt(self):
        self.s.retry(self.job); self.rt.open(self.job,"cad-2","cad")
        row=json.loads(self.receipt.read_text(encoding="utf8"));row.update(viewer="RUNNING",cad_attempt=2,cad_cycle_starts=1)
        self.save(row);self.boot()
        self.assertTrue(self.s.cad_jobs.empty())
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf8"))["viewer"],"BLOCKED")
        self.assertFalse(self.rt.store.read("attempt",(self.job,"cad-3")))

    def test_boot_before_attempt_open_preserves_only_authorized_queue(self):
        self.s.retry(self.job);self.boot()
        self.assertEqual(self.s.cad_jobs.get_nowait(), self.job)
        self.assertTrue(self.s.cad_jobs.empty())
        row=json.loads(self.receipt.read_text(encoding="utf8"))
        self.assertEqual((row["viewer"],row["cad_attempt"]),("QUEUED",1))

    def test_ordinary_new_job_still_opens_cad1(self):
        other="upload-0000000000000002"
        self.rt.open(other,"cad-1","cad")
        self.assertEqual(self.rt.store.read("job",other)["current_attempt"],"cad-1")
