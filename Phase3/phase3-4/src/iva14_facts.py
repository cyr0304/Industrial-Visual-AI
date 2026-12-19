"""IVA14 local single-scope transactional facts; no import-time I/O, no legacy inference."""
import contextlib, datetime as dt, hashlib, json, math, os, re, sqlite3, stat, time, uuid
from pathlib import Path, PureWindowsPath

class FactError(RuntimeError):
    def __init__(self,code,why): self.code=code; super().__init__(code+': '+why)
def fail(code,why): raise FactError(code,why)
def canon(value): return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def utc():return dt.datetime.now(dt.timezone.utc).isoformat()
def _ts(value):
    try:
        d=dt.datetime.fromisoformat(value)
        if d.utcoffset()!=dt.timedelta(0):raise ValueError
        return d.timestamp()
    except (ValueError,TypeError,OverflowError):fail('UNKNOWN','UTC timestamp required')
def _name(a): 
    if not isinstance(a,str) or not re.fullmatch(r'[\w.:@+/-]{1,220}',a):fail('UNKNOWN','invalid identity')
    return a
def _rel(s):
    if not isinstance(s,str) or '\\' in s or ':' in s or len(s)>2048 or any(x in ('','.','..') or x[-1] in ' .' or PureWindowsPath(x).is_reserved() for x in s.split('/')) or any(c in s for c in '<>|"*?\x00'):fail('PROTECTED','noncanonical relative path')
    return s
def _plain(p,*,check_file=False):
    for q in (p,*p.parents):
        try: st=q.lstat()
        except FileNotFoundError:continue
        if stat.S_ISLNK(st.st_mode) or getattr(st,'st_file_attributes',0)&1024:fail('PROTECTED','alias path')
        if check_file and q==p and (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1):fail('PROTECTED','not a singly linked regular file')
    return p
_SCHEMA="""
CREATE TABLE IF NOT EXISTS meta(version INTEGER NOT NULL UNIQUE CHECK(version=1),scope TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(j TEXT PRIMARY KEY,body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attempts(j TEXT NOT NULL REFERENCES jobs, a TEXT NOT NULL,body TEXT NOT NULL, PRIMARY KEY(j,a));
CREATE TABLE IF NOT EXISTS artifacts(k TEXT PRIMARY KEY,j TEXT NOT NULL,a TEXT NOT NULL,path TEXT COLLATE NOCASE NOT NULL,ver INTEGER NOT NULL,epoch INTEGER NOT NULL DEFAULT 0,sealed INTEGER NOT NULL DEFAULT 0,body TEXT NOT NULL,FOREIGN KEY(j,a) REFERENCES attempts);
CREATE TABLE IF NOT EXISTS deps(k TEXT NOT NULL REFERENCES artifacts,required TEXT NOT NULL REFERENCES artifacts, PRIMARY KEY(k,required),CHECK(k!=required));
CREATE TABLE IF NOT EXISTS resources(j TEXT NOT NULL,a TEXT NOT NULL,lane TEXT NOT NULL,active INTEGER NOT NULL,body TEXT NOT NULL, PRIMARY KEY(j,a,lane), FOREIGN KEY(j,a) REFERENCES attempts);
CREATE UNIQUE INDEX IF NOT EXISTS one_serial ON resources(active) WHERE active=1;
CREATE TABLE IF NOT EXISTS ev(id TEXT PRIMARY KEY,kind TEXT NOT NULL,body TEXT NOT NULL,receipt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS uses(token TEXT PRIMARY KEY,k TEXT NOT NULL REFERENCES artifacts,owner TEXT NOT NULL,mode TEXT NOT NULL,epoch INTEGER NOT NULL,expiry REAL NOT NULL,birth TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS intents(token TEXT PRIMARY KEY,k TEXT NOT NULL REFERENCES artifacts,owner TEXT NOT NULL,op TEXT NOT NULL,epoch INTEGER NOT NULL,expiry REAL NOT NULL,birth TEXT NOT NULL,state TEXT NOT NULL,evidence TEXT,origin_epoch INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS one_intent ON intents(k) WHERE state='PENDING';
"""
TERMINAL={'PASS','FAIL','FAILED','SUCCEEDED','SUCCESS','COMPLETED','CANCELLED','ABORTED','HOLD','HELD','REJECTED'}
def birth():
    import ctypes
    if os.name=='nt':
        from ctypes import wintypes as wt
        k=ctypes.WinDLL('kernel32',use_last_error=True);k.GetCurrentProcess.restype=wt.HANDLE
        k.GetProcessTimes.argtypes=[wt.HANDLE,*([ctypes.POINTER(wt.FILETIME)]*4)]
        f=[wt.FILETIME() for _ in range(4)]
        if not k.GetProcessTimes(k.GetCurrentProcess(),*[ctypes.byref(x) for x in f]): raise ctypes.WinError(ctypes.get_last_error())
        return f'{os.getpid()}:{f[0].dwHighDateTime:08x}{f[0].dwLowDateTime:08x}'
    return f'{os.getpid()}:'+Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]
