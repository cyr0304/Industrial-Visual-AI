"""Explicit evidence-only, same-owner post-failure final comparison. No CAD runs, status edits, queues, or HTTP entrypoint.
A dedicated event type, not a synthetic ATTEMPT_FINISH or generic PASS. Deliberately scoped to the reviewed 2IN case.
"""
import hashlib, json
from pathlib import Path
JOB='upload-65891206ff303c6b'; ATT='cad-2'; SCOPE='IVA14_PRODUCTION'
ORIGIN='upload-90e560192ddd7cbe'; SOURCE='e4d01583f3d6beea830405830f813fb5382be12172ad57a918c0b1ad54105f9d'
STATE='95ba19da7794452d382776f90a613d5fd274dfa1760461ac27926ca08a0a3bb2'; RECEIPT='ef7da127e23b447d0d9af0f8c29215bce80e5decb1a078fd7b87e79e2e81a626'
GOLD='0cb3b3e39a543c7b1bfe51598d55673fcfd937222972e8dbc332a6140a12b46c'; GOLD_PATH='outputs/phase3-1-r1/glb/cad-981f1f43e4529790.glb'
KIND='CAD_OUTPUT_RECONCILED'
def proof_id(scope):
 require(scope in (SCOPE,'IVA14_FIXTURE'),'wrong scope');return hashlib.sha256((KIND+':'+scope+':'+JOB+':'+ATT+':'+STATE).encode()).hexdigest()
PATHS={'manifest':'qa/scene-manifest.json','blend':'blender/model.blend','glb':'export/model.glb','glb_qa':'qa/glb-qa.json','reopen':'export/blender-reopen.json','source_qa':'geometry/source-qa.json'}
def require(x,text):
 if not x:raise ValueError('CAD_ARTIFACT_RECONCILIATION_HOLD: '+text)
SIZES={'manifest':366855,'blend':2181499,'glb':2027052,'glb_qa':25222,'reopen':1989,'source_qa':6356}
def read(p,*,max_bytes=4*1024*1024,size=None):
 import os,stat
 for q in (p,*p.parents):
  s=q.lstat();require(not q.is_symlink() and not (getattr(s,'st_file_attributes',0)&1024),'link')
 st=p.stat();require(stat.S_ISREG(st.st_mode) and 0<=st.st_size<=max_bytes and (size is None or st.st_size==size),'file length')
 ident=lambda z:(z.st_dev,z.st_ino,z.st_size,z.st_mtime_ns,getattr(z,'st_birthtime_ns',None))
 with p.open('rb') as f:
  require(ident(os.fstat(f.fileno()))==ident(st),'identity changed')
  data=f.read(st.st_size+1);require(len(data)==st.st_size and ident(os.fstat(f.fileno()))==ident(st),'unstable file')
 require(ident(p.stat())==ident(st),'replaced file')
 return data
