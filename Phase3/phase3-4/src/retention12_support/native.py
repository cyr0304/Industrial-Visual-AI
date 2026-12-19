"""Bounded local telemetry and identity-pinned NTFS quarantine move. No delete primitive."""
import ctypes
from ctypes import wintypes as w
from contextlib import contextmanager
import os
from pathlib import Path
import shutil

if os.name == "nt":
    import msvcrt
    K=ctypes.WinDLL("kernel32",use_last_error=True)
    create=K.CreateFileW
    create.restype=w.HANDLE
    create.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID,w.DWORD,w.DWORD,w.HANDLE]
    close=K.CloseHandle
    close.restype=w.BOOL
    close.argtypes=[w.HANDLE]
    invalid=ctypes.c_void_p(-1).value
    rename_info=K.SetFileInformationByHandle
    rename_info.argtypes=[w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD]
    rename_info.restype=w.BOOL
else:
    import fcntl

class Standard(ctypes.Structure):
    _fields_=[("allocation",ctypes.c_int64),("eof",ctypes.c_int64),("links",w.DWORD if os.name=="nt" else ctypes.c_uint32),
              ("pending",ctypes.c_ubyte),("is_directory",ctypes.c_ubyte)]

class Rename(ctypes.Structure):
    _fields_=[("replace_or_flags",ctypes.c_uint32),("root_handle",ctypes.c_void_p),
              ("filename_bytes",ctypes.c_uint32),("filename_start",ctypes.c_uint16)]

@contextmanager
def exclusive(path, *, move=False):
    if os.name == "nt":
        # GENERIC_READ + optional DELETE for handle rename only; no write-data or disposition.
        access=0x80000000 | (0x00010000 if move else 0)
        handle=create(str(path),access,0,None,3,0x00200000,None)
        if not handle or handle==invalid:
            raise OSError(f"exclusive_open_refused_win32_{ctypes.get_last_error()}")
        try:
            fd=msvcrt.open_osfhandle(handle,os.O_RDONLY|os.O_BINARY)
        except BaseException:
            close(handle)
            raise
        with os.fdopen(fd,"rb") as f:
            yield f
    else:
        # Linux only for the isolated rehearsal; cooperating locks, not NTFS share semantics.
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,"rb") as f:
            try: fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError as err: raise OSError("exclusive_open_refused_posix") from err
            yield f

def allocation(f):
    if os.name == "nt":
        s=Standard()
        g=K.GetFileInformationByHandleEx
        g.argtypes=[w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD];g.restype=w.BOOL
        if not g(msvcrt.get_osfhandle(f.fileno()),1,ctypes.byref(s),ctypes.sizeof(s)) or s.pending or s.is_directory:
            raise OSError("allocation_or_file_status_unknown")
        return int(s.allocation)
    return os.fstat(f.fileno()).st_blocks*512

def _rename_held_inner(f,source,target):
    if os.name == "nt":
        encoded=str(target).encode("utf-16-le")
        off=Rename.filename_start.offset
        buf=ctypes.create_string_buffer(max(ctypes.sizeof(Rename),off+len(encoded)+2))
        header=Rename.from_buffer(buf)
        header.replace_or_flags=0
        header.filename_bytes=len(encoded)
        ctypes.memmove(ctypes.addressof(buf)+off,encoded,len(encoded))
        if not rename_info(msvcrt.get_osfhandle(f.fileno()),3,buf,len(buf)):
            raise OSError(f"exclusive_rename_refused_win32_{ctypes.get_last_error()}")
    else:
        current=source.stat()
        pin=os.fstat(f.fileno())
        if (pin.st_dev,pin.st_ino)!=(current.st_dev,current.st_ino):
            raise OSError("path_handle_disagree")
        libc=ctypes.CDLL(None,use_errno=True)
        fn=libc.renameat2
        fn.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
        fn.restype=ctypes.c_int
        if fn(-100,os.fsencode(source),-100,os.fsencode(target),1):
            raise OSError(f"no_replace_rename_refused_errno_{ctypes.get_errno()}")

def volumes(root):
    if os.name=="nt":
        paths={"C":Path("C:/"),"D":Path("D:/")}
    else:
        paths={"fixture":root}
    return {name: shutil.disk_usage(p).free for name,p in paths.items()}

def free_ram():
    if os.name=="nt":
        class Mem(ctypes.Structure):
            _fields_=[("length",w.DWORD),("load",w.DWORD)]+[(k,ctypes.c_uint64) for k in
                    ("total","available","page","pageAvail","va","vaAvail","unused")]
        m=Mem()
        m.length=ctypes.sizeof(m)
        if not K.GlobalMemoryStatusEx(ctypes.byref(m)):
            raise OSError("memory_unknown")
        return int(m.available)
    return int(os.sysconf("SC_AVPHYS_PAGES"))*int(os.sysconf("SC_PAGE_SIZE"))


@contextmanager
def pinned_directories(*paths):
    """Prevent rename/reparse substitution of every ancestor during in-place rename."""
    if os.name!="nt":
        raise OSError("native pinned directories require Windows")
    class Tag(ctypes.Structure):
        _fields_=[("attrs",w.DWORD),("tag",w.DWORD)]
    g=K.GetFileInformationByHandleEx
    g.argtypes=[w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD];g.restype=w.BOOL
    handles=[];seen=set()
    try:
        for p in paths:
            for d in reversed((p,*p.parents)):
                if d==d.parent or d in seen:continue
                # OPEN_REPARSE_POINT + BACKUP_SEMANTICS; share Read+Write, deny Delete.
                handle=create(str(d),0x80,3,None,3,0x02200000,None)
                if not handle or handle==invalid:
                    raise OSError(f"directory_pin_refused_win32_{ctypes.get_last_error()}")
                handles.append(handle)
                t=Tag()
                if not g(handle,9,ctypes.byref(t),ctypes.sizeof(t)) or t.attrs&0x400 or not t.attrs&0x10:
                    raise OSError("directory_is_not_plain")
                seen.add(d)
        yield
    finally:
        for h in reversed(handles):close(h)

def rename_held(f,source,target):
    if os.name=="nt":
        with pinned_directories(source.parent,target.parent):
            a=source.lstat(); b=os.fstat(f.fileno())
            if (a.st_dev,a.st_ino,a.st_nlink)!=(b.st_dev,b.st_ino,b.st_nlink) or b.st_nlink!=1 or a.st_dev!=target.parent.stat().st_dev:
                raise OSError("path_handle_or_same_volume_disagree")
            return _rename_held_inner(f,source,target)
    return _rename_held_inner(f,source,target)
