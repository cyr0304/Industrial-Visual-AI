"""Frame dependency records for independent render attempts; no production cleanup actions."""
from datetime import datetime,timedelta,timezone
from pathlib import Path,PureWindowsPath
import hashlib,json,re,stat,zlib,tempfile
HEX=re.compile(r'[0-9a-f]{64}')
NAME=re.compile(r'frames-([0-9]{6})/([0-9]{6})\.png')
TOOL_FILE=Path(__file__).with_name('video-frame-retention.json')
def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def regular_relative(root,p):
    root=root.resolve(strict=True)
    if not p.is_relative_to(root) or p.resolve(strict=True)!=p:raise ValueError('path escapes exact attempt')
    for q in [p,*p.parents]:
        if not q.is_relative_to(root):break
        s=q.lstat()
        if getattr(s,'st_file_attributes',0)&0x400 or stat.S_ISLNK(s.st_mode):raise ValueError('linked attempt component')
    if not p.is_file():raise ValueError('non-file artifact')
    return p
def policy_days(path=TOOL_FILE):
    data=json.loads(path.read_bytes())
    val=data.get('frame_retention_days')
    if data.get('schema')!=1 or type(val) is not int or not 7<=val<=180:raise ValueError('invalid retention days')
    return val
def approved_frame_certificate(review_root,state,count):
    # An approval still binds to exact old media and exact frame-byte ledger. Never resolves any old PNG.
    root=review_root.resolve(strict=True)
    pth=PureWindowsPath(state['candidate'])
    if pth.is_absolute() or pth.drive or len(pth.parts)!=2 or not HEX.fullmatch(pth.parts[0]) or not pth.name.lower().endswith('.mp4'):
        raise ValueError('unexpected approved media path shape')
    meta=state['media_qa']
    if state.get('status')!='PASS' or meta.get('full_decode') is not True or meta.get('status')!='PASS' or meta.get('frames')!=count:
        raise ValueError('approved review quality or frame count unavailable')
    link=regular_relative(root,root/pth.parts[0]/'frames.json')
    v=verified_frame_ledger(link,count)
    if v!=meta['frame_ledger_sha256']:raise ValueError('approved frame ledger SHA mismatch')
    proof_pointer=state.get('frame_lifecycle') or {}
    ptr=PureWindowsPath(proof_pointer.get('path',''))
    if ptr.parts!=(pth.parts[0],'video-lifecycle.json') or not HEX.fullmatch(str(proof_pointer.get('sha256',''))):
        raise ValueError('legacy approval needs a new independent review; never reinterpret its byte certificate')
    f=regular_relative(root,root.joinpath(*ptr.parts))
    if digest(f)!=proof_pointer['sha256']:raise ValueError('lifecycle metadata mismatch')
    proof=json.loads(f.read_bytes())
    if (proof.get('normalization')!='png-known-volatile-text-v1' or proof.get('frame_ledger_sha256')!=v
            or proof.get('media_sha256')!=meta['video_sha256'] or proof.get('phase')!='MEDIA_QA_PASS_COMPLETE_DECODE'):
        raise ValueError('review lifecycle certificate mismatch')
    return v

PNG_SIGNATURE=b"\x89PNG\r\n\x1a\n"
VOLATILE_PNG_TEXT={b"File",b"Date",b"RenderTime"}
def strip_new_png_volatile_metadata(path):
    """Remove only nonvisual Blender stamp text; keep every other chunk byte-exact."""
    if path.stat().st_size>64*1024**2:raise ValueError('frame PNG exceeds proof limit')
    original=path.read_bytes()
    if not original.startswith(PNG_SIGNATURE):raise ValueError('not PNG')
    view=memoryview(original);i=8;spans=[];end=False;discarded=0
    while i<len(original):
        off=i
        if i+12>len(original):raise ValueError('truncated PNG header')
        ln=int.from_bytes(view[i:i+4],"big")
        chunk=bytes(view[i+4:i+8]);data=view[i+8:i+8+ln];i+=ln+12
        if i>len(original) or (zlib.crc32(view[off+4:i-4])&0xffffffff)!=int.from_bytes(view[i-4:i],"big"):
            raise ValueError('PNG chunk shape or CRC mismatch')
        if chunk in (b"tEXt",b"zTXt",b"iTXt") and bytes(data[:80]).partition(b"\0")[0] in VOLATILE_PNG_TEXT:
            discarded+=1
        else:
            spans.append((off,i))
        if chunk==b"IEND":
            if i!=len(original) or ln!=0:raise ValueError('invalid PNG end')
            end=True
            break
    if not end:raise ValueError('missing PNG end')
    if not discarded:return 0
    with tempfile.NamedTemporaryFile(mode="wb",dir=path.parent,prefix=path.name+"-",suffix=".metadata.part",delete=False) as f:
        temp=Path(f.name)
        f.write(PNG_SIGNATURE)
        for lo,hi in spans:f.write(view[lo:hi])
    temp.replace(path)
    return discarded

