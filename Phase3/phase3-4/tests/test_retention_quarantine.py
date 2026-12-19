"""Exercise real bytes, hardlinks and renames in unique temporary fixture roots."""
import hashlib
import json
import os
from pathlib import Path
import sys
from datetime import datetime,timezone,timedelta
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from storage_retention import GATES, sha
from worker_scheduler import controller_lock
from retention_quarantine import TOKEN,quarantine,undo

JOB="upload-1111111111111111"
ATTEMPT=JOB+"-showcase-111111111111"
STORE="a"*64

class QuarantineExercise(unittest.TestCase):
    def setUp(self):
        # A direct slot child keeps NTFS paths below legacy Win32 lengths without
        # machine-global settings or alternate drives. Preserve synthetic evidence.
        import secrets
        slot=Path(__file__).resolve().parents[3].parent
        if slot.name=="retention-candidate":
            self.root=slot/("retention-sandbox-"+secrets.token_hex(6))
        else:
            t=tempfile.TemporaryDirectory()
            self.addCleanup(t.cleanup)
            self.root=Path(t.name)/"retention-sandbox-a0a0a0a0a0a0"
        self.work=self.root/"work"
        (self.root/"verified-extract").mkdir(parents=True)
        (self.root/"quarantine").mkdir()
        self.put(self.root/"seal.json",{"permission":TOKEN,"work":"work","extract":"verified-extract","hold":"quarantine"})
        (self.work).mkdir()
        # Seed real marker so the dry run creates no additional files.
        (self.work/"upload-controller.lock").write_bytes(b"")
        self.cad=self.work/"cad"/JOB
        self.upload=self.work/"upload"/JOB
        self.variant=self.upload/"video-variants"/"showcase.json"
        self.attempt=self.work/"jobs"/ATTEMPT
        self.base=self.attempt/STORE
        self.state=self.attempt/"state.json"
        self.final=self.base/"candidate.mp4"
        self.seq=self.base/"media"/"sequence"
        self.seq.mkdir(parents=True)
        self.original=self.base/"frames-000001"
        self.source=self.upload/"input.step"
        source_sha=self.put(self.source,b"sample input bytes not a real parser case")
        self.put(self.upload/"receipt.json",{"id":JOB,"name":"input.step","input_sha256":source_sha,"viewer":"PASS","video":"PASS","done":True})
        arts={}
        for key,path,obj in [
            ("glb","export/model.glb",b"accepted-glb-fixture"),
            ("glb_qa","qa/glb-qa.json",{"status":"PASS","checks":{k:"PASS" for k in GATES}}),
            ("blend","blender/model.blend",b"retained-scene-fixture")]:
            arts[key]={"path":path,"sha256":self.put(self.cad/path,obj)}
        self.put(self.cad/"state.json",{"status":"PASS","input_sha256":source_sha,"artifacts":arts})
        self.put(self.variant,{"status":"PASS","attempt":ATTEMPT})
        frames={}
        self.originals={}
        for i in range(1,31):
            name=f"{i:06}.png"
            orig=self.original/name
            h=self.put(orig,b"deterministic-test-frame "+name.encode())
            frames["frames-000001/"+name]=h
            self.originals[name]=h
            os.link(orig,self.seq/name)
        ledger=self.put(self.base/"frames.json",frames)
        vid=self.put(self.final,b"accepted-mp4-metadata-test-fixture")
        old=datetime.now(timezone.utc)-timedelta(days=9)
        self.put(self.state,{"mode":"review","job":ATTEMPT,"status":"PASS","publish_pending":False,
                             "candidate":STORE+"/candidate.mp4","ended":old.isoformat(),
                             "config":{"product_id":JOB,"template":"showcase","input_sha256":source_sha,
                                       "glb_sha256":arts["glb"]["sha256"],"glb_qa_sha256":arts["glb_qa"]["sha256"],"seconds":1},
                             "media_qa":{"status":"PASS","full_decode":True,"fps":30,"frames":30,
                                         "duration":"1.000000","video_sha256":vid,"frame_ledger_sha256":ledger}})
        os.utime(self.state,(old.timestamp(),old.timestamp()))
        self.put(self.base/"media-qa.json",json.loads(self.state.read_bytes())["media_qa"])
        self.make_archive()
    def put(self,path,obj):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(obj if isinstance(obj,bytes) else json.dumps(obj).encode())
        return sha(path)
    def make_archive(self):
        # A fresh archive plus real file-by-file extraction (never a source hardlink).
        from zipfile import ZipFile
        archive=self.root/"independent-archive.zip"
        with ZipFile(archive,"w") as z:
            for p in self.work.rglob("*"):
                if p.is_file() and p.name!="upload-controller.lock":
                    z.write(p,p.relative_to(self.work).as_posix())
        extract=self.root/"verified-extract"
        with ZipFile(archive) as z:
            self.assertIsNone(z.testzip())
            z.extractall(extract)
        manifest={p.relative_to(extract).as_posix():sha(p) for p in extract.rglob("*")
                  if p.is_file() and p.name!="sha256.json"}
        self.put(extract/"sha256.json",manifest)
    def test_reversible_preserves_the_real_originals_and_formal_artifacts(self):
        before=sha(self.final),sha(self.source)
        dry=quarantine(self.root,ATTEMPT)
        self.assertTrue(self.seq.is_dir());self.assertEqual(dry["mode"],"DRY_RUN")
        row=quarantine(self.root,ATTEMPT,enable=TOKEN)
        self.assertEqual((row["mode"],row["aliases"],row["freed_bytes"]),("QUARANTINED",30,0))
        self.assertGreater(row["archived_and_rechecked"],60)
        self.assertFalse(self.seq.exists())
        for k,v in self.originals.items():self.assertEqual(sha(self.original/k),v)
        self.assertEqual(before,(sha(self.final),sha(self.source)))
        restored=undo(self.root,ATTEMPT,enable=TOKEN)
        self.assertEqual(restored["mode"],"RESTORED")
        for k in self.originals:self.assertTrue((self.original/k).samefile(self.seq/k))
        self.assertEqual(before,(sha(self.final),sha(self.source)))
    def test_lock_or_late_expiry_disables_action(self):
        with controller_lock(self.work):
            with self.assertRaises(RuntimeError):quarantine(self.root,ATTEMPT,enable=TOKEN)
        os.utime(self.state,None)
        with self.assertRaisesRegex(ValueError,"interval"):
            quarantine(self.root,ATTEMPT,enable=TOKEN)
        self.assertTrue(self.seq.is_dir())
    def test_changed_archive_or_recreated_sequence_never_overwritten(self):
        archive_final=self.root/"verified-extract"/self.final.relative_to(self.work)
        original=archive_final.read_bytes();archive_final.write_bytes(b"drift")
        with self.assertRaisesRegex(ValueError,"readback"):
            quarantine(self.root,ATTEMPT,enable=TOKEN)
        self.assertTrue(self.seq.is_dir())
        archive_final.write_bytes(original)
        quarantine(self.root,ATTEMPT,enable=TOKEN)
        self.seq.mkdir()
        fresh=self.seq/"safe-prior.txt";fresh.write_bytes(b"must not overwrite")
        with self.assertRaises(FileExistsError):undo(self.root,ATTEMPT,enable=TOKEN)
        self.assertEqual(fresh.read_bytes(),b"must not overwrite")
    def test_queued_or_missing_original_vetoes_opt_in(self):
        queued=self.upload/"video-variants"/"turntable.json"
        self.put(queued,{"status":"QUEUED"})
        with self.assertRaisesRegex(ValueError,"Active"):
            quarantine(self.root,ATTEMPT,enable=TOKEN)
        self.put(queued,{"status":"FAIL"})
        self.put(self.variant,{"status":"PASS","attempt":ATTEMPT,"standalone_reference":"media/sequence"})
        with self.assertRaisesRegex(ValueError,"references scratch"):
            quarantine(self.root,ATTEMPT,enable=TOKEN)
        self.put(self.variant,{"status":"PASS","attempt":ATTEMPT})
        (self.original/"000001.png").unlink()
        with self.assertRaises((ValueError,OSError)):
            quarantine(self.root,ATTEMPT,enable=TOKEN)
        self.assertTrue(self.seq.is_dir())
    def test_opt_in_is_explicit_and_small_scope_only(self):
        with self.assertRaisesRegex(ValueError,"explicit"):
            quarantine(self.root,ATTEMPT,enable="enable")
        with self.assertRaisesRegex(ValueError,"isolated"):
            quarantine(self.work,ATTEMPT,enable=TOKEN)
        with self.assertRaisesRegex(ValueError,"Not an upload"):
            quarantine(self.root,"../x",enable=TOKEN)
        self.assertTrue(self.seq.is_dir())
