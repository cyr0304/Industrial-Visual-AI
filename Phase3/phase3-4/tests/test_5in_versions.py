"""Isolated black-box protocol tests. Media bytes are explicitly synthetic; no renderer, server, live DB or source asset."""
import hashlib,json,os,queue,sys,tempfile,threading,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from datetime import datetime,timezone,timedelta
from concurrent.futures import ThreadPoolExecutor
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'src'),str(Path(__file__).resolve().parents[2]/'tools/orchestrator')]
import iva14_5in_versions as x
from iva14_facts import Store,utc,canon
from iva14_runtime import Runtime
from showcase_history import projection
from showcase_parity import V2,BUNDLE
from upload_variants import Variants
O,S,A,B=x.OWNER,x.SRC,x.A1,x.A2
def put(p,d):
 p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(d),encoding='utf8')
class Test(unittest.TestCase):
 def setUp(self):
  t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);w=Path(t.name)/'work';ctl=w.parent/'ctrl'; self.w=w;self.ctl=ctl
  rt=NS(scope='IVA14_FIXTURE',work=w,control=ctl,maintenance_error=None,config=lambda:{'budget':'PROD_ACTIVE','video':'PROD_ACTIVE'})
  rt.store=Store(ctl/'facts.sqlite3',rt.scope,w); self.rt=rt
  self.v=v=Variants(w,queue.Queue(),None);v.runtime14=rt
  st={k:0 for k in ('active_uploads','active_workers','video_live','cad_pending','video_plans','cad_unfinished','video_unfinished','video_lease','cad_lease','writer_handoff_hold')}
  self.st=dict(**st,pid=os.getpid(),frozen=False,public_intake_closed=False,nonce='unit-test-nonce')
  self.s=NS(runtime14=rt,variants=v,_public_closed=lambda:False,stop=threading.Event(),lock=threading.RLock(),production_state=lambda:self.st,admission=lambda lane:None,wake_video=threading.Event())
  self.controls=(w/'upload'/O/'receipt.json',w/'upload'/S/'receipt.json',w/'upload'/O/'video-variants/unified.json',ctl/'history-showcase'/(S+'.json'))
  put(self.controls[0],dict(id=O,done=True,viewer='PASS',video='PASS',display_mode='unified',display_name='IVA-HISTORY-'+S+'.step',input_sha256=x.SH))
  put(self.controls[1],dict(id=S,display_mode='standard',input_sha256=x.SH))
  put(self.controls[2],dict(attempt=A,status='PASS'))
  with rt.store._tx() as c:c.execute('INSERT INTO jobs VALUES (?,?)',(O,canon(dict(job_id=O,current_attempt=A,finished_utc=utc(),status='PASS'))))
  self.old=self.seed(A);self.new=None
  for field,val in [('H1',self.old[2]),('ID1',self.old[1]),('V1',self.old)]:
   m=patch.object(x,field,val);m.start();self.addCleanup(m.stop)
  put(self.controls[3],dict(schema=1,source_job_id=S,state='READY',source_sha256=x.SH,owner_job_id=O,attempt_id=A,artifact_id=self.old[1],sha256=self.old[2],archival_count=4))
  self.baseline=[p.read_bytes() for p in self.controls]
  # Replace the codec/duration reader only. Native outbox, terminal, artifact identity, QA/ledger/MP4 hashes + geometry proof are all real checks.
  v.media=lambda j,k,a,h:w/'jobs'/a/'media/movie.mp4' if j==O and k=='unified' and h==x.SH else None
 def seed(self,a):
  d=self.w/'jobs'/a/'media';d.mkdir(parents=True)
  p=d/'movie.mp4';p.write_bytes(('SYNTHETIC-FIXTURE-'+a).encode())
  h=x.sha(p);f={'final_rel':p.relative_to(self.w).as_posix(),'final_sha256':h,'writer_exit_verified':True,'input_sha256':x.SH,'template':'unified','verified_utc':utc()}
  proof={'layout':x.LAY,'solver':BUNDLE,'frames':720,'restored':True,'full_expansion':True}
  cfg=dict(product_id=O,seconds=24,glb_sha256=x.G,scene_manifest_sha256=x.M,showcase_plan=dict(policy=V2,layout_sha256=x.LAY,eligible=9,moved=9,solids=9))
  put(d.parent/'state.json',dict(status='PASS',candidate='media/movie.mp4',job=a,config=cfg))
  for name,fn,data in [('qa','media-qa.json',dict(width=1920,height=1080,frames=720,fps=30,viewer_parity=proof)),('ledger','frames.json',dict(unit_fixture=True))]:
   o=d/fn;put(o,data);f[name+'_rel']=o.relative_to(self.w).as_posix();f[name+'_sha256']=x.sha(o)
  store=self.rt.store;k=store.artifact_id(O,a,f['final_rel']);e=dict(kind='AUDIT_PUBLICATION_READY',job_id=O,attempt_id=a,artifact_id=k,payload=f)
  with store._tx() as c:
   c.execute('INSERT OR REPLACE INTO attempts VALUES (?,?,?)',(O,a,canon(dict(job_id=O,attempt_id=a,finished_utc=utc(),final_state='PASS',lane='video'))))
   c.execute('INSERT INTO artifacts(k,j,a,path,ver,body) VALUES(?,?,?,?,?,?)',(k,O,a,f['final_rel'],1,canon(dict(job_id=O,attempt_id=a,lifecycle_state='QA_PASSED',sha256=h))))
   c.execute('INSERT INTO ev VALUES (?,?,?,?)',('outbox:'+O+':'+a,e['kind'],canon(e),'{}'))
  return (a,k,h)
 def get(self):
  return projection(self.v,S,{'variants':[]})['showcase_migration']
 def packet(self,op,z=None):
  z=z or self.old;return dict(schema=1,action=op,scope=self.rt.scope,owner=O,source=S,legacy=list(self.old),candidate=B,layout=x.LAY,target=list(z),pid=os.getpid(),boot_nonce_sha256=hashlib.sha256(b'unit-test-nonce').hexdigest(),expires=(datetime.now(timezone.utc)+timedelta(minutes=10)).isoformat(),fallback_receipt_sha=None)
 def runop(self,op,z=None,**kw):
  return x.command(self.s,op,{**self.packet(op,z),**kw})
 def reserve(self):return self.runop('RESERVE')
 def prep(self):
  self.reserve();item=self.v.jobs.get_nowait();self.assertEqual(item.attempt,B);self.v.live.remove(B);self.v.jobs.task_done()
  Runtime.open(self.rt,O,B,'video')
  self.new=self.seed(B)
  put(x.pending(self.w),dict(attempt=B,status='PASS',kind='DEDICATED_5IN_V2'))
  self.assertTrue(Runtime.promote(self.rt,self.v,O,B,replay=True))
  receipt=dict(schema=1,kind='5IN_INDEPENDENT_DECODE',source=S,owner=O,attempt=B,artifact=self.new[1],sha256=self.new[2],layout=x.LAY,full_av_decode=True,reader_head=x.packet_reader_head())
  p=self.ctl/'5in-v2-independent.json';put(p,receipt);digest=x.sha(p)
  put(self.ctl/'5in-v2-visual.json',dict(schema=1,kind='5IN_VISUAL_APPROVAL',scope=self.rt.scope,attempt=B,sha256=self.new[2],artifact=self.new[1],layout=x.LAY,reviewed=True,approved_audio=True,geometry_expands_and_returns=True,mechanical_claim=False,decode_receipt_sha256=digest));return digest
 def test_original_works_and_unknown_v2_denied(self):
  self.assertEqual(self.get()['artifact']['sha256'],self.old[2]);self.assertTrue(self.get()['artifact']['video_url'].endswith('/v1.mp4'))
  with self.assertRaises(ValueError):x.view(self.v,'v2')
 def test_hold_busy_and_identity(self):
  for k,val in [('pid',0),('source','upload-0000000000000001'),('owner',S),('scope','IVA14_PRODUCTION'),('candidate',A),('layout','0'*64),('boot_nonce_sha256','a'*64),('target',[]),('legacy',['wrong'])]:
   with self.subTest(k=k),self.assertRaises(ValueError):self.runop('RESERVE',**{k:val})
  for k in ('active_workers','cad_pending','video_live','video_lease'):
   self.st[k]=1
   with self.assertRaises(ValueError):self.reserve()
   self.st[k]=0
  self.assertFalse(any(x.facts(self.rt)))
 def test_native_resource_pressure(self):
  self.s.admission=lambda _: {'hold':'INSUFFICIENT'}
  with self.assertRaises(ValueError):self.reserve()
  self.assertFalse(any(x.facts(self.rt)))
 def test_no_second_attempt(self):
  self.assertEqual('QUEUED',self.reserve());self.assertEqual('ALREADY_SCHEDULED',self.reserve())
  self.assertEqual(self.v.jobs.qsize(),1);self.assertEqual(self.get()['artifact']['attempt_id'],A)
 def test_orphan_staging_no_overwrite(self):
  put(x.pending(self.w),{'unowned':'DO NOT OVERWRITE'})
  with self.assertRaises(ValueError):self.reserve()
  self.assertFalse(any(x.facts(self.rt)));self.assertEqual(x.doc(x.pending(self.w)),{'unowned':'DO NOT OVERWRITE'})
 def test_native_http_immutable_across_switch(self):
  from http.server import ThreadingHTTPServer
  from urllib.request import urlopen,Request
  from urllib.error import HTTPError
  from upload_server import Handler
  srv=ThreadingHTTPServer(('127.0.0.1',0),Handler);srv.variants=self.v
  thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
  def read(url):
   with urlopen(Request('http://127.0.0.1:'+str(srv.server_port)+url,headers={'Range':'bytes=0-'}),timeout=3) as f:
    self.assertEqual(f.status,206);return hashlib.sha256(f.read()).hexdigest()
  try:
   card1=self.get()['artifact']
   with self.assertRaises(HTTPError) as error:read(card1['video_url'].replace('/v1.mp4','/v2.mp4'))
   self.assertEqual(error.exception.code,404);self.assertEqual(read(card1['video_url']),self.old[2])
   proof=self.prep();self.runop('PROMOTE',self.new,fallback_receipt_sha=proof);card2=self.get()['artifact']
   self.assertEqual(read(card1['video_url']),self.old[2]);self.assertEqual(read(card2['video_url']),self.new[2])
   self.assertEqual(read('/tasks/'+O+'/video-variants/unified.mp4'),self.new[2])
   self.runop('ROLLBACK');self.assertEqual(read(card2['video_url']),self.new[2]);self.assertEqual(read('/tasks/'+O+'/video-variants/unified.mp4'),self.old[2])
  finally:srv.shutdown();srv.server_close();thread.join()
 def test_unknown_cannot_use_staging(self):
  put(x.pending(self.w),dict(attempt=B,status='QUEUED',kind='DEDICATED_5IN_V2'))
  with self.assertRaises(RuntimeError):Runtime.open(self.rt,O,B,'video')
 def test_failed_render_preserves_v1_and_prior_pointer(self):
  self.reserve();item=self.v.jobs.get_nowait();self.v.eligibility=lambda *_:(_ for _ in ()).throw(ValueError('fixture render fails'))
  finish=Runtime.open(self.rt,O,B,'video');self.assertEqual('FAIL',self.v.process(item));finish('ATTEMPT_FINISH',dict(final_state='FAIL'));Runtime._settle_completed_jobs(self.rt);self.assertEqual(('PASS','FAIL'),tuple(self.rt.store.read('job',O)[k] for k in ('final_state','revision_terminal')));self.assertEqual('ALREADY_SCHEDULED',self.reserve())
  self.assertEqual(self.old[2],self.get()['artifact']['sha256']);self.assertEqual(self.baseline,[p.read_bytes() for p in self.controls])
 def test_promote_rollback_and_immutable_urls(self):
  att=self.prep();self.assertEqual(A,self.get()['artifact']['attempt_id']);self.assertEqual('PROMOTE',self.runop('PROMOTE',self.new,fallback_receipt_sha=att))
  card=self.get()['artifact'];self.assertTrue(card['video_url'].endswith('/v2.mp4'));self.assertEqual(card['sha256'],x.sha(self.v.video(O,'unified')))
  self.assertEqual('ROLLBACK',self.runop('ROLLBACK'));self.assertEqual(self.old[2],self.get()['artifact']['sha256'])
  self.assertEqual(card['sha256'],x.sha(x.view(self.v,'v2')[1]));self.assertEqual(self.baseline,[p.read_bytes() for p in self.controls])
  with self.assertRaises(ValueError):self.runop('PROMOTE',self.new,fallback_receipt_sha=att)
 def test_cas_race(self):
  att=self.prep()
  def race(_):
   try:return self.runop('PROMOTE',self.new,fallback_receipt_sha=att)
   except ValueError:return 'REFUSED'
  with ThreadPoolExecutor(max_workers=4) as pool:out=list(pool.map(race,range(4)))
  self.assertCountEqual(out,['PROMOTE','REFUSED','REFUSED','REFUSED']);self.assertEqual(self.new[2],self.get()['artifact']['sha256'])
 def test_two_independent_connections_selector_and_stale_link(self):
  att=self.prep();s2=NS(**vars(self.s));s2.lock=threading.RLock();v2=Variants(self.w,queue.Queue(),None);s2.variants=v2
  rt=NS(**vars(self.rt));rt.store=Store(self.ctl/'facts.sqlite3',rt.scope,self.w);s2.runtime14=rt;v2.runtime14=rt;v2.media=self.v.media
  old_card=self.get()['artifact']
  def worker(s):
   try:return x.command(s,'PROMOTE',{**self.packet('PROMOTE',self.new),'fallback_receipt_sha':att})
   except (RuntimeError,ValueError):return 'REFUSED'
  with ThreadPoolExecutor(max_workers=2) as pool:self.assertCountEqual(list(pool.map(worker,(s2,self.s))),['PROMOTE','REFUSED'])
  self.assertEqual(old_card['sha256'],x.sha(x.view(v2,'v1')[1]));self.assertEqual(self.new[2],x.sha(x.view(v2)[1]))
 def test_separate_visual_and_audio_approval_required(self):
  att=self.prep();p=self.ctl/'5in-v2-visual.json';row=x.doc(p)
  for k,z in [('approved_audio',False),('mechanical_claim',True),('reviewed',False),('sha256','a'*64)]:
   put(p,{**row,k:z})
   with self.assertRaises(ValueError):self.runop('PROMOTE',self.new,fallback_receipt_sha=att)
   self.assertEqual(self.old[2],self.get()['artifact']['sha256'])
 def test_geometry_and_qualification(self):
  att=self.prep();p=self.w/'jobs'/B/'state.json';s=x.doc(p);s['config']['showcase_plan']['moved']=8;put(p,s)
  with self.assertRaises(ValueError):self.runop('PROMOTE',self.new,fallback_receipt_sha=att)
  self.assertEqual(self.get()['artifact']['attempt_id'],A)
 def test_fake_attestation_and_artifact(self):
  att=self.prep()
  for z,proof in [(self.new,'a'*64),((B,self.old[1],self.new[2]),att),((B,self.new[1],self.old[2]),att)]:
   with self.assertRaises(ValueError):self.runop('PROMOTE',z,fallback_receipt_sha=proof)
  self.assertEqual(A,self.get()['artifact']['attempt_id'])
if __name__=='__main__':unittest.main()