def digest(b):return hashlib.sha256(b).hexdigest()
def doc(b):return json.loads(b.decode('utf-8-sig'))
def verify_files(work):
 w=Path(work);require(w.is_absolute(),'work not absolute');c=w/'cad'/JOB;u=w/'upload'/JOB
 state=read(c/'state.json',size=4302);receipt=read(u/'receipt.json',size=1319)
 require(digest(state)==STATE and digest(receipt)==RECEIPT,'archived state/receipt did not match approved original bytes')
 s=doc(state);r=doc(receipt)
 require(r['id']==JOB and r['input_sha256']==s['input_sha256']==SOURCE and r['done'] is True and r['viewer']=='FAIL' and r['video']=='BLOCKED' and r['cad_attempt']==2 and r['cad_manual_retries']==1 and r['local_processing'] is True and r['display_mode']=='unified','wrong native terminal')
 require(s['status']=='FAIL' and s['reason']=="[Errno 2] No such file or directory: 'X:\\\\IVA_EXAMPLE_DATA\\\\Production\\\\Release\\\\IVA04-14\\\\Phase3\\\\outputs\\\\phase3-1-r1\\\\glb\\\\cad-981f1f43e4529790.glb'" and 'baseline_comparison' not in s,'not approved final-comparison-only failure')
 require(set(s['stages'])=={'receive','audit','geometry','blender','export','qa'} and all(x.get('status')=='PASS' for x in s['stages'].values()),'unfinished stage')
 require(digest(read(u/'input.step',size=2623016))==digest(read(c/'receive/input.step',size=2623016))==digest(read(w/'upload'/ORIGIN/'input.step',size=2623016))==SOURCE,'source mismatch');m=doc(read(c/'receive/source.json',size=1169));require(m['reference_baseline'] is True and m['input_id']=='cad-'+SOURCE[:16] and m['sha256']==SOURCE,'source identity')
 require(set(s['artifacts'])==set(PATHS),'artifact set');hs={}
 for k,p in PATHS.items():
  a=s['artifacts'][k];require(a['path']==p,'unsafe artifact path');b=read(c/p,size=SIZES[k]);hs[k]=digest(b);require(hs[k]==a['sha256'],'changed '+k)
  if k in ('glb_qa','reopen'):require(doc(b)['status']=='PASS',k)
  if k=='source_qa':
   checks=doc(b);require(len(checks)==7 and all(i.get('status')=='PASS' for i in checks.values()),'source QA')
  if k=='manifest':require(doc(b)['input_sha256']==SOURCE,'manifest identity')
 require(hs['glb']==digest(read(w.parents[2]/GOLD_PATH,size=SIZES['glb']))==GOLD,'R1 comparison failed')
 return {'schema':1,'origin':ORIGIN,'job':JOB,'cad_attempt':ATT,'cad_native_status':'FAIL','decision':'VERIFIED_FINAL_REFERENCE_COMPARISON','source_sha256':SOURCE,'failed_cad_state_sha256':STATE,'failed_receipt_sha256':RECEIPT,'gold_glb_sha256':GOLD,'artifact_hashes':hs,'template':'unified','CAD3':False,'new_upload':False,'media_published':False}
def validate_for_append(db,store,j,a,art,eid,p):
 require((j,a,art,eid)==(JOB,ATT,None,proof_id(store.scope)),'foreign identity')
 # Direct emit must also fail without complete ordinary, offline or genuinely frozen maintenance evidence.
 require((store.work/'iva-production-frozen').is_file() and read(store.work/'iva-production-frozen',size=0)==b'','maintenance freeze required')
 job=db.execute('select body from jobs where j=?',(JOB,)).fetchone();require(job,'no native job');job=doc(job[0].encode())
 require(job['scope']==store.scope and job.get('finished_utc') and job['final_state']=='FAIL' and job['current_attempt']==ATT and job['receipt_sha256']==RECEIPT,'unsealed native job')
 attempts=[json.loads(z[0]) for z in db.execute('select body from attempts where j=?',(JOB,))]
 require(len(attempts)==2 and {i['attempt_id'] for i in attempts}=={'cad-1',ATT} and all(i['scope']==store.scope and i['lane']=='cad' and i['final_state']=='FAIL' and i['finished_utc'] for i in attempts),'ineligible native attempts')
 rr=[json.loads(z[0]) for z in db.execute('select body from resources where j=?',(JOB,))]
 require(len(rr)==2 and {i['attempt_id'] for i in rr}=={'cad-1',ATT} and all(i.get('writers_exited') is True and i.get('active') is False and i.get('lane')=='CAD' for i in rr),'writers not fenced')
 for sql in ('select 1 from resources where active=1','select 1 from uses',"select 1 from intents where state='PENDING'"):
  require(db.execute(sql).fetchone() is None,'active reservation/use/intent')
 for z in db.execute("select body from ev where kind='JOB_FINISH' and json_extract(body,'$.job_id')=? and json_extract(body,'$.attempt_id')=?",(JOB,ATT)):
  v=json.loads(z[0]);require(v['payload']['final_state']=='FAIL' and v['payload']['receipt_sha256']==RECEIPT,'wrong terminal record');break
 else:require(False,'no immutable terminal record')
 require(p==verify_files(store.work),'proof does not match live input')
