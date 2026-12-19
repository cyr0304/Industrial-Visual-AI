import json
import hashlib
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from resource_guard import AdmissionPaused,GIB,Monitor,Quota,level,owned_footprint,policy,tree_bytes
import upload_server as server
import process_limits
from config import Blocked
from storage_retention import GATES,report,safe,sha

ID="upload-0000000000000001"

def sample(r=8,d=80):
    return dict(memory_free=int(r*GIB),memory_total=16*GIB,disk_free=int(d*GIB),disk_total=100*GIB)

class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.cfg=policy()
    def test_each_signal_and_exact_floor(self):
        for key in ("memory","disk"):
            div=10 if key=="memory" else 1
            for n,total,want in ((90/div,100/div,"NORMAL"),(15/div,21/div,"WARNING"),
                                 (4/div,6/div,"CRITICAL"),(23/div,200/div,"WARNING"),
                                 (30/div,400/div,"CRITICAL")):
                with self.subTest(key=key,n=n,total=total):
                    self.assertEqual(level(int(n*GIB),int(total*GIB),self.cfg,key),want)
            self.assertEqual(level(int(self.cfg[key+"_critical_gib"]*GIB),int(self.cfg[key+"_critical_gib"]*GIB*2),self.cfg,key),"CRITICAL")
    def test_independent_lanes_transitions_and_log_dedup(self):
        rows=[]; v=sample();m=Monitor(".",probe=lambda _:v,emit=rows.append)
        def verify(r,d,a,b,ram,disk):
            v.update(sample(r,d));s=m.sample(force=True)
            self.assertEqual([s[k] for k in ("cad","video","memory","disk")],[a,b,ram,disk])
        verify(8,80,"ACCEPT","ACCEPT","NORMAL","NORMAL")
        verify(1.9,80,"ACCEPT","DEFER","WARNING","NORMAL")
        verify(1.8,80,"ACCEPT","DEFER","WARNING","NORMAL")
        verify(.8,80,"REJECT","REJECT","CRITICAL","NORMAL")
        # Larger volume, so disk-only percentage threshold independent of the legacy 32 GiB reserve.
        v.update(sample());v.update(disk_free=60*GIB,disk_total=400*GIB)
        self.assertEqual(m.sample(force=True)["video"],"DEFER")
        v["disk_free"]=38*GIB; self.assertEqual(m.sample(force=True)["disk"],"CRITICAL")
        verify(8,80,"ACCEPT","ACCEPT","NORMAL","NORMAL")
        self.assertEqual(len(rows),6)
    def test_earlier_forecast_only_with_measured_window_and_recovery(self):
        tick=[0]; v=sample(d=80);m=Monitor(".",clock=lambda:tick[0],probe=lambda _:v)
        self.assertIsNone(m.sample()["trend_eta_sec_to_reserve"])
        tick[0]=120;v.update(sample(d=79));self.assertFalse(m.sample()["early_warning"])
        tick[0]=300;v.update(sample(d=78));r=m.sample()
        self.assertTrue(r["early_warning"]);self.assertEqual(r["video"],"DEFER");self.assertEqual(r["cad"],"ACCEPT")
        self.assertAlmostEqual(r["trend_eta_sec_to_reserve"],6900)
        tick[0]=400;v.update(sample(d=90));self.assertFalse(m.sample()["early_warning"])
    def test_unknown_fail_closed_and_stale_samples_expire(self):
        t=[0];calls=[]
        def f(_):
            calls.append(0)
            if len(calls)==1:return sample()
            raise OSError("unavailable")
        m=Monitor(".",probe=f,clock=lambda:t[0]);self.assertTrue(m.permit("cad"))
        t[0]=1;self.assertTrue(m.permit("cad"));self.assertEqual(len(calls),1)
        t[0]=4;self.assertFalse(m.permit("cad"));self.assertEqual(m.sample()["disk"],"UNKNOWN")
    def test_invalid_external_config_does_not_silently_open_gate(self):
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/"resource.json"
            for k,v in (("memory_warning_pct",1),("schema",True),("job_limit_gib",float("inf")),("sample_seconds",0)):
                f.write_text(json.dumps({**self.cfg,k:v}))
                with self.assertRaises(ValueError):policy(f)
    def test_private_budget_end_check_detects_fast_writer(self):
        a=[0];q=Quota(".",cfg={**self.cfg,"job_limit_gib":4/GIB},measure=lambda _:a[0])
        q.check(force=True);a[0]=5
        self.assertFalse(q.check())
        with self.assertRaises(ValueError):q.check(force=True)
        self.assertEqual(q.evidence()["observed_peak_bytes"],5)
    def test_owned_footprint_and_hardlinks(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);a=p/"upload"/ID;a.mkdir(parents=True);(a/"input.step").write_bytes(b"abc")
            os.link(a/"input.step",a/"same")
            b=p/"cad"/(ID+"-incomplete-abc000000000");b.mkdir(parents=True);(b/"log").write_bytes(b"12")
            c=p/"jobs"/(ID+"-exploded-0123456789ab");c.mkdir(parents=True);(c/"data").write_bytes(b"12345")
            fake=p/"jobs"/(ID+"-other-0123456789ab");fake.mkdir();(fake/"data").write_bytes(b"x")
            self.assertEqual(owned_footprint(p,ID)["total_bytes"],10)
            with self.assertRaises(ValueError):owned_footprint(p,"not-an-upload")

