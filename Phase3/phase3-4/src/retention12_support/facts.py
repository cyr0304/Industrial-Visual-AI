"""Shared IVA-11 read-only facts on NTFS; all policy decisions consume these common IDs."""
import ctypes as c, hashlib, re, shutil, os
from ctypes import wintypes as w
from pathlib import Path,PurePosixPath
from datetime import datetime,timezone
from collections import Counter,defaultdict
H=re.compile('[0-9a-f]{64}')
SCOPES={'PROD_READONLY','ISO_VIDEO','ISO_MAINTENANCE','ISO_CAD','HISTORICAL'}
PROTECTED={'STEP','GLB','QA','MP4','FRAME_LEDGER','APPROVAL','UNIQUE_EVIDENCE','ROLLBACK','DEMO'}
W={'ACTIVE','EXIT_VERIFIED','UNKNOWN'}
Q={'PASS','FAIL','PENDING','NA'}
TRANSITIONS={'CREATED':{'WRITING','UNKNOWN'},'WRITING':{'PRODUCED','UNKNOWN'},'PRODUCED':{'QA_PASSED','UNKNOWN'},
'QA_PASSED':{'CONSUMED','ARCHIVED','UNKNOWN'},'CONSUMED':{'ARCHIVED','UNKNOWN'},
'ARCHIVED':{'QUARANTINE_ELIGIBLE','UNKNOWN'},'QUARANTINE_ELIGIBLE':{'QUARANTINED','UNKNOWN'},
'QUARANTINED':{'RESTORED','UNKNOWN'},'RESTORED':{'ARCHIVED','UNKNOWN'},'UNKNOWN':set()}
def iso(time_s=None):
 return (datetime.now(timezone.utc) if time_s is None else datetime.fromtimestamp(time_s,timezone.utc)).isoformat()
def canonical(s):
 if not isinstance(s,str) or not s or '\\' in s or '|' in s:return False
 p=PurePosixPath(s)
 return (not p.is_absolute() and p.as_posix()==s and bool(p.parts)
         and all(x not in ('.','..') and not x.endswith(('.',' ')) and not re.search(r'[:*?"<>|\x00-\x1f]',x) for x in p.parts))
