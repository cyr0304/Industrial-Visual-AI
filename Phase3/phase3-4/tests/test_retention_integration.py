"""Real loopback application and Windows locks against only generated sealed fixtures."""
import json
import os
from pathlib import Path
import socket
import sys
from threading import Event,Thread
import time
import urllib.request
import urllib.error
from unittest.mock import patch
import unittest
from zipfile import ZipFile

import test_retention_quarantine as support

from resource_guard import policy
from retention_archive import proof_for,pin
from retention_controller import render_fence
from retention_quarantine import TOKEN,undo
from retention_worker import POLICY, EVENTS
from storage_retention import sha
from worker_scheduler import controller_lock
import upload_server as server

ATTEMPT=support.ATTEMPT
SRC=Path(server.__file__).resolve().parent
BASE=SRC.parents[3]
ENABLED={"schema":1,"enabled":True,"interval_seconds":.25,"attempts":[ATTEMPT]}

class Fixture(support.QuarantineExercise):
    # Parent is scaffolding, its cases run in the independent test module.
    test_reversible_preserves_the_real_originals_and_formal_artifacts=None
    test_lock_or_late_expiry_disables_action=None
    test_changed_archive_or_recreated_sequence_never_overwritten=None
    test_queued_or_missing_original_vetoes_opt_in=None
    test_opt_in_is_explicit_and_small_scope_only=None

    def setUp(self):
        super().setUp()
        self.put(self.root/POLICY,ENABLED)
        self.pin_file()
    def pin_file(self):
        self.put(self.root/"archive-proof.json",{"schema":1,"archive":"independent-archive.zip",
           "archive_sha256":sha(self.root/"independent-archive.zip"),
           "manifest_sha256":sha(self.root/"verified-extract"/"sha256.json")})

    def listen(self,fixture=True):
        # Real ThreadingHTTPServer, tracked for orderly test shutdown; no production connection.
        cls=server.ThreadingHTTPServer
        pool=[5386,5387,5388,5389,5394,5395]
        for port in pool:
            with socket.socket() as p:
                try:p.bind(("127.0.0.1",port))
                except OSError:continue
            break
        else:self.fail("No isolated port")
        opened=Event();holder=[];errors=[]
        class Http(cls):
            def __enter__(srv):
                rv=super().__enter__()
                holder.append(srv);opened.set()
                return rv
        opts=["upload_server.py","--port",str(port)]
        if fixture:opts+=["--retention-fixture",str(self.root)]
        else:opts+=["--cad-only"]  # ordinary CAD-enabled listener, synthetic empty work chosen in test
        module_patches=patch.multiple(server,WORK=self.work,UPLOAD=self.work/"upload",ThreadingHTTPServer=Http)
        module_patches.start()
        argv=patch.object(sys,"argv",opts);argv.start()
        def launch():
            try:server.main()
            except BaseException as e:errors.append(e);opened.set()
        thread=Thread(target=launch);thread.start()
        self.assertTrue(opened.wait(3)); self.assertFalse(errors,repr(errors)); self.assertTrue(holder)
        def stop():
            try:
                if thread.is_alive():
                    holder[0].shutdown();thread.join(3)
                self.assertFalse(thread.is_alive());self.assertFalse(errors,repr(errors))
            finally:
                argv.stop();module_patches.stop()
        self.addCleanup(stop)
        origin=f"http://127.0.0.1:{port}"
        def req(path,data=None):
            try:response=urllib.request.urlopen(urllib.request.Request(origin+path,data=data),timeout=3)
            except urllib.error.HTTPError as e:response=e
            with response:return response.status,response.read()
        return req,stop

    def wait(self,predicate,seconds=4):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            if value:=predicate():return value
            time.sleep(.035)
        self.fail("Timed out waiting for integration condition")

    def events(self):
        file=self.root/EVENTS
        return [json.loads(x) for x in file.read_text(encoding="utf8").splitlines() if x.endswith("}")] if file.exists() else []

    def has_event(self,result,reason=None):
        return next((r for r in self.events() if r.get("result")==result and
                     (reason is None or reason in r.get("reason",""))),None)

    def test_http_maintenance_concurrency_fences_and_shutdown(self):
        originals={n:sha(self.original/n) for n in self.originals}
        prior=(sha(self.final),sha(self.source))
        with render_fence(self.work):
            req,stop=self.listen()
            self.wait(lambda:self.has_event("HOLD","Direct render lock busy"))
            with self.assertRaises(RuntimeError):
                with controller_lock(self.work): pass
            self.assertEqual(req("/")[0],200)
            self.assertEqual(req("/api/resource-status")[0],200)
            denied,b=req("/upload",b"would not be read")
            self.assertEqual(denied,503)
            self.assertEqual(json.loads(b)["code"],"SEALED_MAINTENANCE_READ_ONLY")
            self.assertFalse((self.work/"queue-events.jsonl").exists())
            self.assertTrue(self.seq.exists())
        moved=self.wait(lambda:self.has_event("QUARANTINED"))
        self.assertEqual(moved["aliases"],30)
        self.assertEqual(req("/api/retention-state")[0],200)
        stop()
        self.assertTrue(any(r["event"]=="stopped" for r in self.events()))
        record=self.root/"quarantine"/(ATTEMPT+".json")
        d=json.loads(record.read_text());self.assertEqual(len(d["archive_proof"]["members"]),71)
        self.assertEqual(prior,(sha(self.final),sha(self.source)))
        # Keep same contents but use different JSON order; undo must use original action ledger bytes.
        ledger=self.base/"frames.json"; original=ledger.read_bytes()
        ledger.write_text(json.dumps(json.loads(original),indent=2))
        with self.assertRaisesRegex(ValueError,"ledger changed"):
            undo(self.root,ATTEMPT,enable=TOKEN,require_integrated=True)
        ledger.write_bytes(original)
        self.assertEqual(undo(self.root,ATTEMPT,enable=TOKEN,require_integrated=True)["mode"],"RESTORED")
        self.assertEqual(originals,{n:sha(self.original/n) for n in self.originals})

    def test_required_real_zip_and_fail_closed_config(self):
        # Digest pinned before qualification; extracted bytes alone are insufficient.
        archive=self.root/"independent-archive.zip"
        with archive.open("ab") as out:out.write(b"unexpected trailing bytes")
        req,stop=self.listen()
        self.wait(lambda:self.has_event("HOLD","ZIP or extracted inventory hash"))
        self.assertEqual(req("/api/resource-status")[0],200)
        self.put(self.root/POLICY,{**ENABLED,"schema":99})
        self.wait(lambda:json.loads(req("/api/retention-state")[1])["state"]=="POLICY_HOLD")
        self.assertTrue(self.seq.exists())
        self.assertFalse((self.work/"queue-events.jsonl").exists())
        stop()

    def test_archive_duplicate_or_nonregular_refused_even_with_new_seal(self):
        archive=self.root/"independent-archive.zip"
        with ZipFile(archive,"a") as z:
            z.writestr("unexpected",b"x")
        self.pin_file()
        p=pin(self.root,self.root/"verified-extract")
        with self.assertRaisesRegex(ValueError,"unknown"):
            proof_for(self.root,self.root/"verified-extract",p,{"upload/"+support.JOB+"/input.step"})

    def test_ordinary_application_remains_default_off(self):
        req,stop=self.listen(fixture=False)
        self.assertEqual(req("/")[0],200)
        self.assertEqual(req("/api/retention-state")[0],404)
        self.assertTrue(self.seq.exists())
        self.assertFalse((self.root/EVENTS).exists())
        stop()

    def test_pending_retry_and_direct_render_states_hold_without_open_jobs(self):
        record=self.upload/"video-variants"/"turntable.json"
        self.put(record,{"status":"FAIL","retry_automatic":True})
        req,stop=self.listen()
        self.wait(lambda:self.has_event("HOLD","active or unknown video"))
        self.assertTrue(self.seq.exists())
        # Another direct standalone job may be pending even when neither OS lock is in use.
        foreign=self.work/"jobs"/(support.JOB+"-turntable-222222222222")
        self.put(foreign/"state.json",{"job":foreign.name,"status":"RUNNING"})
        self.put(record,{"status":"FAIL","retry_automatic":False})
        self.wait(lambda:self.has_event("HOLD","Pending or unknown direct-render"))
        self.assertTrue(self.seq.exists())
        self.assertEqual(req("/api/resource-status")[0],200)
        stop()

    def test_self_consistent_hash_of_invalid_zip_is_hold_not_uncaught_crash(self):
        (self.root/"independent-archive.zip").write_bytes(b"not a valid ZIP")
        self.pin_file()
        req,stop=self.listen()
        self.wait(lambda:self.has_event("HOLD","zip file"))
        self.assertEqual(json.loads(req("/api/retention-state")[1])["state"],"RUNNING")
        self.assertTrue(self.seq.is_dir())
        stop()

    def test_unrelated_resource_override_cannot_reduce_seven_day_floor(self):
        d=policy();self.assertEqual(d["fail_debug_days"],7)
        approved=time.time()-86400
        os.utime(self.state,(approved,approved))
        external=self.root/"isolated-resource-override.json"
        self.put(external,{**d,"fail_debug_days":.1})
        with patch.dict(os.environ,{"IVA_RESOURCE_POLICY":str(external)}):
            req,stop=self.listen()
            self.wait(lambda:self.has_event("HOLD","interval not elapsed"))
            self.assertTrue(self.seq.is_dir())
            stop()
