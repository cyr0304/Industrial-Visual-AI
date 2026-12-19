"""Bounded actual ZIP restore proof against independently extracted fixture artifacts."""
import hashlib
from pathlib import PurePosixPath
import re
import stat
from zipfile import ZipFile

from storage_retention import read, safe, sha

ZIP="independent-archive.zip"
PIN="archive-proof.json"
LIMIT=128*(1 << 20)
ENTRIES=5000
HEX=re.compile(r"[0-9a-f]{64}")

def pin(root,extract):
    proof=safe(root,PIN)
    if proof.stat().st_size>4096 or proof.stat().st_nlink!=1:raise ValueError("Unexpected archive proof size")
    entry=read(proof)
    if (not isinstance(entry,dict) or set(entry)!={"schema","archive","archive_sha256","manifest_sha256"}
        or type(entry["schema"]) is not int or entry["schema"]!=1 or entry["archive"]!=ZIP
        or any(not isinstance(entry[k],str) or not HEX.fullmatch(entry[k]) for k in ("archive_sha256","manifest_sha256"))):
        raise ValueError("Invalid bounded archive proof")
    if safe(extract,"sha256.json").stat().st_size>(1<<20):raise ValueError("Archive manifest limit")
    return sha(proof)

def member_name(name):
    if (not name or "\\" in name or len(name)>500 or name.endswith("/")
        or PurePosixPath(name).is_absolute() or PurePosixPath(name).as_posix()!=name
        or ".." in PurePosixPath(name).parts or ":" in name):
        raise ValueError("Archive has an invalid member path")
    return name

def proof_for(root,extract,pinned,requested):
    """Check actual bounded ZIP bytes and independent restored bytes for requested members."""
    fp=safe(root,PIN); archive=safe(root,ZIP); mf=safe(extract,"sha256.json")
    if (not HEX.fullmatch(pinned) or pin(root,extract)!=pinned or
        archive.stat().st_size>LIMIT or archive.stat().st_nlink!=1 or mf.stat().st_nlink!=1):
        raise ValueError("Archive seal changed or not an independently retained ZIP")
    p=read(fp)
    if sha(archive)!=p["archive_sha256"] or sha(mf)!=p["manifest_sha256"]:
        raise ValueError("ZIP or extracted inventory hash differs from sealed proof")
    expected=read(mf)
    if (not isinstance(expected,dict) or not 0<len(expected)<=ENTRIES
        or any(not isinstance(v,str) or not HEX.fullmatch(v) for v in expected.values())):
        raise ValueError("Malformed extracted member inventory")
    chosen={}
    for name in requested:
        member_name(name)
        hexhash=expected.get(name)
        restored=safe(extract,name)
        if not hexhash or sha(restored)!=hexhash:
            raise ValueError("Extracted bytes differ from archive inventory")
        chosen[name]=(hexhash,restored.stat().st_size)
    seen=set(); size=0
    with ZipFile(archive) as z:
        infos=z.infolist()
        if not 0<len(infos)<=ENTRIES:raise ValueError("Archive member count exceeds envelope")
        for i in infos:
            name=member_name(i.filename)
            fold=name.casefold()
            mode=(i.external_attr>>16)&0xffff
            if (i.orig_filename!=i.filename or i.is_dir() or (mode and stat.S_IFMT(mode) not in (0,stat.S_IFREG))
                or i.flag_bits&1 or fold in seen or name not in expected):
                raise ValueError("Encrypted, duplicate, unknown, or non-regular archive member")
            seen.add(fold);size+=i.file_size
            if size>LIMIT:raise ValueError("Archive inflated bytes exceed guarded envelope")
            # Reject unsupported ordinary Win components in all listed paths without extracting.
            safe(extract,name)
            if name not in chosen:continue
            need,n=chosen[name]
            if i.file_size!=n:raise ValueError("ZIP member size mismatch")
            with z.open(i) as stream:
                h=hashlib.sha256();count=0
                while b:=stream.read(1<<20):
                    count+=len(b)
                    if count>n:raise ValueError("ZIP member exceeds inventory")
                    h.update(b)
            if count!=n or h.hexdigest()!=need:raise ValueError("ZIP member SHA mismatch")
        if len(seen)!=len(expected) or {k.casefold() for k in expected}!=seen:
            raise ValueError("Exact archive and independently extracted member sets differ")
    if sha(fp)!=pinned or sha(archive)!=p["archive_sha256"] or sha(mf)!=p["manifest_sha256"]:
        raise ValueError("Archive evidence changed during validation")
    return {"pin_sha256":pinned,"zip_sha256":p["archive_sha256"],"manifest_sha256":p["manifest_sha256"],
            "members":{k:v[0] for k,v in sorted(chosen.items())}}
