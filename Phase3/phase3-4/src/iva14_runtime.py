"""Bindings for verified 5340 release; no HTTP write endpoint for operator switches."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import RLock,Thread
import json,os,re,secrets,shutil,time,uuid
from iva14_facts import Store,FactError,utc,birth,_plain
from iva14_budget import Budget,native_features
from dual_disk_budget import Lane,Bytes,GIB
from production_gate_adapter import ActiveLease,active_stage_gate,WorkerGateRequired
current=ContextVar('iva14_native_attempt',default=None)
PROD=Path(r'X:\IVA_EXAMPLE_DATA\Production\Release\IVA04-14')
REHEARSAL=Path(r'X:\IVA-SAMPLE-INTEGRATION\rehearsal')
REBUILD=Path(r'X:\IVA-SAMPLE-RENDER')
def verify_rehearsal(source,work,port):
    from production_gate_adapter import _verify_path,_volume_profile,PROFILE
    base=REBUILD if port==5391 else REHEARSAL
    sr=base/'release/Phase3/phase3-4/src';w=sr.parent/'work/A'
    if port not in (5386,5391) or os.name!='nt' or _verify_path(sr,source)!=sr or _verify_path(w,work)!=w or _volume_profile(w)!=PROFILE['profile']:raise WorkerGateRequired('unverified rehearsal scope')
STATE=Path(r'X:\IVA_EXAMPLE_DATA\Production\ControlState\IVA14')
MODES=('OFF','SHADOW','CANARY','PROD_ACTIVE')
def operator_config(path):
    _plain(path,check_file=True)
    if path.stat().st_size>16384:raise ValueError('operator control oversize')
    def distinct(rows):
        obj={}
        for k,v in rows:
            if k in obj:raise ValueError('duplicate control field')
            obj[k]=v
        return obj
    c=json.loads(path.read_text('utf-8-sig'),object_pairs_hook=distinct)
    if set(c)!={'schema','budget','video','cleanup','canary_jobs','tiny_job','canary_artifacts','policy_version'} or type(c['schema'])!=int or c['schema']!=1:raise ValueError('invalid operator control')
    if any(c[x] not in MODES for x in ('budget','video','cleanup')):raise ValueError('invalid operator mode')
    for k,pattern in [('canary_jobs','upload-[a-f0-9]{16}'),('canary_artifacts','[a-f0-9]{64}')]:
        if not isinstance(c[k],list) or len(c[k])>8 or any(not re.fullmatch(pattern,x) for x in c[k]):raise ValueError('bad operator canary set')
    if c['tiny_job'] is not None and c['tiny_job'] not in c['canary_jobs']:raise ValueError('tiny job not allowlisted')
    if c['policy_version'] not in (None,'IVA14_INTERNAL_TEMP_QUARANTINE_V1'):raise ValueError('unexpected retention policy')
    return c
def mode_for(config,module,job):
    m=config[module]
    return 'SHADOW' if m=='CANARY' and job not in config['canary_jobs'] else m
def tiny(job):
    ctx=current.get()
    return bool(ctx and ctx['job']==job and ctx['lane']=='video' and ctx['config']['tiny_job']==job and ctx['attempt'].startswith(job+'-showcase-'))
def life():
    ctx=current.get()
    return ctx.get('life') if ctx else None
class _StageLease(ActiveLease):
    def writer_started(self):
        if hasattr(self,'_fence'):self._fence('ARMED')
        return super().writer_started()
    def writer_exited(self):
        value=super().writer_exited()
        if hasattr(self,'_fence'):self._fence('TREE_EXIT_VERIFIED')
        return value
    def before_stage(self):
        d=super().before_stage()
        if hasattr(self,'_sample'): self._sample()
        return d
class Runtime:
    def __init__(self,work,source,control,scope,*,controller_fence=None):
        self.work=Path(work);self.control=Path(control)
        if scope=='IVA14_PRODUCTION' and (self.work!=PROD/'Phase3/phase3-4/work/A' or Path(source)!=PROD/'Phase3/phase3-4/src' or self.control!=STATE):raise WorkerGateRequired('production binding mismatch')
        c=operator_config(self.control/'operator.json')
        self.scope=scope;self.store=Store(self.control/'facts.sqlite3',scope,self.work,cleanup_root='iva14-internal',policy_version=c['policy_version'])
        self.budget=Budget(self.store,scope,owner=birth());self.lock=RLock();self.maintenance_lock=RLock();self.maintenance_error='PERSISTED_LATCH' if (self.control/'cleanup-latched.json').exists() else None;self.last_cycle=None;self.probe_cap=object();self.rejections={};self.restart=[]
        # Runtime is constructed while the native exclusive upload-controller.lock is held by main.
        if self.store.list_resources():
            from iva14_facts import _proven_dead
            for rec in self.store.list_resources():
                j,a,l=rec['job_id'],rec['attempt_id'],rec['lane']
                with self.store._conn() as c:
                    row=c.execute("select body from ev where kind='AUDIT_NATIVE_FENCE' and json_extract(body,'$.job_id')=? and json_extract(body,'$.attempt_id')=? order by rowid desc limit 1",(j,a)).fetchone()
                fence=json.loads(row[0])['payload'] if row else {}
                owner=rec.get('owner','')
                from worker_scheduler import _HeldController
                lock_owned=isinstance(controller_fence,_HeldController) and controller_fence.matches(self.work)
                proof={'owner':owner,'pid_birth_verified':bool(re.fullmatch(r'\d+:[0-9a-f]{16}',str(owner))) and fence.get('birth')==owner and _proven_dead(owner),'all_writers_exited':fence.get('state') in ('NO_CHILD_GRANTED','TREE_EXIT_VERIFIED'),'no_inflight_write':fence.get('state') in ('NO_CHILD_GRANTED','TREE_EXIT_VERIFIED'),'native_controller_fenced':lock_owned}
                try:r=self.budget.reconcile(j,a,l,probe=lambda _:proof);self.restart.append({'job':j,'attempt':a,'status':'RECONCILED'})
                except Exception as ex:self.restart.append({'job':j,'attempt':a,'status':'HELD','reason':str(ex)[:180]})

    def config(self):return operator_config(self.control/'operator.json')
    def summary(self):
        c=self.config()
        with self.store._conn() as db:
            n=db.execute('select count(*) from ev').fetchone()[0]
        return {'scope':self.scope,'switches':{m:c[m] for m in ('budget','video','cleanup')},'committed_events':n,'active_reservations':len(self.store.list_resources()),'maintenance_error':self.maintenance_error,'maintenance':self.last_cycle,'restart':self.restart}
    def open(self,j,a,l):
        def emit(kind,payload):
            return self.store.emit(dict(schema=1,scope=self.scope,event_id=uuid.uuid4().hex,kind=kind,job_id=j,attempt_id=a,artifact_id=None,occurred_utc=utc(),payload=payload))
        from iva14_cad_adoption import JOB as reconciled_owner,effective as reconciled_video
        if j==reconciled_owner and l=='video' and not reconciled_video(self.store,j,'unified',attempt=a):
            raise WorkerGateRequired('video not authorized against the exact adopted CAD output')
        from iva14_5in_versions import binds,pending,key,doc
        if binds(j,a):
            if l!='video' or not self.store.read('event',key(self.scope,'RESERVE')) or self.store.read('attempt',(j,a)):
                raise WorkerGateRequired('exact revision unreserved or already consumed')
            ticket=doc(pending(self.work))
            if (ticket.get('attempt'),ticket.get('status'),ticket.get('kind'))!=(a,'QUEUED','DEDICATED_5IN_V2'):
                raise WorkerGateRequired('different revision staging record')
        if not self.store.read('job',j):emit('JOB_OPEN',{'kind':'CAD_VIDEO','input_ref':f'upload/{j}/receipt.json'})
        prior=self.store.read('job',j)
        if prior and l=='cad' and (prior.get('finished_utc') or prior.get('previous_finished_utc')):
            from iva14_manual_retry import prove
            prove(self,j,a,queued=True)
            if prior.get('finished_utc'):
                emit('JOB_REOPEN',{'native_queued_attempt':a,'previous_finished_utc':prior['finished_utc'],
                                   'reason':'EXPLICIT_SAME_SOURCE_CAD_RETRY','previous_attempt':'cad-1',
                                   'terminal_receipt_sha256':prior['receipt_sha256']})
        elif prior and prior.get('finished_utc'):
            if l!='video' or not a.startswith(j+'-'):raise WorkerGateRequired('completed Job requires a separately queued new video variant')
            template=a[len(j)+1:].split('-')[0];receipt=self.work/'upload'/j/'video-variants'/(template+'.json');_plain(receipt,check_file=True)
            if binds(j,a):
                receipt=pending(self.work);_plain(receipt,check_file=True)
            rec=json.loads(receipt.read_text('utf-8-sig'))
            if rec.get('attempt')!=a or rec.get('status')!='QUEUED':raise WorkerGateRequired('no separately committed new variant receipt')
            emit('JOB_REOPEN',{'native_queued_attempt':a,'previous_finished_utc':prior['finished_utc']})
        if not self.store.read('attempt',(j,a)):emit('ATTEMPT_OPEN',{'worker_pid':os.getpid(),'process_birth':birth(),'stage':'ADMITTED','lane':l})
        return emit
    @contextmanager
    def slot(self,scheduler,lane,job,attempt,blocking):
        if not isinstance(attempt,str) or not re.fullmatch('[a-zA-Z0-9_-]{1,128}',attempt):raise WorkerGateRequired('attempt must be native, exact and not reused')
        ctx=permit=None
        while not scheduler.stop.is_set():
            reason='SERIAL_BUSY'
            with self.lock:
                cfg=self.config()
                # A probe can never expand to a regular-duration render after its control packet expires/changes.
                if lane=='video' and (self.control/('submitted-'+job)).exists():cfg={**cfg,'tiny_job':job}
                m=mode_for(cfg,'budget',job)
                matrix=scheduler.dual_gate.public_status();hold=self.store.list_resources(); gate=scheduler.dual_gate
                tmp_ok=all(os.environ.get(x) and Path(os.environ[x]).drive.upper()=='D:' for x in ('TEMP','TMP'))
                template=attempt[len(job)+1:].split('-')[0] if lane=='video' else None
                feature=native_features(self.work,job,lane,template=template,tmp_verified=tmp_ok and cfg['tiny_job']!=job)
                q=self.budget.quote(job,attempt,lane,feature,ingress_bytes=matrix.get('upload_reserved_bytes',0))
                active_mode=m in ('CANARY','PROD_ACTIVE')
                if not hold and not matrix.get('cad_lease') and not matrix.get('video_lease') and (not active_mode or q.decision=='ACCEPT'):
                    forecast=q.forecast.disk if active_mode else Bytes(d=24*GIB)
                    v=gate.try_start(job,Lane(lane.upper()),forecast,owner_token=scheduler.dual_owner)
                    if v.permit is not None:
                        permit=v.permit;active=_StageLease(gate,permit,self.work,scheduler.stop)
                        stage=active.before_stage()
                        if not stage.allow_new_stage or scheduler.stop.is_set():
                            gate.release(permit,writers_exited=True);permit=None;reason=stage.reason
                        else:
                            try:
                                ev=self.open(job,attempt,lane)
                                self.budget.record_decision(q,result='ACCEPT',reason='effective_'+m)
                                active._fence=lambda x:ev('AUDIT_NATIVE_FENCE',{'birth':birth(),'state':x})
                                active._fence('NO_CHILD_GRANTED')
                                if active_mode:self.budget.claim(q)
                                else:
                                    ev('RESOURCE_CLAIM',{'owner':birth(),'lane':lane,'remaining_c_bytes':0,'remaining_d_bytes':24*GIB,'method':'FIXED_24_GIB','mode':m})
                                if active_mode:active._sample=lambda:self.budget.sample(job,attempt,lane,stage='native_stage')
                                ctx={'job':job,'attempt':attempt,'config':cfg,'lane':lane,'event':ev,'active':active,'budget_mode':m}
                                if lane=='video' and mode_for(cfg,'video',job) in ('CANARY','PROD_ACTIVE'):
                                    from iva14_video import VideoLifecycle
                                    ev('ATTEMPT_STAGE',{'stage':'LIFECYCLE_MANAGED','lifecycle_managed':True})
                                    ctx['life']=VideoLifecycle(self.store,self.scope,self.work,job,attempt,birth())
                            except Exception:
                                # Nothing reached yield; the native writer was never allowed to start.
                                existing=self.store.read('resource',(job,attempt,lane))
                                if existing and existing.get('active') and existing.get('owner')==birth():
                                    if active_mode:self.budget.release(job,attempt,lane,writers_exited=True,reason='grant_failed_before_yield')
                                    else:ev('RESOURCE_RELEASE',{'lane':lane,'owner':birth(),'writers_exited':True,'remaining_c_bytes':0,'remaining_d_bytes':0,'reason':'pre_yield_reverted'})
                                gate.release(permit,writers_exited=True);raise
                    else:reason=v.reason
                elif active_mode:reason=q.reason
            if ctx:break
            # Provisional automatic Attempt has not actually been spent; record pre-claim holds against Job.
            short=(m,q.decision,q.reason,reason)
            if self.rejections.get((job,lane))!=short:
                if not self.store.read('job',job):
                    self.store.emit(dict(schema=1,scope=self.scope,event_id=uuid.uuid4().hex,kind='JOB_OPEN',job_id=job,attempt_id=None,artifact_id=None,occurred_utc=utc(),payload={'kind':'CAD_VIDEO','input_ref':f'upload/{job}/receipt.json'}))
                self.store.emit(dict(schema=1,scope=self.scope,event_id=uuid.uuid4().hex,kind='RESOURCE_DECISION',job_id=job,attempt_id=None,artifact_id=None,occurred_utc=utc(),payload={**q.payload,'pre_claim':True,'native_reason':reason,'effective_mode':m,'lane':lane.upper()}))
                self.rejections[(job,lane)]=short
            scheduler._note_gate_hold(lane,job,reason)
            if not blocking:break
            scheduler.stop.wait(.5)
        if not ctx:yield False;return
        bound=current.set(ctx);active_token=active_stage_gate.set(active)
        try:
            yield True
        finally:
            active_stage_gate.reset(active_token);current.reset(bound)
            with self.lock:
                if active.writers_exited():
                    if not self.store.read('attempt',(job,attempt)).get('finished_utc') and not self.store.read('event',_publication_id(job,attempt)):
                        # Never infer success only because worker returned; preserve exact native outcome.
                        path=self.work/'jobs'/attempt/'state.json' if lane=='video' else self.work/'upload'/job/'receipt.json'
                        try:receipt=json.loads(path.read_text('utf-8-sig'));st=receipt.get('status') if lane=='video' else receipt.get('viewer')
                        except (OSError,ValueError):st=None
                        if st=='PASS' and ctx.get('life') is not None:st='HELD'
                        ctx['event']('ATTEMPT_FINISH',{'final_state':{'PASS':'PASS','FAIL':'FAIL','BLOCKED':'REJECTED','CANCELLED':'CANCELLED'}.get(st,'HELD'),'native_status':st})
                    if ctx.get('life') and ctx['life'].done and ctx['life'].verified:
                        try:self.archive_delivery_probe(ctx['life'])
                        except Exception as e:
                            self.latch_cleanup(scheduler,e)
                    if ctx['budget_mode'] in ('CANARY','PROD_ACTIVE'):
                        self.budget.sample(job,attempt,lane,stage='writer_exit')
                        self.budget.release(job,attempt,lane,writers_exited=True)
                    else:ctx['event']('RESOURCE_RELEASE',{'owner':birth(),'lane':lane,'remaining_c_bytes':0,'remaining_d_bytes':0,'writers_exited':True,'reason':'legacy_native_exit'})
                    gate.release(permit,writers_exited=True)
                else:
                    from upload_variants import save_retry
                    save_retry(self.work/'dual-volume-writer-hold.json',dict(schema=1,job=job,attempt=attempt,lane=lane,requires_writer_reconciliation=True))
    def maintenance(self,scheduler):
        while not scheduler.stop.wait(3):
            try:
                c=self.config()
                frozen=scheduler._frozen()
                if not frozen and c['tiny_job'] and c['video'] in ('SHADOW','CANARY','PROD_ACTIVE') and c['budget'] in ('SHADOW','CANARY','PROD_ACTIVE'):
                    self._probe(scheduler,c)
                if not frozen:
                    from iva14_5in_versions import poll as poll_revision
                    poll_revision(scheduler)
                self._settle_completed_jobs()
                from iva14_cleanup import maintenance_cycle,restore_one
                with self.maintenance_lock:
                    request=self.control/'restore.json'
                    if request.is_file():
                        _plain(request,check_file=True)
                        if request.stat().st_size>2048:raise ValueError('restore too large')
                        packet=json.loads(request.read_text('utf-8-sig'))
                        if set(packet)!={'schema','artifact_id','request_id'} or packet['schema']!=1 or not re.fullmatch('[a-f0-9]{32}',packet['request_id']) or not re.fullmatch('[a-f0-9]{64}',packet['artifact_id']):raise ValueError('bad operator restore request')
                        rec=self.control/('restored-'+packet['request_id']+'.json')
                        if not rec.exists():
                            outcome=restore_one(self.store,packet['artifact_id'],birth())
                            with rec.open('x',encoding='utf8') as f:json.dump(outcome,f)
                    if frozen or self.maintenance_error:continue
                    self.last_cycle=maintenance_cycle(self.store,birth(),mode=c['cleanup'],canary_ids=c['canary_artifacts'])
            except Exception as e:
                self.latch_cleanup(scheduler,e)
    def latch_cleanup(self,scheduler,e):
        self.maintenance_error=str(getattr(e,'code',type(e).__name__))[:90]
        if not (self.control/'cleanup-latched.json').exists():
            try:
                with (self.control/'cleanup-latched.json').open('x',encoding='utf8') as f:
                    json.dump({'utc':utc(),'reason':self.maintenance_error,'next':'no automatic mutation; operator restore still available'},f);f.flush();os.fsync(f.fileno())
            except FileExistsError:pass
        scheduler.journal.write('maintenance','iva14_maintenance_latched',status='HOLD',reason=self.maintenance_error)


    def _probe(self,scheduler,c):
        # Optional pinned operator-created package. Never accept job/path/flags via HTTP.
        import hashlib
        packet=self.control/'native-probe.json'
        if not packet.is_file():return
        _plain(packet,check_file=True)
        if packet.stat().st_size>2048:raise ValueError('invalid probe packet')
        req=json.loads(packet.read_text('utf-8-sig'))
        if set(req)!={'schema','job','sha256'} or req['schema']!=1 or req['job']!=c['tiny_job'] or not re.fullmatch('[a-f0-9]{64}',req['sha256']):raise ValueError('unbound probe')
        if (self.work/'upload'/req['job']).exists() or (self.control/('submitted-'+req['job'])).exists():return
        p=self.control/'probe.step';_plain(p,check_file=True)
        if not 0<p.stat().st_size<=2*1024*1024:raise ValueError('invalid small probe')
        data=p.read_bytes()
        from iva14_window import FLANGE_SHA,SIZE,grant,present,_window
        private=None
        if self.scope=='IVA14_PRODUCTION' or present(self.control):
            private=grant(self,scheduler,c)
            if not private or req['sha256']!=FLANGE_SHA or len(data)!=SIZE:return
        if hashlib.sha256(data).hexdigest()!=req['sha256']:raise ValueError('probe hash mismatch')
        if any(scheduler.dual_gate.lifecycle_counts().values()) or scheduler.cad_pending or scheduler.films:return
        # Claim immutable one-shot receipt before native ingress; failures never replay automatically.
        with (self.control/('submitted-'+req['job'])).open('x',encoding='ascii') as f:
            f.write(utc());f.flush();os.fsync(f.fileno())
        t=_window.set((self.probe_cap,private)) if private else None
        try:
            if scheduler.submit('iva14-management-flange.step',data,req['sha256'],'standard',internal_probe=self.probe_cap)!=req['job']:raise ValueError('probe not admitted')
        finally:
            if t is not None:_window.reset(t)

    def _settle_completed_jobs(self):
        # Visit new scope Jobs only. Never synthesize finished legacy Jobs/Attempts by scanning folders.
        with self.store._conn() as db:rows=[json.loads(r[0]) for r in db.execute("SELECT body FROM jobs WHERE json_extract(body,'$.finished_utc') IS NULL LIMIT 64")]
        for job in rows:
            j=job['job_id'];a=job.get('current_attempt')
            if not a:continue
            att=self.store.read('attempt',(j,a)); src=self.work/'upload'/j/'receipt.json'
            if not att or not att.get('finished_utc') or not src.is_file():continue
            st=json.loads(src.read_text('utf-8-sig'))
            if st.get('id')!=j or st.get('done') is not True:continue
            ok=st.get('video')=='PASS' and st.get('viewer')=='PASS' and att.get('final_state')=='PASS'
            result={'final_state':'PASS' if ok else 'FAIL','receipt_sha256':__import__('hashlib').sha256(src.read_bytes()).hexdigest()}
            from iva14_cad_adoption import JOB as reconciled_owner,effective,proof_id
            from iva14_5in_versions import binds,V1,key,base
            if binds(j,a) and att.get('final_state')!='PASS' and self.store.read('event',key(self.scope,'RESERVE')):
                # A failed optional revision is not the loss of the previously delivered product.
                base(self)
                old=self.store.read('attempt',(j,V1[0]))
                if old and old.get('final_state')=='PASS' and self.store.read('event',_publication_id(j,V1[0])):
                    result.update(final_state='PASS',delivered_attempt=V1[0],revision_terminal=att['final_state'])
            if j==reconciled_owner and att.get('lane')=='video' and effective(self.store,j,'unified',attempt=a):
                result.update(original_cad_terminal='FAIL',reconciled_cad_output=proof_id(self.scope),video_terminal=att['final_state'])
            self.store.emit(dict(schema=1,scope=self.scope,event_id=uuid.uuid4().hex,kind='JOB_FINISH',job_id=j,attempt_id=a,artifact_id=None,occurred_utc=utc(),payload=result))
    def archive_delivery_probe(self,life):
        # This temporary verified delivery-index cache is internal: no public path depends on it.
        # Canonical output/QA and the restorable independent archive are never quarantine targets.
        import hashlib
        from iva14_cleanup_native import inspect_file
        j,a=life.job,life.attempt
        final=[(p,m) for p,(role,m) in life.records.items() if role=='MP4']
        if len(final)!=1 or not life.verified or not life.done:raise ValueError('no verified publication')
        p,m=final[0];rel='iva14-internal/'+j+'/'+a+'/delivery-index.tmp'; aid=self.store.artifact_id(j,a,rel)
        path=self.work/rel;archive=self.work/'iva14-archives'/(aid+'.copy')
        _plain(path);_plain(archive)
        path.parent.mkdir(parents=True,exist_ok=True);archive.parent.mkdir(exist_ok=True);(self.work/'iva14-quarantine').mkdir(exist_ok=True)
        def e(kind,payload):
            self.store.emit(dict(schema=1,scope=self.scope,event_id=uuid.uuid4().hex,kind=kind,job_id=j,attempt_id=a,artifact_id=aid,occurred_utc=utc(),payload=payload))
        e('ARTIFACT_CREATED',dict(relpath=rel,role='MAINTENANCE_TEMP',protected=False,regenerable=True))
        owner=birth();tok=self.store.acquire_use(aid,owner,'write',60);e('ARTIFACT_WRITING',dict(writer=owner))
        data=json.dumps({'job':j,'attempt':a,'result':p.relative_to(self.work).as_posix(),'sha256':m['sha256'],'logical_bytes':m['logical_bytes']},sort_keys=True).encode()
        with path.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        info=inspect_file(path);e('ARTIFACT_PRODUCED',dict(**info,writer=None));self.store.release_use(tok)
        tok=self.store.acquire_use(aid,owner,'read',60)
        with archive.open('xb') as f:f.write(path.read_bytes());f.flush();os.fsync(f.fileno())
        ar=inspect_file(archive)
        if ar['sha256']!=info['sha256'] or ar['file_id']==info['file_id'] or ar['logical_bytes']!=info['logical_bytes']:raise ValueError('unverified archive')
        e('ARTIFACT_QA_PASSED',dict(qa_state='PASS'));e('ARTIFACT_CONSUMED',dict(consumer='delivery-index-archive'));self.store.release_use(tok)
        e('ARTIFACT_ARCHIVED',dict(archive_verified=True,archive_sha256=ar['sha256']));e('DEPENDENCY_SEAL',{})

    def public_allowed(self,job,attempt):
        try:
            row=self.store.read('attempt',(job,attempt))
            if not row or not row.get('lifecycle_managed'):return True # legacy and SHADOW are read compatible
            return row.get('final_state')=='PASS' and bool(self.store.read('event',_publication_id(job,attempt)))
        except Exception:return False
    def promote(self,variants,job,attempt,*,tracker=None,replay=False):
        from upload_variants import load,save_retry,matches
        from iva14_facts import _rel
        e=self.store.read('event',_publication_id(job,attempt))
        if not e or (e['job_id'],e['attempt_id'],e['kind'])!=(job,attempt,'AUDIT_PUBLICATION_READY'):raise ValueError('missing verified publication intent')
        row=e['payload'];template=row['template']; final=self.work/_rel(row['final_rel']); _plain(final,check_file=True)
        if final.parent.parent!=self.work/'jobs'/attempt or not variants.valid_attempt(job,template,attempt):raise ValueError('outbox binding')
        for key in ('final','qa','ledger'):
            q=self.work/_rel(row[key+'_rel']);_plain(q,check_file=True)
            if q.parent!=final.parent or not matches(q,row[key+'_sha256']):raise ValueError('outbox hash mismatch: '+key)
        meta=self.store.read('artifact',self.store.artifact_id(job,attempt,row['final_rel']))
        if not meta or meta['lifecycle_state']!='QA_PASSED' or meta['sha256']!=row['final_sha256'] or row['writer_exit_verified'] is not True:raise ValueError('outbox QA/exit not proven')
        from iva14_5in_versions import binds,pending,key
        if binds(job,attempt) and not self.store.read('event',key(self.scope,'RESERVE')):raise ValueError('revision not reserved')
        rec_path=pending(self.work) if binds(job,attempt) else variants.record_path(job,template);state_path=self.work/'jobs'/attempt/'state.json'
        with variants.lock:
            rec=load(rec_path);st=load(state_path)
            if rec.get('attempt')!=attempt or st.get('job')!=attempt or st['config'].get('product_id')!=job or st.get('candidate')!=final.relative_to(state_path.parent).as_posix() and st.get('candidate')!=str(final.relative_to(state_path.parent)):raise ValueError('outbox pointer conflict')
            if st['status'] in ('FAIL','CANCELLED','BLOCKED') or rec['status'] in ('FAIL','CANCELLED','BLOCKED'):raise ValueError('cannot overwrite failed state')
            if replay and st['status']=='RUNNING':
                # Only this exact verified SHA and closed writer MAY finish a torn native receipt.
                proposed={**st,'status':'PASS','publish_pending':False,'ended':row['verified_utc']}
                save_retry(state_path,proposed)
            out=variants.media(job,template,attempt,row['input_sha256'])
            if out!=final or not matches(out,row['final_sha256']):raise ValueError('native lookup rejected exact media')
            if replay and rec['status']!='PASS':
                if rec['status']!='RUNNING':raise ValueError('outbox incompatible active record')
                rec={**rec,'status':'PASS','ended':row['verified_utc']};variants._archive(job,template,rec);save_retry(rec_path,rec)
            if load(rec_path).get('status')!='PASS' or load(rec_path).get('attempt')!=attempt:raise ValueError('variant pointer not durable')
            old=self.store.read('attempt',(job,attempt))
            if old.get('finished_utc'):
                if old['final_state']!='PASS':raise ValueError('outbox conflicts with terminal attempt')
                return True
            if tracker is not None:tracker.finish('PASS',writers_exited=True)
            else:self.store.emit(dict(schema=1,scope=self.scope,event_id=uuid.uuid4().hex,kind='ATTEMPT_FINISH',job_id=job,attempt_id=attempt,artifact_id=None,occurred_utc=utc(),payload={'final_state':'PASS','native_state':'PASS','writer_exit_verified':True,'outbox_replayed':True,'publication_sha256':row['final_sha256']}))
        return True
    def replay(self,variants):
        with self.store._conn() as c:
            events=[json.loads(r[0]) for r in c.execute("SELECT body FROM ev WHERE kind='AUDIT_PUBLICATION_READY' ORDER BY rowid")]
        for e in events:
            j,a=e['job_id'],e['attempt_id'];att=self.store.read('attempt',(j,a))
            if att.get('finished_utc'):continue
            try:self.promote(variants,j,a,replay=True)
            except (ValueError,RuntimeError,OSError,KeyError) as ex:
                self.restart.append({'job':j,'attempt':a,'status':'OUTBOX_HELD','reason':str(ex)[:120]})
def _publication_id(j,a):return 'outbox:'+j+':'+a
def publication_ready(life,final,state,active):
    if not life.verified or not active or not active.writers_exited() or life.writers:raise ValueError('outbox cannot publish before verified decode and writer closure')
    root=life.work;s=final.parent; qa=s/'media-qa.json';ledger=s/'frames.json'
    row={'final_rel':final.relative_to(root).as_posix(),'final_sha256':life.records[final][1]['sha256'],'qa_rel':qa.relative_to(root).as_posix(),'qa_sha256':life.records[qa][1]['sha256'],'ledger_rel':ledger.relative_to(root).as_posix(),'ledger_sha256':life.records[ledger][1]['sha256'],'writer_exit_verified':True,'template':state['config']['template'],'input_sha256':state['config']['input_sha256'],'verified_utc':utc()}
    life.store.emit(dict(schema=1,scope=life.scope,event_id=_publication_id(life.job,life.attempt),kind='AUDIT_PUBLICATION_READY',job_id=life.job,attempt_id=life.attempt,artifact_id=life.key(final),occurred_utc=utc(),payload=row))
