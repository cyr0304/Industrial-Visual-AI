"""One bounded, local operator-only 5IN revision. No public mutation, CAD retry, or new upload."""
import hashlib,json,re,os
from datetime import datetime,timezone
from pathlib import Path
from iva14_facts import _plain,utc,canon
SRC='upload-4de63ef2eae31155'; OWNER='upload-b9cbd8b150f1e9a3'
SH='9d2bb5e94c31fd7a8f7d583a0685545b5e50d708cdaf48b99849c1004c06c14e'
ID1='ceb597865e2d1ecca63aadc9222a61c87517c0adc9b73143381edb52a65c1a11';H1='348554097320c0641c65be312ad96c393dd9cef8a822f38fbea22a0a712bc8dc';A1=OWNER+'-unified-c5988417506c'
LAY='6a59fc09349a45841b215673c591c53019ceb4b96b5c9cf1fef13e147ab3160e'
A2=OWNER+'-unified-'+hashlib.sha256(('|'.join(('5in-v2',SRC,OWNER,A1,ID1,H1,LAY))).encode()).hexdigest()[:12]
V1=(A1,ID1,H1); G='5bf244435b2ef57738477c4335d8ad457e96555faa7af72cd71b6e37235b511a'; M='93701db5bb74f344b6d88a79e6e763be18bd5050137b025f648052acb1b0da33'
PREFIX='FIVEIN_VERSION_';OPS=('RESERVE','PROMOTE','ROLLBACK')
def ck(x,msg):
 if not x:raise ValueError('5IN revision HOLD: '+msg)
def doc(p,cap=65536):
 p=Path(p);_plain(p,check_file=True);ck(0<p.stat().st_size<=cap,'document bounds')
 with p.open('rb') as f:b=f.read(cap+1)
 ck(len(b)<=cap,'document grew');return json.loads(b)
def sha(p):
 _plain(p,check_file=True)
 with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def key(scope,op):
 ck(scope in ('IVA14_FIXTURE','IVA14_PRODUCTION') and op in OPS,'scope/action')
 return hashlib.sha256(canon([scope,PREFIX+op,SRC,OWNER,A1,ID1,A2,LAY]).encode()).hexdigest()
def binds(j,a):return (j,a)==(OWNER,A2)
def pending(work):return Path(work)/'upload'/OWNER/'video-variants'/'version-staging'/(A2+'.json')
def base(rt):
 w=rt.work;old=doc(w/'upload'/OWNER/'receipt.json');src=doc(w/'upload'/SRC/'receipt.json')
 ck(old.get('id')==OWNER and old.get('viewer')==old.get('video')=='PASS' and old.get('display_name')=='IVA-HISTORY-'+SRC+'.step' and old.get('done') is True and old.get('input_sha256')==src.get('input_sha256')==SH and src.get('id')==SRC,'source identity')
 r=doc(w/'upload'/OWNER/'video-variants/unified.json');h=doc(rt.control/'history-showcase'/(SRC+'.json'))
 ck(r.get('attempt')==A1 and r.get('status')=='PASS' and (h.get('state'),h.get('source_job_id'),h.get('source_sha256'),h.get('owner_job_id'),h.get('attempt_id'),h.get('artifact_id'),h.get('sha256'))==('READY',SRC,SH,OWNER,*V1),'legacy publication changed')
def facts(rt):
 ids=tuple(key(rt.scope,k) for k in OPS)
 if hasattr(rt.store,'_conn'):
  with rt.store._conn() as c: rows=dict(c.execute('select id,body from ev where id in (?,?,?)',ids))
  return [json.loads(rows[i]) if i in rows else None for i in ids]
 return [rt.store.read('event',i) for i in ids] # independent verifier has one readonly snapshot
def facts_payload(p):
 ck(isinstance(p,dict) and set(p)=={'source','input','prior','candidate','layout','target','independent_sha'},'body')
 ck((p['source'],p['input'],p['prior'],p['candidate'],p['layout'])==(SRC,SH,list(V1),A2,LAY),'binding')
