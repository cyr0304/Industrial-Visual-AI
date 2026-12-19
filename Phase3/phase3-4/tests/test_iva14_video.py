import hashlib,json,os,struct,subprocess,sys,tempfile,unittest,zlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from iva14_video import VideoLifecycle,sha

def png():
    def chunk(a,b):return struct.pack(">I",len(b))+a+b+struct.pack(">I",zlib.crc32(a+b))
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",32,32,8,2,0,0,0))+chunk(b"IDAT",zlib.compress((b"\x00"+b"\x00\x64\xe0"*32)*32))+chunk(b"IEND",b"")

class Recorder:
    def __init__(self):self.events={};self.live={};self.i=0;self.deny=None
    def artifact_id(self,j,a,r):
        return hashlib.sha256(json.dumps(["TEST",j,a,r.casefold()],separators=(",",":")).encode()).hexdigest()
    def emit(self,e):
        key=e["event_id"]
        if key in self.events and self.events[key]!=e:raise ValueError("CONFLICT")
        self.events[key]=e
        return key
    def acquire_use(self,aid,owner,mode,ttl_s):
        if self.deny==aid: raise ValueError("STALE_LEASE")
        if any(k==aid and (m=="write" or mode=="write") for k,m in self.live.values()):raise ValueError("CONFLICT")
        self.i+=1;tok=str(self.i);self.live[tok]=(aid,mode);return tok
    def release_use(self,t):del self.live[t]

