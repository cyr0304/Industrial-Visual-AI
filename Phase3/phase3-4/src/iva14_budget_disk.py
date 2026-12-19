"""Bounded metadata-only census of the native job folder; observed allocation, never admission credit."""
import ctypes as C
from ctypes import wintypes as W
import os
import stat
from pathlib import Path
from time import monotonic
from iva14_budget_telemetry import utc


class FileId(C.Structure):
    _fields_=[("volume",C.c_uint64),("identity",C.c_ubyte*16)]


class Standard(C.Structure):
    _fields_=[("allocation",C.c_int64),("logical",C.c_int64),("links",W.DWORD),
              ("pending",C.c_ubyte),("directory",C.c_ubyte)]


def file_facts(path):
    lib=C.WinDLL("kernel32",use_last_error=True)
    op=lib.CreateFileW;op.restype=W.HANDLE
    op.argtypes=[W.LPCWSTR,W.DWORD,W.DWORD,C.c_void_p,W.DWORD,W.DWORD,W.HANDLE]
    close=lib.CloseHandle;close.argtypes=[W.HANDLE]
    query=lib.GetFileInformationByHandleEx;query.argtypes=[W.HANDLE,C.c_int,C.c_void_p,W.DWORD]
    # FILE_READ_ATTRIBUTES only, share read/write/delete, don't follow outstanding reparse points.
    h=op(str(path),0x80,7,None,3,0x00200000,None)
    if h in (None,C.c_void_p(-1).value):raise OSError("unavailable file attributes")
    try:
        f=FileId();s=Standard()
        if not query(h,18,C.byref(f),C.sizeof(f)) or not query(h,1,C.byref(s),C.sizeof(s)) or s.pending or s.directory:
            raise OSError("identity or allocation unavailable")
        final=lib.GetFinalPathNameByHandleW; final.argtypes=[W.HANDLE,W.LPWSTR,W.DWORD,W.DWORD]
        name=C.create_unicode_buffer(32768);n=final(h,name,len(name),0)
        if n<=0 or n>=len(name) or os.path.normcase(name.value.removeprefix("\\\\?\\"))!=os.path.normcase(str(path)):
            raise OSError("changed file path")
        return (int(f.volume),bytes(f.identity)),int(s.allocation),int(s.links)
    finally:close(h)


def census(work,job,attempt,lane,*,limit=3600,seconds=.09):
    stamp=utc(); t=monotonic()
    result={"sample_utc":stamp,"coverage":"UNKNOWN","allocated_distinct_bytes":None,
            "temporary_allocated_bytes":None,"known_lower_bound_bytes":None,
            "scope":"native private output subtree, not all temporary directories; never authorize credit",
            "attribution":"OBSERVATION_ONLY","reclaimed_bytes":None}
    if work is None or os.name!="nt":return result
    root=Path(work).absolute()
    if lane=="CAD":dest=root/"cad"/job
    elif lane=="VIDEO":dest=root/"jobs"/attempt
    else:return result
    seen={}; temps=set(); incomplete=False; count=0; names=0
    try:
        for p in (root,dest.parent,dest):
            try: row=p.lstat()
            except FileNotFoundError:
                result.update(coverage="PATH_NOT_PRESENT",allocated_distinct_bytes=0,
                              temporary_allocated_bytes=0,known_lower_bound_bytes=0);return result
            if not stat.S_ISDIR(row.st_mode) or row.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return result
        stack=[(dest,False)]
        while stack and count<limit and monotonic()-t<seconds:
            folder,is_tmp=stack.pop()
            with os.scandir(folder) as entries:
                for entry in entries:
                    count+=1
                    if count>limit or monotonic()-t>=seconds:incomplete=True;break
                    row=entry.stat(follow_symlinks=False)
                    if row.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        incomplete=True; continue
                    temp=is_tmp or entry.name.casefold() in ("tmp",".tmp",".temp","temp") or entry.name.casefold().startswith("frames-") or entry.name.casefold().endswith(".part")
                    if stat.S_ISDIR(row.st_mode):
                        stack.append((Path(entry.path),temp));continue
                    if not stat.S_ISREG(row.st_mode):
                        incomplete=True;continue
                    try: key,amt,nlink=file_facts(Path(entry.path))
                    except OSError:incomplete=True;continue
                    names+=1
                    if key in seen and seen[key][0]!=amt:incomplete=True
                    old=seen.get(key,(amt,0,nlink))
                    seen[key]=(amt,old[1]+1,nlink)
                    if temp:temps.add(key)
        incomplete=bool(stack) or incomplete
    except (OSError,AttributeError):incomplete=True
    total=sum(a for a,_,_ in seen.values())
    incomplete=incomplete or any(found!=links for _,found,links in seen.values())
    result.update(coverage="PARTIAL" if incomplete else "METADATA_CENSUS",
        observed_names=names,distinct_files=len(seen),known_lower_bound_bytes=total,
        allocated_distinct_bytes=None if incomplete else total,
        temporary_allocated_bytes=None if incomplete else sum(seen[key][0] for key in temps),
        elapsed_ms=round(1000*(monotonic()-t),2))
    return result