def verified_frame_ledger(p,count):
    if type(count) is not int or not 1<=count<=10000 or p.stat().st_size>2*1024**2:raise ValueError('ledger size')
    raw=p.read_bytes();rows=json.loads(raw);seen=set()
    if not isinstance(rows,dict) or len(rows)!=count:raise ValueError('invalid frame count')
    for n,h in rows.items():
        m=NAME.fullmatch(n.replace('\\','/'))
        if not m or not isinstance(h,str) or not HEX.fullmatch(h):raise ValueError('invalid frame ledger entry')
        group,i=map(int,m.groups())
        if i<1 or i>count or group!=1+30*((i-1)//30) or i in seen:raise ValueError('non-canonical frame set')
        seen.add(i)
    return hashlib.sha256(raw).hexdigest()
def make_terminal_proof(target,store,*,config,tools,media_qa,final,ended,approved_sha=None):
    root=target.resolve(strict=True)
    if store.parent!=root or store.resolve()!=store or not HEX.fullmatch(store.name):raise ValueError('private store required')
    if media_qa.get('status')!='PASS' or media_qa.get('full_decode') is not True:raise ValueError('requires terminal full decode')
    count=media_qa['frames'];ledger=regular_relative(store,store/'frames.json')
    frame_sha=verified_frame_ledger(ledger,count)
    if frame_sha!=media_qa['frame_ledger_sha256'] or (approved_sha is not None and frame_sha!=approved_sha):
        raise ValueError('candidate frame identity failed')
    final=regular_relative(store,final)
    if digest(final)!=media_qa['video_sha256']:raise ValueError('published MP4 changed after decode')
    cfg=regular_relative(store,store/'configuration.json')
    bound_tools={k:tools[k] for k in sorted(tools)}
    if not bound_tools or not all(isinstance(v,str) and HEX.fullmatch(v) for v in bound_tools.values()):raise ValueError('missing executable provenance')
    dt=datetime.fromisoformat(ended)
    if dt.tzinfo is None:raise ValueError('explicit completion timezone required')
    days=policy_days()
    return dict(schema=2,attempt=target.name,job_id=config.get('product_id'),attempt_id=target.name,private_frame_store=store.name,frame_ledger='frames.json',frame_count=count,
                dependency_on_older_png=False,approval_metadata_sha256=approved_sha,phase='MEDIA_QA_PASS_COMPLETE_DECODE',normalization='png-known-volatile-text-v1',
                ended=ended,eligible_after=(dt+timedelta(days=days)).isoformat(),retention_days=days,
                frame_ledger_sha256=frame_sha,media_sha256=media_qa['video_sha256'],media=final.name,
                scene_sha256=config['blend_sha256'],cad_scene_manifest_sha256=config['scene_manifest_sha256'],
                configuration_sha256=digest(cfg),tools_sha256=bound_tools,retention_policy_sha256=digest(TOOL_FILE),lifecycle_engine_sha256=digest(Path(__file__)),auto_remove=False)
def candidate_status(data,*,now,current_receipt_matches,payload_archive_sha_verified,consumer_census_complete,consumer_count,writer_exit_verified):
    if data.get('schema')!=2 or data.get('phase')!='MEDIA_QA_PASS_COMPLETE_DECODE' or data.get('dependency_on_older_png') is not False:
        return 'HOLD_LEGACY_OR_UNBOUND'
    try:dt=datetime.fromisoformat(data['eligible_after'])
    except (KeyError,TypeError,ValueError):return 'HOLD_RETENTION_UNPROVEN'
    if dt.tzinfo is None or now.tzinfo is None or now<dt:return 'HOLD_RETENTION'
    if not all((current_receipt_matches,consumer_census_complete,writer_exit_verified)) or consumer_count!=0:
        return 'HOLD_WRITER_OR_DEPENDENCY'
    if not payload_archive_sha_verified:return 'HOLD_RESTORE_UNPROVEN'
    return 'MANUAL_REVIEW_ONLY'