def aid(scope,job_id,attempt_id,relative_path):
 if scope not in SCOPES or not all(isinstance(k,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,100}',k) for k in (job_id,attempt_id)) or not canonical(relative_path):
  raise ValueError('artifact identity input')
 return hashlib.sha256('|'.join((scope,job_id,attempt_id,relative_path)).encode('utf-8')).hexdigest()
def validate(r):
 if r.get('schema')!=1 or r.get('artifact_id')!=aid(r['scope'],r['job_id'],r['attempt_id'],r['relative_path']):
  raise ValueError('artifact identity mismatch')
 if r['role'] in PROTECTED and r.get('protected') is not True:raise ValueError('formal files must be protected')
 if type(r.get('protected')) is not bool or type(r.get('archive_verified')) is not bool:raise ValueError('flags require boolean')
 if r.get('phase') not in TRANSITIONS or r.get('qa') not in Q or r.get('writer_state') not in W:raise ValueError('unknown status')
 for k in ('allocated_bytes','link_count','mtime_ns','size_bytes'):
  v=r.get(k)
  if (v is not None or k=='size_bytes') and (type(v) is not int or v<0):raise ValueError(k)
 for k in ('created_at','completed_at'):
  if r.get(k) is not None and datetime.fromisoformat(r[k]).tzinfo is None:raise ValueError(k)
 for k,L in (('sha256',64),('file_id',32),('volume_id',16)):
  if r.get(k) is not None and not re.fullmatch('[0-9a-f]{%d}'%L,r[k]):raise ValueError(k)
 if not isinstance(r.get('consumers'),list) or len(set(r['consumers']))!=len(r['consumers']) or not all(H.fullmatch(x) for x in r['consumers']):raise ValueError('consumer IDs')
 return r
artifact_id=aid
class Std(c.Structure):
 _fields_=[('allocation',c.c_longlong),('size',c.c_longlong),('links',w.DWORD),('pending',c.c_ubyte),('directory',c.c_ubyte)]
class FileId(c.Structure):
 _fields_=[('volume',c.c_ulonglong),('id',c.c_ubyte*16)]
if os.name=='nt':
 K=c.WinDLL('kernel32',use_last_error=True)
 op=K.CreateFileW;op.argtypes=(w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID,w.DWORD,w.DWORD,w.HANDLE);op.restype=w.HANDLE
 end=K.CloseHandle;end.argtypes=(w.HANDLE,);end.restype=w.BOOL
 info=K.GetFileInformationByHandleEx;info.argtypes=(w.HANDLE,c.c_int,w.LPVOID,w.DWORD);info.restype=w.BOOL
def physical(p):
 if os.name!='nt':raise OSError('Windows native FileId and physical allocation required')
 hd=op('\\\\?\\'+str(p),0,7,None,3,0x00200000,None)
 if hd==c.c_void_p(-1).value:raise OSError(c.get_last_error(),str(p))
 try:
  s=Std();i=FileId()
  if not info(hd,1,c.byref(s),c.sizeof(s)) or not info(hd,18,c.byref(i),c.sizeof(i)):raise OSError(c.get_last_error(),str(p))
  if s.pending or s.directory:raise ValueError('not stable regular metadata')
  return dict(volume_id=f'{i.volume:016x}',file_id=bytes(i.id).hex(),allocated_bytes=s.allocation,link_count=s.links,size_bytes=s.size)
 finally:end(hd)
def stable_path(root,relative_path):
 if not canonical(relative_path):raise ValueError('unsafe relative pathname')
 root=Path(root);p=root.joinpath(*PurePosixPath(relative_path).parts)
 if root.drive.upper()!='D:' or not p.is_relative_to(root):raise ValueError('wrong volume/scope')
 if any(getattr(q.lstat(),'st_file_attributes',0)&1024 for q in (p,*p.parents)):raise ValueError('reparse')
 if p.resolve(strict=True)!=p or not p.is_file():raise ValueError('file escapes bound root')
 return p
def hash_file(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def artifact(root,relative_path,*,scope,job_id,attempt_id,role,qa='PENDING',phase='WRITING',writer_state='UNKNOWN',
             writer_id=None,consumers=(),completed_at=None,archive_verified=False,protected=True,include_sha=False):
 p=stable_path(root,relative_path)
 before=p.stat();i=physical(p);hash1=hash_file(p) if include_sha else None;after=p.stat()
 if i['size_bytes']!=before.st_size or (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino):
  raise ValueError('unstable file in census')
 row=dict(schema=1,scope=scope,job_id=job_id,attempt_id=attempt_id,artifact_id=aid(scope,job_id,attempt_id,relative_path),
          role=role,relative_path=relative_path,created_at=iso(getattr(before,'st_birthtime',before.st_ctime)),completed_at=completed_at,
          **i,sha256=hash1,mtime_ns=before.st_mtime_ns,writer_state=writer_state,writer_id=writer_id,
          consumers=sorted(consumers),qa=qa,phase=phase,archive_verified=archive_verified,protected=protected)
 return validate(row)
def physical_key(r):
 return (r.get('volume_id'),r.get('file_id'))
def same_artifact(a,b):
 validate(a);validate(b)
 return all(a.get(k)==b.get(k) for k in ('artifact_id','allocated_bytes','volume_id','file_id','mtime_ns','size_bytes','sha256'))
def transition(a,b):
 if not same_artifact(a,b) or b['phase'] not in TRANSITIONS[a['phase']]:return False
 if b['phase'] in {'ARCHIVED','QUARANTINE_ELIGIBLE','QUARANTINED','RESTORED'}:
  return (b['scope']=='ISO_MAINTENANCE' and b['protected'] is False and b['archive_verified'] is True
          and b['writer_state']=='EXIT_VERIFIED' and not b['consumers'] and b['qa']=='PASS'
          and b['link_count']==1 and all(physical_key(b)) and b['sha256'] is not None)
 return True
def allocated_distinct(rows):
 groups=defaultdict(set);ignored=0;names=0
 for r in rows:
  validate(r);k=physical_key(r);n=r.get('allocated_bytes')
  if not all(k) or n is None:ignored+=1
  else:groups[k].add(n);names+=1
 return dict(known_distinct_allocated_bytes=sum(next(iter(v)) for v in groups.values() if len(v)==1),
             known_file_ids=sum(len(v)==1 for v in groups.values()),
             alias_names_not_counted=names-len(groups),unknown=ignored+sum(len(v)!=1 for v in groups.values()))
def free():
 return {d:shutil.disk_usage(d+':/').free for d in ('C','D')}
def snapshot(rows,before,after,*,stage,writer_proof='UNKNOWN',credit='UNKNOWN'):
 return dict(schema=1,observed_at=iso(),stage=stage,volumes={d:{'before_bytes':before[d],'after_bytes':after[d]} for d in ('C','D')},
             **allocated_distinct(rows),writer_proof=writer_proof,active_billed_attribution=credit)