class Store:
    def __init__(self,path,scope,work,*,cleanup_root=None,cleanup_role='MAINTENANCE_TEMP',policy_version=None):
        self.path=Path(path).absolute();self.work=Path(work).absolute();self.scope=scope;self.owner=birth()
        if scope not in ('IVA14_PRODUCTION','IVA14_FIXTURE','IVA14_ISOLATED'):fail('UNKNOWN','unknown scope')
        if scope=='IVA14_PRODUCTION' and (os.name!='nt' or self.path!=Path(r'X:\IVA_EXAMPLE_DATA\Production\ControlState\IVA14\facts.sqlite3') or self.work!=Path(r'X:\IVA_EXAMPLE_DATA\Production\Release\IVA04-14\Phase3\phase3-4\work\A')):fail('PROTECTED','scope is not pinned to authenticated 14 release')
        if scope!='IVA14_PRODUCTION' and os.name=='nt' and any(Path(r'X:\IVA_EXAMPLE_DATA\Production') in x.parents for x in (self.path,self.work)):fail('PROTECTED','fixture cannot access production')
        self.cleanup_root=_rel(cleanup_root) if cleanup_root else None;self.cleanup_role=cleanup_role;self.policy_version=policy_version
        _plain(self.work);_plain(self.path,check_file=True);self.path.parent.mkdir(parents=True,exist_ok=True)
        with self._conn() as c:
            c.execute('PRAGMA journal_mode=WAL');c.executescript(_SCHEMA);c.execute('BEGIN IMMEDIATE')
            if 'origin_epoch' not in {col[1] for col in c.execute('PRAGMA table_info(intents)')}:c.execute('ALTER TABLE intents ADD COLUMN origin_epoch INTEGER')
            row=c.execute('SELECT version,scope FROM meta').fetchall()
            if not row:c.execute('INSERT INTO meta VALUES(1,?)',(scope,))
            elif row!=[(1,scope)]:fail('CONFLICT','database identity/version differs')
            c.commit()
    @contextlib.contextmanager
    def _conn(self):
        c=sqlite3.connect(str(self.path),timeout=5,isolation_level=None)
        try:
            c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA synchronous=FULL');yield c
        finally:c.close()
    @contextlib.contextmanager
    def _tx(self):
        with self._conn() as c:
            c.execute('BEGIN IMMEDIATE')
            try:yield c;c.commit()
            except sqlite3.IntegrityError as exc:c.rollback();fail('CONFLICT',str(exc))
            except BaseException:c.rollback();raise
    def artifact_id(self,job_id,attempt_id,relpath):
        return hashlib.sha256(canon([self.scope,_name(job_id),_name(attempt_id),_rel(relpath).casefold()]).encode()).hexdigest()
    def _keys(self,k,key):
        if isinstance(key,dict):return tuple(key[n] for n in {'job':['job_id'],'attempt':['job_id','attempt_id'],'artifact':['artifact_id'],'resource':['job_id','attempt_id','lane'],'event':['event_id']}[k])
        return tuple(key) if isinstance(key,(tuple,list)) else (key,)
    def read(self,kind,key):
        cols={'job':('jobs','j=?'),'attempt':('attempts','j=? AND a=?'),'artifact':('artifacts','k=?'),'resource':('resources','j=? AND a=? AND lane=?'),'event':('ev','id=?')}
        if kind not in cols:fail('UNKNOWN','projection')
        t,w=cols[kind];q=self._keys(kind,key)
        if kind=='resource':q=(*q[:-1],q[-1].upper())
        with self._conn() as c:
            r=c.execute('SELECT body FROM '+t+' WHERE '+w,q).fetchone()
            if not r:return None
            v=json.loads(r[0])
            if kind=='artifact':v.update(version=c.execute('SELECT ver FROM artifacts WHERE k=?',q).fetchone()[0])
            return v
    def list_resources(self,active_only=True):
        with self._conn() as c:return [json.loads(z[0]) for z in c.execute('SELECT body FROM resources'+(' WHERE active=1' if active_only else '')+' ORDER BY j,a,lane')]
    def emit(self,e):
        if type(e)!=dict or set(e)!={'schema','scope','event_id','kind','job_id','attempt_id','artifact_id','occurred_utc','payload'} or type(e['schema'])!=int or e['schema']!=1 or e['scope']!=self.scope:fail('UNKNOWN','event envelope/scope/version')
        eid,k,j,p,now=_name(e['event_id']),_name(e['kind']).upper().replace('.','_'),_name(e['job_id']),e['payload'],e['occurred_utc'];_ts(now);a=e['attempt_id'];art=e['artifact_id']
        if a is not None:_name(a)
        if not isinstance(p,dict):fail('UNKNOWN','payload')
        body=canon(e)
        with self._tx() as c:
            prev=c.execute('SELECT body,receipt FROM ev WHERE id=?',(eid,)).fetchone()
            if prev:
                if prev[0]!=body:fail('CONFLICT','event identity reused')
                return json.loads(prev[1])
            def row(tbl,where,keys):
                r=c.execute('SELECT body FROM '+tbl+' WHERE '+where,keys).fetchone()
                return json.loads(r[0]) if r else None
            job=row('jobs','j=?',(j,));att=row('attempts','j=? AND a=?',(j,a))
            if k=='JOB_OPEN':
                if not job:c.execute('INSERT INTO jobs VALUES(?,?)',(j,canon({**p,'job_id':j,'scope':self.scope,'created_utc':now,'status':'OPEN'})))
                elif p.get('input_ref') and p.get('input_ref')!=job.get('input_ref'):fail('CONFLICT','job input changed')
            elif not job:fail('NOT_FOUND','job')
            elif k=='JOB_REOPEN':
                if not job.get('finished_utc') or not a or att or job.get('legacy_readonly') or not p.get('native_queued_attempt')==a:fail('CONFLICT','requires an actual distinct newly queued attempt')
                if c.execute("SELECT 1 FROM intents i JOIN artifacts x ON x.k=i.k WHERE x.j=? AND i.state='PENDING'",(j,)).fetchone():fail('STALE_LEASE','quarantine recovery pending for job')
                job.update(status='OPEN',finished_utc=None,previous_finished_utc=job['finished_utc'],reopened_utc=now,current_attempt=None)
                c.execute('UPDATE jobs SET body=? WHERE j=?',(canon(job),j))
            elif k in ('JOB_STAGE','JOB_FINISH'):
                if job.get('finished_utc'):fail('CONFLICT','terminal job')
                job.update(p)
                if k=='JOB_FINISH': job.update(finished_utc=now,status=p.get('final_state',p.get('status','UNKNOWN')))
                c.execute('UPDATE jobs SET body=? WHERE j=?',(canon(job),j))
            elif k=='ATTEMPT_OPEN':
                if not a or att or job.get('finished_utc'):fail('CONFLICT','immutable attempt or terminal job')
                c.execute('INSERT INTO attempts VALUES(?,?,?)',(j,a,canon({**p,'job_id':j,'attempt_id':a,'started_utc':now,'scope':self.scope})))
                job.update(current_attempt=a);c.execute('UPDATE jobs SET body=? WHERE j=?',(canon(job),j))
            elif k=='RESOURCE_DECISION' and a is None:
                if p.get('lane') not in ('CAD','VIDEO'):fail('UNKNOWN','preclaim lane')
            elif not att:fail('NOT_FOUND','attempt')
            elif k.startswith('FIVEIN_VERSION_'):
                from iva14_5in_versions import transaction
                transaction(c,self,j,a,art,eid,k,p)
            elif k=='CAD_RECONCILED_VIDEO_AUTHORIZED':
                from iva14_cad_adoption import validate_video_grant
                validate_video_grant(c,self,j,a,art,eid,p)
            elif k=='CAD_OUTPUT_RECONCILED':
                from iva14_cad_adoption import validate_for_append
                validate_for_append(c,self,j,a,art,eid,p)
            elif k in ('ATTEMPT_STAGE','ATTEMPT_FINISH'):
                if att.get('finished_utc'):fail('CONFLICT','terminal attempt')
                att.update(p)
                if k=='ATTEMPT_FINISH':
                    if str(p.get('final_state','')).upper() not in TERMINAL:fail('UNKNOWN','terminal state')
                    att['finished_utc']=now
                c.execute('UPDATE attempts SET body=? WHERE j=? AND a=?',(canon(att),j,a))
            elif k.startswith('RESOURCE_'):
                lane=p.get('lane','').upper()
                if lane not in ('CAD','VIDEO'):fail('UNKNOWN','lane')
                r=row('resources','j=? AND a=? AND lane=?',(j,a,lane))
                if k=='RESOURCE_CLAIM':
                    if r or att.get('finished_utc'):fail('CONFLICT','duplicate or late claim')
                    r={'job_id':j,'attempt_id':a,'active':True}
                elif k in ('RESOURCE_SAMPLE','RESOURCE_RELEASE'):
                    if not r or not r['active']:fail('STALE_LEASE','reservation not active')
                    if k=='RESOURCE_RELEASE': r['active']=False
                elif k not in ('RESOURCE_DECISION','RESOURCE_HOLD','RESOURCE_SHADOW','RESOURCE_RECOVERY'):fail('UNKNOWN','resource event')
                if k in ('RESOURCE_CLAIM','RESOURCE_SAMPLE','RESOURCE_RELEASE'):
                    r.update({**p,'active':k!='RESOURCE_RELEASE','scope':self.scope,'job_id':j,'attempt_id':a,'lane':lane,'updated_utc':now})
                    for n in ('remaining_c_bytes','remaining_d_bytes'):
                        if n in r and (type(r[n])!=int or r[n]<0):fail('UNKNOWN',n)
                    c.execute('INSERT INTO resources VALUES(?,?,?,?,?) ON CONFLICT(j,a,lane) DO UPDATE SET active=excluded.active,body=excluded.body',(j,a,lane,int(r['active']),canon(r)))
            elif k.startswith(('ARTIFACT_','DEPENDENCY_')):
                if not art:fail('NOT_FOUND','artifact id')
                ob=row('artifacts','k=?',(art,))
                if k=='ARTIFACT_CREATED':
                    path=_rel(p.get('relpath',p.get('path')));_plain(self.work/path,check_file=True)
                    if ob or art!=self.artifact_id(j,a,path):fail('CONFLICT','artifact identity')
                    aliases=[json.loads(rr[0]) for rr in c.execute('SELECT body FROM artifacts WHERE path=?',(path,))]
                    if aliases:
                        def ro(src):
                            return src.get('observation')=='PREEXISTING_INPUT_NOT_A_NEW_WRITE' and src.get('protected') is True and src.get('regenerable') is False and src.get('role') in ('STEP','GLB','QA','BLEND','VIDEO_CONFIG','SCENE_MANIFEST','MANIFEST') and bool(src.get('sha256'))
                        if not ro(p) or any(not ro(x) or x.get('sha256')!=p.get('sha256') or x.get('role')!=p.get('role') or x.get('file_id')!=p.get('file_id') for x in aliases):fail('CONFLICT','path alias is not immutable protected source')
                    ob={**p,'artifact_id':art,'job_id':j,'attempt_id':a,'scope':self.scope,'relpath':path,'created_utc':now,'lifecycle_state':'CREATED'}
                    c.execute('INSERT INTO artifacts(k,j,a,path,ver,body) VALUES(?,?,?,?,1,?)',(art,j,a,path,canon(ob)))
                else:
                    if not ob or (ob['job_id'],ob['attempt_id'])!=(j,a):fail('NOT_FOUND','artifact ownership')
                    if c.execute("SELECT 1 FROM intents WHERE k=? AND state='PENDING'",(art,)).fetchone():fail('STALE_LEASE','artifact under exclusion')
                    if k=='DEPENDENCY_ADD':
                        req=p.get('required_artifact_id')
                        if not req or not c.execute('SELECT 1 FROM artifacts WHERE k=?',(req,)).fetchone():fail('NOT_FOUND','dependency')
                        if c.execute("SELECT 1 FROM intents WHERE k=? AND state='PENDING'",(req,)).fetchone():fail('STALE_LEASE','dependency under exclusion')
                        if c.execute('SELECT sealed FROM artifacts WHERE k=?',(art,)).fetchone()[0]:fail('CONFLICT','sealed dependencies')
                        c.execute('INSERT OR IGNORE INTO deps VALUES(?,?)',(art,req));c.execute('UPDATE artifacts SET ver=ver+1 WHERE k=?',(req,))
                    elif k=='DEPENDENCY_SEAL':c.execute('UPDATE artifacts SET sealed=1 WHERE k=?',(art,))
                    elif k.startswith('ARTIFACT_'):
                        to=k[len('ARTIFACT_'):]
                        allowed={'CREATED':{'WRITING','PRODUCED'},'WRITING':{'PRODUCED'},'PRODUCED':{'QA_PASSED'},'QA_PASSED':{'CONSUMED','ARCHIVED'},'CONSUMED':{'ARCHIVED'},'ARCHIVED':{'QUARANTINE_ELIGIBLE'},'RESTORED':{'QUARANTINE_ELIGIBLE'}}
                        if to not in allowed.get(ob['lifecycle_state'],set()):fail('CONFLICT','invalid artifact transition')
                        if ob['lifecycle_state']=='CREATED' and to=='PRODUCED' and not p.get('observed_existing'):fail('UNKNOWN','cannot invent a historical writer')
                        if to=='PRODUCED' and not re.fullmatch(r'[0-9a-fA-F]{64}',str(p.get('sha256',''))):fail('UNKNOWN','SHA required')
                        if any(z in p and p[z]!=ob.get(z) for z in ('artifact_id','job_id','attempt_id','relpath','role','scope')):fail('CONFLICT','artifact immutable')
                        ob.update(p,lifecycle_state=to)
                    else:fail('UNKNOWN','dependency event')
                    c.execute('UPDATE artifacts SET ver=ver+1,body=? WHERE k=?',(canon(ob),art))
            elif not k.startswith(('AUDIT_','RECOVERY_')):fail('UNKNOWN','event kind: '+k)
            rec={'scope':self.scope,'event_id':eid,'committed_utc':utc(),'sha256':hashlib.sha256(body.encode()).hexdigest()}
            c.execute('INSERT INTO ev VALUES(?,?,?,?)',(eid,k,body,canon(rec)));return rec

    def _gets(self,c,k):
        r=c.execute('SELECT ver,epoch,sealed,body FROM artifacts WHERE k=?',(k,)).fetchone()
        if not r:fail('NOT_FOUND','artifact')
        return r[0],r[1],bool(r[2]),json.loads(r[3])
    def _dependencies(self,c,k):
        ver,epoch,sealed,ob=self._gets(c,k)
        return {'complete':sealed,'version':ver,'dependency_version':ver,'dependencies':[r[0] for r in c.execute('SELECT required FROM deps WHERE k=?',(k,))],'reverse_consumers':[r[0] for r in c.execute('SELECT k FROM deps WHERE required=?',(k,))],'active_consumers':[{'owner':r[0],'mode':r[1],'expiry':r[2],'birth':r[3]} for r in c.execute('SELECT owner,mode,expiry,birth FROM uses WHERE k=?',(k,))]}
    def dependencies(self,artifact_id):
        with self._conn() as c:return self._dependencies(c,artifact_id)
    def _ret(self,c,k,ignore_intent=False):
        v,epoch,sealed,ob=self._gets(c,k);dd=self._dependencies(c,k);why=[]
        if not self.policy_version:why.append('POLICY_UNKNOWN')
        path=ob['relpath'].split('/')
        if len(path)!=4 or not self.cleanup_root or path[:3]!=[self.cleanup_root,ob['job_id'],ob['attempt_id']] or not re.fullmatch(r'[a-zA-Z0-9_-]{1,96}\.tmp',path[-1]) or ob['role']!=self.cleanup_role:why.append('PROTECTED')
        if not sealed or dd['reverse_consumers'] or dd['active_consumers'] or dd['dependencies']:why.append('DEPENDENCIES_NOT_CLEAR')
        if not ignore_intent and c.execute("SELECT 1 FROM intents WHERE k=? AND state='PENDING'",(k,)).fetchone():why.append('EXCLUSION')
        if ob.get('lifecycle_state') not in ('ARCHIVED','RESTORED','QUARANTINE_ELIGIBLE'):why.append('STATE_NOT_ARCHIVED')
        att=json.loads(c.execute('SELECT body FROM attempts WHERE j=? AND a=?',(ob['job_id'],ob['attempt_id'])).fetchone()[0])
        job=json.loads(c.execute('SELECT body FROM jobs WHERE j=?',(ob['job_id'],)).fetchone()[0])
        if job.get('current_attempt')!=ob['attempt_id'] or job.get('status') not in ('PASS','SUCCESS','SUCCEEDED','COMPLETED') or not job.get('finished_utc'):why.append('JOB_NOT_TERMINAL')
        if ob.get('protected') is not False:why.append('NOT_AUTHORIZED')
        if att.get('final_state','').upper() not in ('PASS','SUCCESS','SUCCEEDED','COMPLETED'):why.append('ATTEMPT_NOT_PASSED')
        if ob.get('regenerable') is not True or ob.get('qa_state') not in ('PASS','QA_PASSED'):why.append('QA_UNKNOWN')
        if not re.fullmatch(r'[a-f0-9]{64}',str(ob.get('sha256',''))) or type(ob.get('logical_bytes'))!=int or type(ob.get('allocated_bytes'))!=int or not ob.get('volume_id') or not ob.get('file_id'):why.append('IDENTITY_UNKNOWN')
        if not ob.get('archive_verified') or ob.get('archive_sha256')!=ob.get('sha256'):why.append('ARCHIVE_UNKNOWN')
        return {'decision':'KEEP' if why else 'QUARANTINE_ELIGIBLE','reason_codes':why,'version':v,'policy_version':self.policy_version,'dependency_version':dd['version'],'snapshot_utc':utc(),'artifact':ob}
    def internal_candidates(self):
        with self._conn() as c:
            return [r[0] for r in c.execute("SELECT k FROM artifacts WHERE path LIKE ? AND json_extract(body,'$.lifecycle_state') IN ('ARCHIVED','QUARANTINE_ELIGIBLE') ORDER BY rowid LIMIT 512",((self.cleanup_root or '!')+'/%',))]
    def retention(self,artifact_id):
        with self._conn() as c:return self._ret(c,artifact_id)
    def _lease(self,owner,ttl):
        _name(owner)
        if type(ttl) not in (int,float) or not math.isfinite(ttl) or not 0<ttl<=86400:fail('UNKNOWN','TTL out of bounds')
        return uuid.uuid4().hex,time.time()+ttl,birth()
    def acquire_use(self,artifact_id,owner,mode,ttl_s):
        mode={'r':'read','w':'write'}.get(mode,mode)
        if mode not in ('read','write'):fail('UNKNOWN','lease mode')
        tok,exp,b=self._lease(owner,ttl_s)
        with self._tx() as c:
            v,epoch,s,ob=self._gets(c,artifact_id)
            if mode=='write' and ob.get('observation')=='PREEXISTING_INPUT_NOT_A_NEW_WRITE':fail('PROTECTED','preexisting source cannot be written')
            if ob['lifecycle_state'] in ('PURGED','QUARANTINED') or c.execute("SELECT 1 FROM intents WHERE k=? AND state='PENDING'",(artifact_id,)).fetchone():fail('STALE_LEASE','excluded')
            uses=c.execute('SELECT mode,expiry FROM uses WHERE k=?',(artifact_id,)).fetchall()
            if any(t<time.time() or mode=='write' or m=='write' for m,t in uses):fail('STALE_LEASE','conflicting or stale holder')
            c.execute('INSERT INTO uses VALUES(?,?,?,?,?,?,?)',(tok,artifact_id,owner,mode,epoch,exp,b))
            c.execute('UPDATE artifacts SET ver=ver+1 WHERE k=?',(artifact_id,))
        return tok
    def release_use(self,token):
        with self._tx() as c:
            r=c.execute('SELECT k,birth,expiry FROM uses WHERE token=?',(token,)).fetchone()
            if not r or r[1]!=birth() or r[2]<time.time():fail('STALE_LEASE','stale holder requires reconciliation')
            c.execute('DELETE FROM uses WHERE token=?',(token,));c.execute('UPDATE artifacts SET ver=ver+1 WHERE k=?',(r[0],))
    def _begin(self,k,version,owner,ttl,op):
        token,exp,b=self._lease(owner,ttl)
        with self._tx() as c:
            v,epoch,sealed,ob=self._gets(c,k)
            if type(version)!=int or v!=version:fail('CONFLICT','stale version')
            if op=='QUARANTINE' and self._ret(c,k)['decision']!='QUARANTINE_ELIGIBLE':fail('PROTECTED','failed retention checks')
            if op=='RESTORE' and ob['lifecycle_state']!='QUARANTINED':fail('CONFLICT','not quarantined')
            if c.execute("SELECT 1 FROM intents WHERE k=? AND state='PENDING' UNION ALL SELECT 1 FROM uses WHERE k=?",(k,k)).fetchone():fail('STALE_LEASE','already fenced or in use')
            c.execute('UPDATE artifacts SET epoch=epoch+1,ver=ver+1 WHERE k=?',(k,))
            c.execute("INSERT INTO intents VALUES(?,?,?,?,?,?,?,'PENDING',NULL,?)",(token,k,owner,op,epoch+1,exp,b,epoch+1))
        return token
    def begin_quarantine(self,artifact_id,expected_version,owner,ttl_s=60):return self._begin(artifact_id,expected_version,owner,ttl_s,'QUARANTINE')
    def restore(self,artifact_id,expected_version,owner,ttl_s=60):return self._begin(artifact_id,expected_version,owner,ttl_s,'RESTORE')
    def _validate_token(self,c,token):
        r=c.execute("SELECT k,op,epoch,expiry,birth FROM intents WHERE token=? AND state='PENDING'",(token,)).fetchone()
        if not r or r[4]!=birth() or time.time()>r[3]:fail('STALE_LEASE','intent owner/TTL')
        k,op,epoch,*_=r
        if self._gets(c,k)[1]!=epoch or c.execute('SELECT 1 FROM uses WHERE k=?',(k,)).fetchone():fail('STALE_LEASE','epoch/consumer')
        if op=='RESTORE':
            ver,ee,sealed,ob=self._gets(c,k); deps=self._dependencies(c,k)
            old=c.execute('SELECT body FROM attempts WHERE j=? AND a=?',(ob['job_id'],ob['attempt_id'])).fetchone()
            if not sealed or ob.get('lifecycle_state')!='QUARANTINED' or not old or json.loads(old[0]).get('final_state') not in ('PASS','SUCCESS','SUCCEEDED','COMPLETED') or deps['reverse_consumers'] or deps['dependencies'] or deps['active_consumers']:fail('PROTECTED','restore dependency/owner uncertainty')
        if op=='QUARANTINE' and self._ret(c,k,True)['decision']!='QUARANTINE_ELIGIBLE':fail('PROTECTED','retention changed')
        return k,op
    def guarded_action(self,token,callback):
        with self._tx() as c:
            def guard():return self._validate_token(c,token)
            guard();value=callback(guard);return value
    def finish_quarantine(self,token,outcome,evidence):
        if not isinstance(evidence,dict):fail('UNKNOWN','outcome evidence')
        with self._tx() as c:
            k,op=self._validate_token(c,token);v,epoch,s,ob=self._gets(c,k)
            if outcome=='ABORTED':
                if evidence.get('recovered') is not True or evidence.get('observed_location')!={'QUARANTINE':'SOURCE','RESTORE':'QUARANTINE'}[op] or evidence.get('sha256')!=ob.get('sha256'):fail('RECOVERY_REQUIRED','recovery proof mismatch')
                c.execute("UPDATE intents SET state='ABORTED',evidence=? WHERE token=?",(canon(evidence),token));c.execute('UPDATE artifacts SET ver=ver+1 WHERE k=?',(k,));return
            if outcome!={'QUARANTINE' :'QUARANTINED','RESTORE':'RESTORED'}[op]:fail('RECOVERY_REQUIRED','uncertain transition remains fenced')
            if evidence.get('sha256')!=ob.get('sha256'):fail('HASH_MISMATCH','mismatch')
            ob.update(lifecycle_state=outcome)
            c.execute('UPDATE artifacts SET ver=ver+1,body=? WHERE k=?',(canon(ob),k));c.execute('UPDATE intents SET state=?,evidence=? WHERE token=?',(outcome,canon(evidence),token))
    def has_pending_intents(self):
        with self._conn() as c:return bool(c.execute("SELECT EXISTS(SELECT 1 FROM intents WHERE state='PENDING')").fetchone()[0])
    def pending_intent(self,artifact_id):
        with self._conn() as c:
            r=c.execute("SELECT owner,op,epoch,expiry,birth,COALESCE(origin_epoch,epoch) FROM intents WHERE k=? AND state='PENDING'",(artifact_id,)).fetchone()
            return None if not r else dict(zip(('owner','operation','epoch','expiry','birth','origin_epoch'),r))
    def adopt_intent(self,artifact_id,expected_version,owner,ttl_s=60):
        tok,exp,b=self._lease(owner,ttl_s)
        with self._tx() as c:
            v,epoch,_,_=self._gets(c,artifact_id)
            r=c.execute("SELECT token,op,birth,expiry,COALESCE(origin_epoch,epoch) FROM intents WHERE k=? AND state='PENDING'",(artifact_id,)).fetchone()
            if not r or v!=expected_version or r[3]>=time.time() or not _proven_dead(r[2]):fail('RECOVERY_REQUIRED','old identity not proven gone or current')
            c.execute("UPDATE intents SET state='SUPERSEDED' WHERE token=?",(r[0],));c.execute('UPDATE artifacts SET ver=ver+1,epoch=epoch+1 WHERE k=?',(artifact_id,))
            c.execute("INSERT INTO intents VALUES(?,?,?,?,?,?,?,'PENDING',NULL,?)",(tok,artifact_id,owner,r[1],epoch+1,exp,b,r[4]))
        return tok
def _proven_dead(identity):
    # Conservative: if PID is reused, permission denied, or OS query inconclusive, do not adopt.
    try:pid=int(identity.split(':')[0])
    except (ValueError,AttributeError):return False
    if pid<=0:return False
    if os.name!='nt':return Path('/proc').is_dir() and not Path('/proc',str(pid)).exists()
    import ctypes
    from ctypes import wintypes as wt
    k=ctypes.WinDLL('kernel32',use_last_error=True);k.OpenProcess.argtypes=[wt.DWORD,wt.BOOL,wt.DWORD];k.OpenProcess.restype=wt.HANDLE
    h=k.OpenProcess(0x1000, False,pid)
    if h:k.CloseHandle.argtypes=[wt.HANDLE];k.CloseHandle(h);return False
    return ctypes.get_last_error()==87

