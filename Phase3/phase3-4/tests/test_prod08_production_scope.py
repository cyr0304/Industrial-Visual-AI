"""Prod08 changes tested only on isolated D fixtures, never binding actual port 5340."""
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event,Thread
import json
import os
import socket
import unittest
from unittest.mock import patch
import urllib.request

import test_staging_scheduler as base
import upload_server as server
import production_gate_adapter as gate
from dual_disk_budget import GIB,Sample
from resource_guard import AdmissionPaused

NONCE="5"*32
TEST_HOME=Path(r"X:\IVA-SAMPLE-GATE\gate-prototype")


class Host:
    def __call__(self):
        return gate.HostSample(Sample(27*GIB,60*GIB,1),8*GIB,16*GIB)


class ProductionScope(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory(dir=TEST_HOME)
        self.addCleanup(t.cleanup)
        self.work=Path(t.name)/"work";self.work.mkdir()
        self.src=Path(t.name)/"src";self.src.mkdir()
        self.upload=self.work/"upload";self.upload.mkdir()
        self.freeze=self.work/gate.FREEZE_FILE
        path=self.work/gate.PROFILE_FILE
        path.write_text(json.dumps(gate.PROD08_PROFILE))
        self.runtime=gate.ProductionRuntime(self.work,NONCE)
        self.owner=object()
        self.budget=gate.ProductionGate(Host(),owner_token=self.owner)
        self.variants=base.FakeVariants()
        self.variants.live=set()
        p=patch.multiple(server,WORK=self.work,UPLOAD=self.upload)
        p.start();self.addCleanup(p.stop)
        self.scheduler=server.UploadScheduler(self.variants,dual_gate=self.budget,dual_owner=self.owner,
                                               production=self.runtime)

    def test_pure_path_and_port_verifier_no_listener(self):
        self.freeze.touch()
        with patch.multiple(gate,PROD08_WORK=self.work,PROD08_SOURCE=self.src):
            self.assertEqual(gate.verify_production_runtime(self.work,self.src,5340,NONCE),self.work)
            for port in (5397,0):
                with self.assertRaises(gate.WorkerGateRequired):
                    gate.verify_production_runtime(self.work,self.src,port,NONCE)
            with self.assertRaises(gate.WorkerGateRequired):
                gate.verify_production_runtime(self.work,self.src,5340,"not-a-nonce")
            (self.work/gate.PROFILE_FILE).write_text(json.dumps(gate.PROFILE))
            with self.assertRaises(gate.WorkerGateRequired):
                gate.verify_production_runtime(self.work,self.src,5340,NONCE)
            (self.work/gate.PROFILE_FILE).unlink()
            with self.assertRaises(gate.WorkerGateRequired): gate.production_profile_required(self.work)

    def test_linked_lock_and_bad_frozen_markers_fail_closed(self):
        self.freeze.mkdir()
        self.assertTrue(self.runtime.frozen())
        with patch.multiple(gate,PROD08_WORK=self.work,PROD08_SOURCE=self.src):
            with self.assertRaises(gate.WorkerGateRequired):
                gate.verify_production_runtime(self.work,self.src,5340,NONCE)
            self.freeze.rmdir()
            self.freeze.touch()
            linked=self.work/"private-unrelated-fixture"
            linked.write_bytes(b"never touch")
            os.link(linked,self.work/"upload-controller.lock")
            with self.assertRaises(gate.WorkerGateRequired):
                gate.verify_production_runtime(self.work,self.src,5340,NONCE)
            self.assertEqual(linked.read_bytes(),b"never touch")

    def test_freeze_after_request_claim_vetoes_first_receipt_write(self):
        with self.scheduler.ingress(len(base.DATA)) as held:
            self.freeze.touch()
            with self.assertRaises(AdmissionPaused) as refused:
                self.scheduler.submit("work.step",base.DATA,base.HASH,"standard",ingress=held)
        self.assertEqual(refused.exception.info["code"],"PRODUCTION_FROZEN")
        self.assertEqual(self.scheduler.retry("ignored")[1],503)
        self.assertEqual(self.scheduler.submit_video("ignored","showcase")[1],503)
        self.assertFalse(list(self.upload.iterdir()))

    def test_frozen_http_mutations_return_without_reading_body(self):
        self.freeze.touch()
        with ThreadingHTTPServer(("127.0.0.1",0),server.Handler) as http:
            http.scheduler=self.scheduler
            # This is actual loopback HTTP on an OS-selected test port, not the protected port.
            self.assertNotEqual(http.server_port,5340)
            th=Thread(target=http.serve_forever);th.start()
            try:
                url=f"http://127.0.0.1:{http.server_port}"
                for endpoint in ("/upload","/api/tasks/upload-1111111111111111/cad-retry",
                                 "/api/tasks/upload-1111111111111111/video-variants"):
                    with socket.create_connection(("127.0.0.1",http.server_port),2) as wire:
                        wire.settimeout(2)
                        wire.sendall((f"POST {endpoint} HTTP/1.1\r\nHost: 127.0.0.1:{http.server_port}\r\n"
                                      "Content-Length: 100\r\nConnection: close\r\n\r\n").encode())
                        chunks=[]
                        while b:=wire.recv(2048):chunks.append(b)
                        response=b"".join(chunks)
                    self.assertIn(b"503",response.splitlines()[0])
                    self.assertIn(b"PRODUCTION_FROZEN",response)
                with urllib.request.urlopen(url+"/api/production-state",timeout=2) as result:
                    st=json.load(result)
                    self.assertEqual(st["nonce"],NONCE)
                    self.assertEqual(st["pid"],os.getpid())
                    self.assertTrue(st["frozen"] and st["drained"])
            finally:http.shutdown();th.join(2)
        self.assertFalse(list(self.upload.iterdir()))

    def test_nonce_latched_drain_waits_for_all_existing_work(self):
        job=self.scheduler.submit("small.step",base.DATA,base.HASH,"standard")
        self.freeze.touch()
        # A fresh owned scheduler recovers earlier receipts even when new work is frozen.
        restored=server.UploadScheduler(self.variants,dual_gate=self.budget,dual_owner=self.owner,
                                        production=self.runtime)
        restored.recover()
        self.assertIn(job,restored.cad_pending)
        drain=self.work/gate.DRAIN_FILE
        drain.write_text(json.dumps({"schema":1,"nonce":"0"*32}))
        self.assertFalse(self.runtime.observe_drain())
        drain.write_text(json.dumps({"schema":1,"nonce":NONCE}))
        self.assertTrue(self.runtime.observe_drain())
        self.assertFalse(restored.production_state()["drained"])
        # Fixture proves queue/workload accounting separately from actual worker completion.
        self.assertEqual(restored.cad_jobs.get_nowait(),job)
        restored.cad_jobs.task_done();restored.cad_pending.clear()
        self.assertTrue(restored.production_state()["drained"])
        self.freeze.unlink()   # only this private fixture marker
        self.assertTrue(self.runtime.frozen())
        called=Event()
        # A matching graceful request stays latched even if the operator
        # removes the marker while the newly frozen unit is stopping.
        restored.production_shutdown_loop(called.set)
        self.assertTrue(called.is_set())
        self.runtime.write_state("ready")
        self.runtime.write_state("stopped")
        row=json.loads((self.work/gate.RUN_FILE).read_text())
        self.assertEqual(row["state"],"stopped")
        self.assertEqual(row["nonce"],NONCE)
        self.assertEqual(row["port"],5340)
