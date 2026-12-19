"""Crash after durable RESERVE, before worker launch: two clean interpreters; no Blender/real media. Snapshot is disposable."""
import json,sys,subprocess,os,queue,threading,hashlib,unittest
from pathlib import Path
import test_5in_versions as fx
def child(root,packet,old,action):
 w=root/'work';ctl=root/'ctrl';x=fx.x;O,S,A,B=fx.O,fx.S,fx.A,fx.B
 x.V1=tuple(old);x.H1=old[2];x.ID1=old[1]
 rt=fx.NS(work=w,control=ctl,scope='IVA14_FIXTURE',maintenance_error=None,config=lambda:{'budget':'PROD_ACTIVE','video':'PROD_ACTIVE'})
 rt.store=fx.Store(ctl/'facts.sqlite3',rt.scope,w);v=fx.Variants(w,queue.Queue(),None);v.runtime14=rt;v.media=lambda j,k,a,h:w/'jobs'/a/'media/movie.mp4'
 s=fx.NS(runtime14=rt,variants=v,lock=threading.RLock(),stop=threading.Event(),_public_closed=lambda:False,admission=lambda l:None,wake_video=threading.Event())
 st=dict.fromkeys(('active_uploads','active_workers','video_live','cad_pending','video_plans','cad_unfinished','video_unfinished','video_lease','cad_lease','writer_handoff_hold'),0)
 s.production_state=lambda:dict(**st,pid=os.getpid(),frozen=False,public_intake_closed=False,nonce='replacement-session')
 # Old PID cannot approve a fresh native session. Explicit new packet binds only same previously reserved attempt.
 try:x.command(s,'RESERVE',packet)
 except ValueError:pass
 else:raise AssertionError('stale PID accepted')
 fresh={**packet,'pid':os.getpid(),'boot_nonce_sha256':hashlib.sha256(b'replacement-session').hexdigest()};result=x.command(s,'RESERVE',fresh)
 if action=='first':
  assert result=='QUEUED' and v.jobs.qsize()==1 and v.jobs.get().attempt==B;fx.Runtime.open(rt,O,B,'video');assert rt.store.read('attempt',(O,B))
 else:
  assert result=='ALREADY_SCHEDULED' and v.jobs.qsize()==0
  try:fx.Runtime.open(rt,O,B,'video')
  except RuntimeError:pass
  else:raise AssertionError('second attempt opened')
 assert x.view(v)[0]==x.V1
 with rt.store._conn() as db:assert db.execute("select count(*) from attempts where j=? and a=?",(O,B)).fetchone()==(1,) and db.execute("select count(*) from ev where kind='FIVEIN_VERSION_RESERVE'").fetchone()==(1,)
class Restart(unittest.TestCase):
 def test_restart_requeues_identical_unclaimed_reserve_and_never_second_attempt(self):
  setup=fx.Test('test_no_second_attempt');setup.setUp();self.addCleanup(setup.doCleanups)
  packet=setup.packet('RESERVE');self.assertEqual(setup.reserve(),'QUEUED');before=[p.read_bytes() for p in setup.controls]
  for stage in ('first','second'):
   subprocess.run([sys.executable,'-B',__file__,'child',str(setup.w.parent),json.dumps(packet),json.dumps(setup.old),stage],check=True,timeout=20)
  self.assertEqual(before,[p.read_bytes() for p in setup.controls])
if __name__=='__main__':
 if len(sys.argv)>1 and sys.argv[1]=='child':child(Path(sys.argv[2]),json.loads(sys.argv[3]),json.loads(sys.argv[4]),sys.argv[5])
 else:unittest.main()