def valid_hex(x):return type(x) is str and re.fullmatch(r'[0-9a-f]{64}',x) is not None
def transaction(c,store,j,a,art,eid,k,p):
 """Inside Store's original BEGIN IMMEDIATE, so there is one durable selector; no second database or file pointer."""
 op=k[len(PREFIX):];ck(j==OWNER and eid==key(store.scope,op),'ledger identity');facts_payload(p)
 def get(s):
  rr=c.execute('select body from ev where id=?',(key(store.scope,s),)).fetchone();return json.loads(rr[0]) if rr else None
 old=c.execute('select body from attempts where j=? and a=?',(j,A1)).fetchone()
 ck(old and json.loads(old[0]).get('final_state')=='PASS','missing native old attempt')
 def native(ref):
  at,i,h=ref;oo=c.execute('select body from ev where id=?',('outbox:'+OWNER+':'+at,)).fetchone();ar=c.execute('select body from artifacts where k=? and j=? and a=?',(i,j,at)).fetchone()
  if not oo or not ar:return False
  o=json.loads(oo[0]);m=json.loads(ar[0]);r=o.get('payload',{})
  return (o.get('kind'),o.get('job_id'),o.get('attempt_id'),o.get('artifact_id'),r.get('final_sha256'),r.get('input_sha256'),r.get('writer_exit_verified'),m.get('lifecycle_state'),m.get('sha256'))==('AUDIT_PUBLICATION_READY',j,at,i,h,SH,True,'QA_PASSED',h)
 ck(native(V1),'old outbox no longer valid')
 if op=='RESERVE':
  ck(a==A1 and art==ID1 and p['target']==list(V1) and p['independent_sha'] is None and not get('PROMOTE') and not get('ROLLBACK') and not c.execute('select 1 from attempts where j=? and a=?',(j,A2)).fetchone(),'already used or mixed scope')
 elif op=='PROMOTE':
  z=p['target'];ck(isinstance(z,list) and len(z)==3 and z[0]==a==A2 and z[1]==art!=ID1 and z[2]!=H1 and all(map(valid_hex,z[1:])) and valid_hex(p['independent_sha']) and get('RESERVE') and not get('ROLLBACK'),'promotion CAS')
  acceptance(store.path.parent,store.scope,z,p['independent_sha'])
  r=c.execute('select body from attempts where j=? and a=?',(j,A2)).fetchone()
  ck(r and json.loads(r[0]).get('final_state')=='PASS' and native(z),'unpublished attempt')
 else:ck(a==A1 and art==ID1 and p['target']==list(V1) and p['independent_sha'] is None and get('PROMOTE') and get('RESERVE'),'rollback CAS')
def acceptance(control,scope,z,proof):
 rr=control/'5in-v2-independent.json';ck(sha(rr)==proof,'independent receipt replaced');ev=doc(rr)
 ck(ev==dict(schema=1,kind='5IN_INDEPENDENT_DECODE',source=SRC,owner=OWNER,attempt=A2,artifact=z[1],sha256=z[2],layout=LAY,full_av_decode=True,reader_head=packet_reader_head()),'unproven alternate read')
 visual=doc(control/'5in-v2-visual.json',8192)
 ck(visual==dict(schema=1,kind='5IN_VISUAL_APPROVAL',scope=scope,attempt=A2,sha256=z[2],artifact=z[1],layout=LAY,reviewed=True,approved_audio=True,geometry_expands_and_returns=True,mechanical_claim=False,decode_receipt_sha256=proof),'separate visual/audio review missing')
def media(v,ref):
 from showcase_history import native_target
 base(v.runtime14)
 a,i,h=ref;ck(a in (A1,A2) and valid_hex(i) and valid_hex(h),'target identity')
 if a==A1:ck(ref==V1,'wrong original')
 else:ck(i!=ID1 and h!=H1,'attempt is not a new artifact')
 _,p=native_target(v,OWNER,a,SH,h,expected_id=i)
 if a==A2:
  q=doc(p.parent/'media-qa.json',2*1024**2);s=doc(v.work/'jobs'/A2/'state.json',2*1024**2)
  cfg=s['config'];plan=cfg['showcase_plan']
  from showcase_parity import V2,BUNDLE
  ck((cfg['glb_sha256'],cfg['scene_manifest_sha256'],plan['policy'],plan.get('layout_sha256'),plan['eligible'],plan['moved'],plan['solids'])==(G,M,V2,LAY,9,9,9) and cfg['seconds']==24 and q['frames']==720 and (q['width'],q['height'],q['fps'])==(1920,1080,30),'wrong v2 geometry')
  ck(q['viewer_parity']=={'layout':LAY,'solver':BUNDLE,'frames':720,'restored':True,'full_expansion':True},'invalid viewer proof')
 return p
def selected(rt):
 r,p,b=facts(rt)
 if b:ck(p and r,'orphan rollback');return V1
 if p:ck(r,'orphan promotion');return tuple(p['payload']['target'])
 return V1
def view(v,revision=None):
 rt=v.runtime14
 current=selected(rt);ref=current
 if revision=='v1':ref=V1
 if revision=='v2':
  _,p,_=facts(rt);ck(p,'unpublished version');ref=tuple(p['payload']['target'])
 return ref,media(v,ref)
