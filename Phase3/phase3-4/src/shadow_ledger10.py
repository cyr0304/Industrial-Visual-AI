"""Advisory-only disk ledger. This module is never imported by the production gate."""
from collections import Counter
from dataclasses import dataclass
from threading import RLock
import time
G=2**30
CAP=24*G
FLOOR=32*G
LANES={'CAD','VIDEO'}
def natural(v):
    if type(v) is not int or v<0: raise ValueError('invalid bytes')
    return v
@dataclass(frozen=True)
class FileGrowth:
    id: str
    allocated: int
    baseline: int
    exclusive_owner_verified: bool
@dataclass
class Lease:
    cap: int
    upload: int=0
    due: int=0
    sample: object=None
    held: bool=False
class Ledger:
    def __init__(self,volume,*,now=None,max_age=4):
        if not volume or max_age<=0: raise ValueError('volume or stale policy')
        self.volume=volume; self.now=now or time.monotonic; self.max_age=max_age
        self.items={}; self.lock=RLock()
    def attach(self,key,volume,stamp,files,*,next_required=0):
        with self.lock:
            l=self.items[key]
            l.due=natural(next_required)
            if volume!=self.volume or not 0<=self.now()-stamp<=self.max_age or not files:
                l.sample=None; return
            grows={}
            for f in files:
                if not f.id or f.id in grows or not f.exclusive_owner_verified:
                    l.sample=None; return
                grows[f.id]=max(0,natural(f.allocated)-natural(f.baseline))
            l.sample=(stamp,grows)
    def advise(self,physical_free,requested=0):
        natural(physical_free); natural(requested)
        with self.lock:
            owned=Counter()
            usable={}
            for key,l in self.items.items():
                if not l.held and l.sample and 0<=self.now()-l.sample[0]<=self.max_age:
                    usable[key]=l.sample[1];owned.update(l.sample[1].keys())
            rows={}; over=False
            for key,l in self.items.items():
                d=usable.get(key)
                proven=d is not None and all(owned[f]==1 for f in d)
                seen=sum(d.values()) if proven else None
                over|=(seen is not None and seen>l.cap)
                remaining=max(l.due,l.cap-min(seen or 0,l.cap))
                rows[key]={'attributed_allocated_bytes':seen,'physical_attribution':'VERIFIED' if proven else 'UNKNOWN',
                           'remaining_bytes':remaining,'upload_in_flight_bytes':l.upload,'held_unconfirmed_exit':l.held}
            uploads=sum(l.upload for l in self.items.values())
            fixed=physical_free-FLOOR-uploads-sum(l.cap for l in self.items.values())
            shadow=physical_free-FLOOR-uploads-sum(r['remaining_bytes'] for r in rows.values())
            return dict(physical_free_bytes=physical_free,absolute_floor_bytes=FLOOR,rows=rows,fixed_available_bytes=fixed,
                        shadow_available_bytes=shadow,delta_bytes=shadow-fixed,overrun=over,
                        shadow_can_fit=not over and shadow>=requested,advisory_only=True)
    def claim(self,lane,attempt,physical_free,cap=CAP,upload=0):
        if lane not in LANES or not attempt: raise ValueError('invalid key')
        natural(cap);natural(upload)
        if not cap or cap>CAP:raise ValueError('advisory task cap outside studied bounds')
        key=(lane,attempt)
        with self.lock:
            if key in self.items:
                old=self.items[key]
                return (not old.held) and old.cap==cap and old.upload==upload
            if any(k[0]==lane for k in self.items):return False
            if not self.advise(physical_free,cap+upload)['shadow_can_fit']:return False
            self.items[key]=Lease(cap,upload); return True
    def handoff_upload(self,key):
        with self.lock:
            l=self.items[key]
            if l.held:raise ValueError('writer unresolved')
            l.upload=0 # Once queue receipt owns it; do not double-debit a stage estimate.
    def finish(self,key,*,writer_tree_exit_verified=False):
        with self.lock:
            if key not in self.items:return False
            old=self.items[key]
            if not writer_tree_exit_verified:
                old.held=True;old.sample=None;return False
            del self.items[key];return True
    def snapshot(self):
        with self.lock:
            return {'schema':1,'volume':self.volume,'open':[[*k,v.cap,v.upload,v.due] for k,v in self.items.items()]}
    @classmethod
    def recover(cls,record,volume,*,now=None):
        if record.get('schema')!=1 or record.get('volume')!=volume:raise ValueError('untrusted snapshot')
        obj=cls(volume,now=now)
        for lane,attempt,cap,upload,due in record['open']:
            k=(lane,attempt)
            if lane not in LANES or not attempt or any(x[0]==lane for x in obj.items) or not 0<natural(cap)<=CAP:raise ValueError('invalid lease')
            obj.items[k]=Lease(cap,natural(upload),natural(due),held=True)
        return obj
def model_class(*,instances,brep_faces,triangles,width,height,frames,calibrated_key):
    if not all(type(v) is int and v>0 for v in (instances,brep_faces,triangles,width,height,frames)):
        return 'U'
    if width>1280 or height>720 or frames>600 or instances>108 or brep_faces>2000 or triangles>500000:
        return 'L'
    if calibrated_key=='flange' and instances==1 and brep_faces<=64 and triangles<=20000:return 'S'
    if calibrated_key in ('weldment','gear_pump') and instances<=108:return 'M'
    return 'U'