def append_or_replay(store,when):
 """For explicitly approved, authenticated maintenance invocation only; no entrypoint enabled by this patch."""
 ID=proof_id(store.scope)
 observed=verify_files(store.work)
 prev=store.read('event',ID)
 if prev is not None:
  require((prev['kind'],prev['job_id'],prev['attempt_id'],prev['payload'])==(KIND,JOB,ATT,observed),'conflicting event')
  return {'event_id':ID,'added':False}
 store.emit({'schema':1,'scope':store.scope,'event_id':ID,'kind':KIND,'job_id':JOB,'attempt_id':ATT,'artifact_id':None,'occurred_utc':when,'payload':observed})
 return {'event_id':ID,'added':True}

VIDEO_KIND='CAD_RECONCILED_VIDEO_AUTHORIZED'
def ticket(scope):return digest((VIDEO_KIND+':'+proof_id(scope)).encode())
def video_attempt(scope):return JOB+'-unified-'+ticket(scope)[:12]
def permit_payload(scope):
 return {'evidence':proof_id(scope),'source':SOURCE,'state':STATE,'receipt':RECEIPT,'template':'unified','video_attempt':video_attempt(scope),'max_submissions':1,'delete_or_reset':False}
def validate_video_grant(db,store,j,a,art,eid,p):
 require((j,a,art,eid,p)==(JOB,ATT,None,ticket(store.scope),permit_payload(store.scope)),'wrong video grant')
 ev=db.execute('select body from ev where id=?',(proof_id(store.scope),)).fetchone();require(ev,'no comparison evidence')
 e=json.loads(ev[0]);require((e['scope'],e['kind'],e['job_id'],e['attempt_id'])==(store.scope,KIND,JOB,ATT),'wrong comparison evidence')
 validate_for_append(db,store,j,a,art,proof_id(store.scope),e['payload'])
 require(not (store.work/'upload'/JOB/'video-variants/unified.json').exists() and not (store.work/'jobs'/video_attempt(store.scope)).exists(),'unexpected prior video')
def authorize_one(store,when):
 """Second, independently approved maintenance action. Declaring comparison evidence alone never enables any video."""
 sid=store.scope;eid=ticket(sid);p=permit_payload(sid);e=store.read('event',eid)
 if e is not None:
  require(e['kind']==VIDEO_KIND and e['job_id']==JOB and e['attempt_id']==ATT and e['payload']==p,'conflicting grant')
  return {'event_id':eid,'added':False}
 store.emit({'schema':1,'scope':sid,'event_id':eid,'kind':VIDEO_KIND,'job_id':JOB,'attempt_id':ATT,'artifact_id':None,'occurred_utc':when,'payload':p})
 return {'event_id':eid,'added':True}
def effective(store,job,template,*,attempt=None):
 if job!=JOB or template!='unified' or not store:return False
 try:
  sid=store.scope
  if attempt is not None and attempt!=video_attempt(sid):return False
  g=store.read('event',ticket(sid));e=store.read('event',proof_id(sid))
  if not(g and e):return False
  for evt,kind,eid in ((g,VIDEO_KIND,ticket(sid)),(e,KIND,proof_id(sid))):
   if (evt.get('event_id'),evt.get('scope'),evt.get('kind'),evt.get('job_id'),evt.get('attempt_id'))!=(eid,sid,kind,JOB,ATT):return False
  if g['payload']!=permit_payload(sid) or e['payload']!=verify_files(store.work):return False
  # Both original failed CAD outcomes must still be present and unchanged even after the new video becomes terminal.
  for a in ('cad-1',ATT):
   rec=store.read('attempt',(JOB,a))
   if not rec or (rec['scope'],rec['lane'],rec['final_state'])!=(sid,'cad','FAIL') or not rec.get('finished_utc'):return False
  return True
 except (OSError,ValueError,TypeError,KeyError,RuntimeError):return False
