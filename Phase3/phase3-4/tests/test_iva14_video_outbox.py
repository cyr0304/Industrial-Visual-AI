"""Restart/publication boundaries, no network, Blender, FFmpeg, or production writes.
Requires a separately supplied verified small fixture from the 5386 rehearsal and the actual Forge implementation.
"""
import os,json,sys,sqlite3,tempfile,shutil,unittest,uuid
from pathlib import Path
from contextlib import closing
import hashlib
from types import SimpleNamespace
if os.getenv("IVA14_SHARED_SRC"):sys.path.insert(0,os.environ["IVA14_SHARED_SRC"])
else:sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
sys.path.insert(1,str(Path(sys.path[0]).parents[1]/"tools/orchestrator"))
def rd(p):return json.loads(p.read_bytes())
def wr(p,r):p.parent.mkdir(exist_ok=True,parents=True);p.write_text(json.dumps(r),encoding="utf8")
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()

@unittest.skipUnless(os.getenv("IVA14_CRASH_FIXTURE"),"requires opt-in small rehearsal evidence")
class PublicationBoundary(unittest.TestCase):
    def setUp(self):
        from iva14_runtime import Runtime,publication_ready
        from iva14_facts import Store,utc
        from upload_variants import Variants
        fixture=Path(os.environ["IVA14_CRASH_FIXTURE"]).resolve(strict=True)
        if fixture!=Path(r"X:\IVA-SAMPLE-INTEGRATION\rehearsal"):raise ValueError("wrong fixture")
        root=fixture/"release/Phase3/phase3-4/work/A"
        self.job=j="upload-891f1d5fa1035f1d"
        rec=rd(root/"upload"/j/"video-variants/showcase.json")
        self.a=a=rec["attempt"]
        assert rec["status"]=="PASS" and a.startswith(j+"-showcase-")
        oldstate=rd(root/"jobs"/a/"state.json")
        assert oldstate["media_qa"]["full_decode"] is True and oldstate["media_qa"]["frames"]<=90
        temp=tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/"work");self.addCleanup(temp.cleanup)
        self.w=w=Path(temp.name)
        self.sp=w/"jobs"/a/"state.json";self.rp=w/"upload"/j/"video-variants/showcase.json"
        self.origstate=oldstate
        self.final=w/"jobs"/a/oldstate["candidate"]
        self.final.parent.mkdir(parents=True)
        for p in (self.final,self.final.parent/"media-qa.json",self.final.parent/"frames.json"):
            source=root/p.relative_to(w);shutil.copyfile(source,p)
        shutil.copytree(root/"cad"/j,w/"cad"/j)
        (w/"upload"/j).mkdir(parents=True);shutil.copyfile(root/"upload"/j/"receipt.json",w/"upload"/j/"receipt.json")
        wr(self.sp,{**oldstate,"status":"RUNNING","publish_pending":False})
        wr(self.rp,{**rec,"status":"RUNNING"})
        self.store=store=Store(w/"ctrl/facts.sqlite3","IVA14_ISOLATED",w)
        self.runtime=rt=Runtime.__new__(Runtime);rt.store=store;rt.work=w;rt.scope=store.scope;rt.restart=[]
        self.variants=Variants(w,{},lambda *a: self.fail("NO RE-RENDER"));self.variants.runtime14=rt
        def emit(kind,payload,artifact=None):
            store.emit(dict(schema=1,scope=store.scope,event_id=uuid.uuid4().hex,kind=kind,job_id=j,attempt_id=a,artifact_id=artifact,occurred_utc=utc(),payload=payload))
        emit("JOB_OPEN",dict(input_ref="fixture:"+oldstate["config"]["input_sha256"],kind="VIDEO"))
        emit("ATTEMPT_OPEN",dict(lifecycle_managed=True,worker_pid=os.getpid(),process_birth=store.owner,stage="ADMITTED"))
        def key(p):return store.artifact_id(j,a,p.relative_to(w).as_posix())
        docs={}
        for p,role in ((self.final,"MP4"),(self.final.parent/"media-qa.json","QA"),(self.final.parent/"frames.json","FRAME_LEDGER")):
            h=sha(p);docs[p]=(role,{"sha256":h})
            emit("ARTIFACT_CREATED",dict(relpath=p.relative_to(w).as_posix(),role=role,protected=True),key(p))
            emit("ARTIFACT_PRODUCED",dict(observed_existing=True,sha256=h),key(p))
            emit("ARTIFACT_QA_PASSED",dict(qa_state="PASS",sha256=h),key(p))
        # Seed a durable ready receipt from actual previously verified 5386 bytes. Not new decode evidence.
        life=SimpleNamespace(job=j,attempt=a,work=w,scope=store.scope,store=store,records=docs,key=key,verified=True,writers={})
        publication_ready(life,self.final,oldstate,SimpleNamespace(writers_exited=lambda:True))
    def test_torn_running_and_repeat_recovery(self):
        self.assertFalse(self.runtime.public_allowed(self.job,self.a))
        self.assertIsNone(self.variants.verified_smoke(self.job,"showcase"))
        self.assertIsNone(self.variants.video(self.job,"showcase"))
        self.runtime.replay(self.variants)
        self.assertEqual(self.runtime.restart,[])
        self.assertEqual(rd(self.sp)["status"],"PASS");self.assertEqual(rd(self.rp)["status"],"PASS")
        self.assertEqual(self.store.read("attempt",(self.job,self.a))["final_state"],"PASS")
        self.assertIsNone(self.variants.video(self.job,"showcase"))  # smoke is never a public product film
        self.assertEqual(self.variants.verified_smoke(self.job,"showcase"),self.final)
        first=self.store.read("attempt",(self.job,self.a))["finished_utc"]
        self.runtime.replay(self.variants)
        self.assertEqual(first,self.store.read("attempt",(self.job,self.a))["finished_utc"])
        self.final.write_bytes(b"changed after completion")
        self.assertIsNone(self.variants.verified_smoke(self.job,"showcase"))
        self.assertIsNone(self.variants.video(self.job,"showcase"))
    def test_newer_attempt_preserved(self):
        new=self.job+"-showcase-abcdef123456";rec=rd(self.rp);wr(self.rp,{**rec,"attempt":new})
        self.runtime.replay(self.variants)
        self.assertEqual(rd(self.rp)["attempt"],new);self.assertEqual(rd(self.sp)["status"],"RUNNING")
        self.assertEqual(self.runtime.restart[0]["status"],"OUTBOX_HELD")
        self.assertFalse(self.runtime.public_allowed(self.job,self.a))
        self.assertIsNone(self.variants.verified_smoke(self.job,"showcase"))
        self.assertIsNone(self.variants.video(self.job,"showcase"))
    def test_corrupted_mp4_does_not_serve(self):
        self.final.write_bytes(b"torn MP4");self.runtime.replay(self.variants)
        self.assertEqual(rd(self.rp)["status"],"RUNNING")
        self.assertFalse(self.runtime.public_allowed(self.job,self.a));self.assertIsNone(self.variants.video(self.job,"showcase"))
        self.assertIn("hash",self.runtime.restart[0]["reason"])
    def test_corrupted_qa_does_not_promote(self):
        (self.final.parent/"media-qa.json").write_text("{}")
        self.runtime.replay(self.variants)
        self.assertEqual(rd(self.sp)["status"],"RUNNING")
        self.assertFalse(self.runtime.public_allowed(self.job,self.a));self.assertIsNone(self.variants.video(self.job,"showcase"))
    def test_failed_native_state_not_promoted(self):
        wr(self.sp,{**rd(self.sp),"status":"FAIL"})
        self.runtime.replay(self.variants)
        self.assertEqual(rd(self.sp)["status"],"FAIL");self.assertEqual(rd(self.rp)["status"],"RUNNING")
        self.assertFalse(self.runtime.public_allowed(self.job,self.a));self.assertIsNone(self.variants.video(self.job,"showcase"))
if __name__=="__main__":unittest.main()

