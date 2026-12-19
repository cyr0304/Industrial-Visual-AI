"""Process-local restricted proof window. Its presence closes public mutations; expiry NEVER opens them."""
import datetime as dt,hashlib,hmac,json,os,re,secrets
from contextvars import ContextVar
from pathlib import Path
from iva14_facts import _plain
FLANGE_SHA='19f170933aa7c30cdeb3332c6de32e3ecfd46ddafbaf9fea42403896519e99ee'
SIZE=55727
_window=ContextVar('iva14_private_probe_context',default=None)
def present(control):
    # Even malformed, unreadable or stale control closes ordinary public writes.
    for marker in ('local-probe-latched','local-probe-only.json'):
        try:(control/marker).lstat();return True
        except FileNotFoundError:continue
        except OSError:return True
    return False
def blob(path,lim):
    _plain(path,check_file=True)
    with path.open('rb') as f:b=f.read(lim+1)
    if not b or len(b)>lim:raise ValueError('invalid local canary control size')
    return b
def sign(key,body):
    return hmac.new(key,json.dumps(body,ensure_ascii=True,sort_keys=True,separators=(',',':')).encode(),hashlib.sha256).hexdigest()
def dpapi(data,*,seal=False):
    """Current OS user only. No popup, portable key, network, credentials, or machine-wide flag."""
    import ctypes
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_=[('count',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]
    buf=(ctypes.c_ubyte*len(data)).from_buffer_copy(data);src=Blob(len(data),buf);dst=Blob()
    fn=ctypes.windll.crypt32.CryptProtectData if seal else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src),None,None,None,None,1,ctypes.byref(dst)):raise ValueError('operator key not accessible to this OS user')
    try:return ctypes.string_at(dst.data,dst.count)
    finally:
        ctypes.memset(dst.data,0,dst.count);ctypes.windll.kernel32.LocalFree(ctypes.cast(dst.data,ctypes.c_void_p))
def grant(rt,scheduler,c):
    try:
        # Private key is random 256-bit bytes stored by the local operator in a private ACL-controlled file,
        # never transmitted to HTTP or written into a receipt. Nonce binds to this exact native boot only.
        if blob(rt.control/'local-probe-latched',64)!=b'PUBLIC_WRITES_CLOSED_V1':return None
        key=dpapi(blob(rt.control/'local-probe-key.dpapi',2048))
        native=scheduler.production
        if len(key)!=32 or not native or native.draining or scheduler._frozen():return None
        n=blob(rt.control/'local-probe-only.json',2048)
        def no_dupes(pairs):
            d={}
            for k,v in pairs:
                if k in d:raise ValueError('duplicate grant field')
                d[k]=v
            return d
        pkt=json.loads(n,object_pairs_hook=no_dupes)
        if set(pkt)!={'body','mac'}:return None
        b=pkt['body'];known={'schema','purpose','scope','job','source_sha256','source_bytes','frames','controller','pid','issued_utc','expires_utc','modes'}
        if set(b)!=known or not hmac.compare_digest(sign(key,b),pkt['mac']):return None
        if b['schema']!=1 or b['purpose']!='ONE_NATIVE_FLANGE_30' or b['scope']!=rt.scope or b['source_sha256']!=FLANGE_SHA or b['source_bytes']!=SIZE or b['frames']!=30:return None
        if b['controller']!=native.nonce or b['pid']!=os.getpid() or not re.fullmatch('upload-[0-9a-f]{16}',b['job']) or b['job']!=c['tiny_job'] or b['job'] not in c['canary_jobs']:return None
        if b['modes']!={k:c[k] for k in ('budget','video','cleanup')}:return None
        now=dt.datetime.now(dt.timezone.utc);start=dt.datetime.fromisoformat(b['issued_utc']);end=dt.datetime.fromisoformat(b['expires_utc'])
        if start.utcoffset()!=dt.timedelta(0) or end.utcoffset()!=dt.timedelta(0) or not start<=now<end or (end-start).total_seconds()>1800:return None
        return b
    except (OSError,TypeError,ValueError,KeyError,RuntimeError):return None
def permitted(rt,scheduler):
    ctx=_window.get()
    if not ctx or ctx[0] is not rt.probe_cap or not isinstance(ctx[1],dict):return False
    return grant(rt,scheduler,rt.config())==ctx[1]