class SchedulingIntegration(unittest.TestCase):
    def test_total_heavy_slots_one_or_two_and_release_on_exception(self):
        from test_staging_scheduler import FakeVariants
        for slots in (1,2):
            with self.subTest(slots=slots):
                cfg={**policy(),"max_active_heavy":slots}
                m=Monitor(".",cfg,probe=lambda _:sample())
                sched=server.UploadScheduler(FakeVariants(),resources=m)
                started=threading.Event();release=threading.Event()
                def film():
                    with sched.start_slot("video") as yes:
                        if yes:started.set();release.wait(2)
                with self.assertRaises(RuntimeError):
                    with sched.start_slot("cad") as ok:
                        self.assertTrue(ok);th=threading.Thread(target=film);th.start()
                        self.assertEqual(started.wait(.15),slots==2)
                        raise RuntimeError("exit slot")
                self.assertTrue(started.wait(1));release.set();th.join(2);self.assertFalse(th.is_alive())

    def test_critical_between_queued_and_start_keeps_receipt_unstarted_then_resumes(self):
        from test_staging_scheduler import DATA,HASH,FakeVariants
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);(root/"upload").mkdir()
            v=sample();m=Monitor(root,probe=lambda _:v)
            with patch.multiple(server,WORK=root,UPLOAD=root/"upload",guard_volume=lambda *a:None),patch.object(server,"convert",return_value={"status":"PASS"}):
                sched=server.UploadScheduler(FakeVariants(),cad_only=True,resources=m)
                jid=sched.submit("x.step",DATA,HASH,"standard")
                v.update(sample(.4,80));m.sample(force=True)
                with self.assertRaises(AdmissionPaused):sched.submit("x.step",DATA,HASH,"standard")
                self.assertEqual(sched.submit_video(jid,"showcase")[1],503)
                th=threading.Thread(target=sched.cad_loop);th.start()
                try:
                    time.sleep(.32)
                    s=server.load(server.receipt(jid));self.assertEqual((s["viewer"],s["cad_attempt"]),("QUEUED",0))
                    v.update(sample());m.sample(force=True)
                    for _ in range(60):
                        s=server.load(server.receipt(jid))
                        if s["viewer"]=="PASS":break
                        time.sleep(.05)
                    self.assertEqual(s["viewer"],"PASS")
                    self.assertEqual(len(list((root/"upload").iterdir())),1)
                finally:sched.stop.set();th.join(3)
    def test_ram_change_does_not_kill_inflight_cad_or_mark_pass_early(self):
        from test_staging_scheduler import DATA,HASH,FakeVariants
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);(root/"upload").mkdir()
            v=sample();m=Monitor(root,probe=lambda _:v)
            begin=threading.Event();finish=threading.Event()
            def convert(*args,**kw):begin.set();finish.wait(3);return {"status":"PASS"}
            with patch.multiple(server,WORK=root,UPLOAD=root/"upload",guard_volume=lambda *a:None),patch.object(server,"convert",convert):
                sched=server.UploadScheduler(FakeVariants(),cad_only=True,resources=m)
                jid=sched.submit("x.step",DATA,HASH,"standard")
                th=threading.Thread(target=sched.cad_loop);th.start()
                try:
                    self.assertTrue(begin.wait(2));v.update(sample(.4,80));m.sample(force=True)
                    self.assertEqual(server.load(server.receipt(jid))["viewer"],"RUNNING")
                    self.assertIsNotNone(sched.admission("cad"));finish.set()
                    for _ in range(50):
                        if server.load(server.receipt(jid))["viewer"]=="PASS":break
                        time.sleep(.04)
                    self.assertEqual(server.load(server.receipt(jid))["viewer"],"PASS")
                finally:finish.set();sched.stop.set();th.join(3)

class Retention(unittest.TestCase):
    def test_cannot_escape_or_delete_incomplete_or_failed_file(self):
        with tempfile.TemporaryDirectory() as t:
            w=Path(t);up=w/"upload"/ID;up.mkdir(parents=True);save=lambda p,d:p.write_text(json.dumps(d))
            file=up/"input.step";file.write_bytes(b"precious");initial=sha(file)
            save(up/"receipt.json",{"id":ID,"done":True,"viewer":"FAIL"})
            self.assertTrue(report(w,ID)["hold"]);self.assertEqual(sha(file),initial)
            with self.assertRaises(ValueError):safe(up,"../input.step")
    def test_exact_six_gates_hashes_and_pending_dependencies(self):
        with tempfile.TemporaryDirectory() as t:
            w=Path(t);up=w/"upload"/ID;up.mkdir(parents=True);cad=w/"cad"/ID
            def write(p,b):
                p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b);return sha(p)
            def save(p,d):return write(p,json.dumps(d).encode())
            inp=write(up/"input.step",b"origin");j={"id":ID,"input_sha256":inp,"name":"input.step","viewer":"PASS","video":"PASS","done":True}
            save(up/"receipt.json",j);arts={}
            for key,rel,b in (("glb","export/model.glb",b"final"),("glb_qa","qa/glb-qa.json",json.dumps({"status":"PASS","checks":{k:"PASS" for k in GATES}}).encode()),("blend","blender/model.blend",b"scene")):
                arts[key]={"path":rel,"sha256":write(cad/rel,b)}
            save(cad/"state.json",{"input_sha256":inp,"status":"PASS","artifacts":arts})
            mesh=cad/"geometry"/"mesh-data.json";write(mesh,b"mesh")
            r=report(w,ID);self.assertEqual(len(r["eligible_after_exclusive_recheck"]),1)
            self.assertTrue(mesh.is_file());self.assertEqual(r["freed_bytes"],0)
            # Even with a matching QA-file hash, a missing individual PASS gate vetoes any candidate.
            arts["glb_qa"]["sha256"]=save(cad/"qa"/"glb-qa.json",{"status":"PASS","checks":{"normal_direction":"PASS"}})
            save(cad/"state.json",{"input_sha256":inp,"status":"PASS","artifacts":arts})
            self.assertFalse(report(w,ID)["eligible_after_exclusive_recheck"])
