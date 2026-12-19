"""NTFS-only filesystem evidence for the IVA14 maintenance actor; no delete API."""
from __future__ import annotations
import ctypes as c
from ctypes import wintypes as w
import hashlib
import os
import stat
from pathlib import Path
from retention12_support import native as nt
from retention12_support.facts import FileId, Std


class Hold(RuntimeError):
    def __init__(self, code, why):
        self.code = code
        super().__init__(code + ': ' + why)


def require(ok, code, why):
    if not ok:
        raise Hold(code, why)


def plain_file(path):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and
            not getattr(st, 'st_file_attributes', 0) & 0x400, 'PROTECTED',
            'not a plain singly linked file')


def security(h):
    # Owner, group and DACL. A same-volume handle rename preserves the original
    # NTFS object, including data streams and security; do not rewrite ACLs.
    adv = c.WinDLL('advapi32', use_last_error=True)
    get = adv.GetKernelObjectSecurity
    get.argtypes = [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, c.POINTER(w.DWORD)]
    get.restype = w.BOOL
    n = w.DWORD()
    get(h, 7, None, 0, c.byref(n))
    require(0 < n.value <= 1024 * 1024, 'UNKNOWN', 'cannot size security descriptor')
    buf = c.create_string_buffer(n.value)
    if not get(h, 7, buf, n.value, c.byref(n)):
        raise c.WinError(c.get_last_error())
    return hashlib.sha256(buf.raw[:n.value]).hexdigest()


def held_snapshot(f):
    import msvcrt
    h = msvcrt.get_osfhandle(f.fileno())
    info = nt.K.GetFileInformationByHandleEx
    info.argtypes = [w.HANDLE, c.c_int, w.LPVOID, w.DWORD]
    info.restype = w.BOOL
    class Basic(c.Structure):
        _fields_ = [('created', c.c_longlong), ('accessed', c.c_longlong),
                    ('modified', c.c_longlong), ('changed', c.c_longlong), ('attrs', w.DWORD)]
    v, s, b = FileId(), Std(), Basic()
    for typ, dest in [(18, v), (1, s), (0, b)]:
        if not info(h, typ, c.byref(dest), c.sizeof(dest)):
            raise c.WinError(c.get_last_error())
    require(s.links == 1 and not s.pending and not s.directory and not b.attrs & 0x400,
            'PROTECTED', 'alias/pending/nonregular')
    require(0 <= s.size <= 64 * 1024**2 and s.allocation >= 0, 'RESOURCE_HOLD',
            'item outside bounded maintenance profile')
    f.seek(0)
    digest = hashlib.file_digest(f, 'sha256').hexdigest()
    return dict(sha256=digest, logical_bytes=s.size, allocated_bytes=s.allocation,
                volume_id=f'{v.volume:016x}', file_id=bytes(v.id).hex(),
                security_descriptor_sha256=security(h), creation_filetime=b.created,
                write_filetime=b.modified, attributes=b.attrs)


def inspect_file(path):
    require(os.name == 'nt', 'PROTECTED', 'NTFS handle required')
    path = Path(path)
    with nt.pinned_directories(path.parent):
        plain_file(path)
        with nt.exclusive(path) as f:
            return held_snapshot(f)


from contextlib import contextmanager

@contextmanager
def single_maintenance(root):
    """One Windows service-session-independent maintenance operation per pinned root."""
    key = hashlib.sha256(str(root).casefold().encode()).hexdigest()
    k = nt.K
    create = k.CreateMutexW
    create.argtypes = [w.LPVOID, w.BOOL, w.LPCWSTR]
    create.restype = w.HANDLE
    wait = k.WaitForSingleObject
    wait.argtypes = [w.HANDLE, w.DWORD]
    wait.restype = w.DWORD
    release = k.ReleaseMutex
    release.argtypes = [w.HANDLE]; release.restype = w.BOOL
    h = create(None, False, 'Global\\IVA14-C-'+key)
    if not h:
        raise c.WinError(c.get_last_error())
    try:
        state = wait(h, 0)
        require(state in (0, 0x80), 'RESOURCE_HOLD', 'maintenance cycle busy or lock unavailable')
        try:
            yield
        finally:
            release(h)
    finally:
        nt.close(h)