def command(sched,op,packet):
 """Only invoked inside the native singleton runtime's bounded local operator control. No public route."""
 from upload_variants import Variant,save_retry
 rt=sched.runtime14;v=sched.variants
 ck(op in OPS and set(packet)=={'schema','action','scope','owner','source','legacy','candidate','layout','target','fallback_receipt_sha','expires','pid','boot_nonce_sha256'} and packet['schema']==1 and type(packet['pid']) is int and packet['pid']==os.getpid() and packet['scope']==rt.scope and packet['owner']==OWNER and packet['source']==SRC and packet['action']==op and packet['legacy']==list(V1) and packet['candidate']==A2 and packet['layout']==LAY,'operator packet')
 ts=datetime.fromisoformat(packet['expires']);ck(ts.utcoffset()==__import__('datetime').timedelta(0) and 0<(ts-datetime.now(timezone.utc)).total_seconds()<=3600,'expired gate')
 ck(rt.config()['budget']==rt.config()['video']=='PROD_ACTIVE' and not sched._public_closed() and not sched.stop.is_set() and not rt.maintenance_error,'native hold')
 # Native order: scheduler.lock before variants.lock before SQLite write transaction.
 with sched.lock,v.lock:
  ck(isinstance(packet['target'],list) and len(packet['target'])==3,'bad revision target');before=selected(rt);seen=facts(rt);z=tuple(packet['target']);proof=packet['fallback_receipt_sha']
  if op=='RESERVE':ck(before==V1 and z==V1 and proof is None and not seen[1] and not seen[2],'old selection')
  if op=='PROMOTE':ck(before==V1 and seen[0] and not seen[1] and not seen[2] and z[0]==A2 and valid_hex(proof),'expected old selection')
  if op=='ROLLBACK':ck(before[0]==A2 and seen[1] and not seen[2] and z==V1 and proof is None,'expected new selection')
  media(v,z)
  if op=='PROMOTE':
   acceptance(rt.control,rt.scope,z,proof)
  if op=='RESERVE' and seen[0] and (A2 in v.live or rt.store.read('attempt',(OWNER,A2)) or (v.work/'jobs'/A2).exists()):return 'ALREADY_SCHEDULED'
  st=sched.production_state()
  ck(valid_hex(packet['boot_nonce_sha256']) and isinstance(st.get('nonce'),str) and st['nonce'] and hashlib.sha256(st['nonce'].encode()).hexdigest()==packet['boot_nonce_sha256'] and st.get('pid')==os.getpid() and st.get('frozen') is False and st.get('public_intake_closed') is False and all(st.get(k)==0 for k in ('active_uploads','active_workers','video_live','cad_pending','video_plans','cad_unfinished','video_unfinished','video_lease','cad_lease','writer_handoff_hold')),'native slot not idle')
  ck(not rt.store.list_resources() and not v.live and v.jobs.empty() and (op!='RESERVE' or not sched.admission('video')),'busy or native resource hold')
  if op=='RESERVE' and not seen[0]:
   ck(not pending(v.work).exists() and not (v.work/'jobs'/A2).exists() and not (v.work/'upload'/OWNER/'video-variants'/'attempts'/(A2+'.json')).exists(),'unowned existing candidate')
  body=dict(source=SRC,input=SH,prior=list(V1),candidate=A2,layout=LAY,target=list(z),independent_sha=proof)
  if not seen[OPS.index(op)]:
   rt.store.emit(dict(schema=1,scope=rt.scope,event_id=key(rt.scope,op),kind=PREFIX+op,job_id=OWNER,attempt_id=z[0],artifact_id=z[1],occurred_utc=utc(),payload=body))
  if op=='RESERVE':
   path=pending(v.work);_plain(path,check_file=True);path.parent.mkdir(exist_ok=True)
   if not path.exists():
    with path.open('x',encoding='utf8') as f:json.dump(dict(status='QUEUED',attempt=A2,kind='DEDICATED_5IN_V2',created=utc()),f);f.flush();os.fsync(f.fileno())
   ck(doc(path).get('kind')=='DEDICATED_5IN_V2' and doc(path).get('attempt')==A2 and doc(path).get('status')=='QUEUED','uncertain previous attempt')
   v.jobs.put_nowait(Variant(OWNER,'unified',A2));v.live.add(A2);sched.wake_video.set();return 'QUEUED'
  return op
def packet_reader_head():return 'efe978ca4c3c470a3e8662e5869414f6dfda7590'
def poll(sched):
 """Local control, off by default; nothing in an HTTP request can configure it."""
 rt=sched.runtime14
 for op in OPS:
  f=rt.control/('5in-'+op.lower()+'.json')
  if not f.is_file():continue
  done=rt.store.read('event',key(rt.scope,op))
  if done and op!='RESERVE':continue
  if done and (rt.store.read('attempt',(OWNER,A2)) or A2 in sched.variants.live):continue
  try:command(sched,op,doc(f,4096))
  except (ValueError,RuntimeError,KeyError,TypeError,OSError,__import__('queue').Full) as e:
   # Failed/expired request is never interpreted as approval or a new Attempt.
   note=str(e)[:140];prev=getattr(rt,'last_revision_hold',None)
   if note!=prev:sched.journal.write('video','5in_revision_held',status='HOLD',reason=note);rt.last_revision_hold=note