@unittest.skipUnless(os.name=="nt","native NTFS identity required")
class VideoTests(unittest.TestCase):
    def setUp(self):
        tmp=Path(__file__).resolve().parents[1]/"work"
        self.t=tempfile.TemporaryDirectory(dir=tmp)
        self.addCleanup(self.t.cleanup)
        self.work=Path(self.t.name);self.job="upload-1111111111111111"
        self.make("111111111111")
    def make(self,suffix):
        self.store=Recorder()
        self.b=VideoLifecycle(self.store,"TEST",self.work,self.job,self.job+"-showcase-"+suffix,"owner@processbirth")
        self.folder=self.b.target/("0"*64);self.folder.mkdir(parents=True)
    def write(self,p,role,data,deps=()):
        self.b.begin(p,role,deps);p.write_bytes(data);self.b.end(p)
        return p
    def test_native_encode_decode(self):
        bins=os.environ.get("IVA14_TEST_FFMPEG_BIN")
        if not bins:self.skipTest("set isolated-test binaries path for real small decode")
        inputs=self.folder/"frames-000001";inputs.mkdir()
        files=[self.write(inputs/f"{i:06d}.png","FRAME",png()) for i in range(1,5)]
        ledger=self.write(self.folder/"frames.json","FRAME_LEDGER",json.dumps({str(p.relative_to(self.folder)):sha(p) for p in files}).encode(),files)
        media=self.folder/"media";media.mkdir();part=media/"review.part.mp4";out=self.folder/"review.mp4"
        self.b.begin(part,"FFMPEG_TEMP",files)
        ffmpeg=str(Path(bins)/"ffmpeg.exe");ffprobe=str(Path(bins)/"ffprobe.exe")
        with self.b.use(files,"ffmpeg"):
            subprocess.run([ffmpeg,"-v","error","-xerror","-framerate","30","-i",str(inputs/"%06d.png"),"-frames:v","4","-threads","1","-c:v","libx264","-pix_fmt","yuv420p","-movflags","+faststart",str(part)],check=True,timeout=20)
        self.b.end(part)
        with self.b.use((part,),"decode-and-ffprobe"):
            subprocess.run([ffmpeg,"-v","error","-xerror","-i",str(part),"-map","0:v:0","-f","null","-"],check=True,timeout=20)
            stream=json.loads(subprocess.check_output([ffprobe,"-v","error","-count_frames","-show_streams","-of","json",str(part)],timeout=20))["streams"][0]
        self.assertEqual((int(stream["nb_read_frames"]),stream["r_frame_rate"],stream["codec_name"]),(4,"30/1","h264"))
        qa=self.write(self.folder/"media-qa.json","QA",json.dumps(dict(status="PASS",frames=4,full_decode=True,video_sha256=sha(part),frame_ledger_sha256=sha(ledger))).encode(),(part,ledger))
        self.b.begin(out,"MP4",[part,qa]);part.rename(out); self.b.end(out)
        for flag in [False,True]:
            if not flag:
                with self.assertRaisesRegex(ValueError,"decode"):
                    self.b.verify_publication(out,qa,ledger,files,decode_ok=False,decode_stage=None)
                continue
            self.assertEqual(self.b.verify_publication(out,qa,ledger,files,decode_ok=True,decode_stage={"status":"PASS","ended":"test-after-native-completion"}),sha(out))
        self.b.finish("PASS",writers_exited=True)
        self.assertFalse(self.store.live)
        self.assertIn("ATTEMPT_FINISH",[r["kind"] for r in self.store.events.values()])
        self.assertFalse(any(r["kind"] in {"ARTIFACT_QUARANTINE_ELIGIBLE","ARTIFACT_PURGED"} for r in self.store.events.values()))
    def test_sqlite_and_native_combined(self):
        # Once branches are combined the ordinary import is enough; during parallel
        # implementation point PYTHONPATH to the independent Forge source tree.
        try:from iva14_facts import Store
        except ImportError:self.skipTest("shared Forge store not merged")
        import sqlite3
        from contextlib import closing
        real=Store(self.work/"db"/"facts.sqlite3","IVA14_ISOLATED",self.work)
        self.b.store=real; self.b.scope="IVA14_ISOLATED"
        self.b.event("JOB_OPEN",{"kind":"VIDEO","input_ref":"fixture:test"})
        self.b.event("ATTEMPT_OPEN",{"worker_pid":os.getpid(),"process_birth":real.owner,"stage":"OPEN"})
        # Existing test assertions inspect capture state without replacing the real store API.
        class View:
            @property
            def events(s):
                with closing(sqlite3.connect(real.path)) as db: return {k:json.loads(v) for k,v in db.execute("SELECT id,body FROM ev")}
            @property
            def live(s):
                with closing(sqlite3.connect(real.path)) as db: return dict(db.execute("SELECT token,owner FROM uses"))
        self.store=View()
        self.test_native_encode_decode()
        self.assertEqual(real.read("attempt",(self.job,self.b.attempt))["final_state"],"PASS")
        _,entry=next((p,r) for p,r in self.b.records.items() if r[0]=="MP4")
        key=next(self.b.key(p) for p,r in self.b.records.items() if r[0]=="MP4")
        self.assertEqual(real.read("artifact",key)["lifecycle_state"],"QA_PASSED")
        self.assertEqual(real.retention(key)["decision"],"KEEP")
        with closing(sqlite3.connect(real.path)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(),("ok",))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM uses").fetchone(),(0,))
            self.assertGreaterEqual(db.execute("SELECT COUNT(*) FROM deps").fetchone()[0],8)
    def test_stale_inputs_and_cleanup(self):
        a=self.write(self.folder/"a","RENDER_SCRIPT",b"a")
        b=self.write(self.folder/"b","VIDEO_CONFIG",b"b")
        self.store.deny=self.b.key(b)
        with self.assertRaisesRegex(ValueError,"STALE_LEASE"):
            with self.b.use([a,b],"renderer"):self.fail("stale lease")
        self.assertEqual(self.store.live,{})
        a.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"HASH_MISMATCH"):
            with self.b.use([a],"renderer"):self.fail("mutated")
    def test_exact_missing_frame_plan(self):
        chunks=self.folder/"frames-000001";chunks.mkdir()
        one=chunks/"000001.png";two=chunks/"000002.png";three=chunks/"000003.png"
        for p in (one,two,three):p.write_bytes(png())
        ledger=self.folder/"frames.json";ledger.write_text(json.dumps({str(p.relative_to(self.folder)):sha(p) for p in (one,two,three)}))
        two.rename(chunks/"saved-two");three.write_bytes(b"changed")
        self.assertEqual(self.b.missing_frames(ledger,3),{"missing":[2],"changed":[3],"expected":3,"attempt_id":self.b.attempt})
    def test_no_publication_before_decode(self):
        self.b.stage("render-000001")
        self.b.stage("render-000001")
        self.assertEqual(len(self.store.events),1)
        with self.assertRaisesRegex(ValueError,"incomplete"):self.b.finish("PASS")
        self.b.finish("FAIL","controlled test",writers_exited=True)
    def test_independent_retry_and_paths(self):
        old=self.write(self.folder/"part","FFMPEG_TEMP",b"failure-evidence");saved=sha(old)
        self.b.finish("FAIL","encoder",writers_exited=True)
        self.make("222222222222")
        with self.assertRaisesRegex(ValueError,"CONFLICT"):self.b.begin(old,"MP4")
        self.assertEqual(sha(old),saved)
        with self.assertRaisesRegex(ValueError,"PROTECTED"):self.b.source(old,"QA",saved)
    def test_alias_rejected(self):
        p=self.folder/"frame.png";alias=self.folder/"else.png"
        self.b.begin(p,"FRAME");p.write_bytes(png());os.link(p,alias)
        with self.assertRaisesRegex(ValueError,"hardlink"):self.b.end(p)
        self.b.finish("FAIL","alias",writers_exited=True)
    def test_input_provenance(self):
        cad=self.work/"cad"/self.job;cad.mkdir(parents=True);src=cad/"in.step";src.write_bytes(b"test")
        self.b.source(src,"STEP",sha(src))
        kinds=[x["kind"] for x in self.store.events.values()]
        self.assertEqual(kinds,["ARTIFACT_CREATED"])
        with self.b.use([src],"read"):self.assertEqual(len(self.store.live),1)
    def test_unclosed_writer(self):
        x=self.folder/"aborted";self.b.begin(x,"LOG");x.write_bytes(b"partial")
        self.b.finish("FAIL","writer unconfirmed",writers_exited=False)
        self.assertEqual(len(self.store.live),1)
        self.assertEqual(x.read_bytes(),b"partial")
if __name__=="__main__":unittest.main()

