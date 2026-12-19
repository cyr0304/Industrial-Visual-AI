"""External-only reader for the one recovered CAD owner. No enqueue, promotion, repair or writes on GET."""
import json
SEALED_VIEWER_LAYOUT="7d836356faac8ef04be3a19a76ddf7c660aa498766e113d06331d363fff68eb8"
def published_only(v,job,template,*,contract):
    if job!=contract.JOB or template!='unified':return None
    try:
        rt=v.runtime14
        if rt.scope!=rt.store.scope or rt.work!=v.work or rt.store.work!=rt.work:return None
        a=contract.video_attempt(rt.scope)
        if not contract.effective(rt.store,job,template,attempt=a):return None
        read=lambda p,cap:json.loads(contract.read(p,max_bytes=cap).decode('utf-8-sig'))
        ptr=read(v.record_path(job,template),64*1024)
        if (ptr.get('status'),ptr.get('attempt'))!=('PASS',a):return None
        at=rt.store.read('attempt',(job,a))
        if (not isinstance(at,dict) or at.get('lifecycle_managed') is not True or
                (at.get('lane'),at.get('scope'),at.get('job_id'),at.get('attempt_id'),at.get('final_state'))!=('video',rt.scope,job,a,'PASS')
                or not at.get('finished_utc') or not rt.public_allowed(job,a)):return None
        s=read(rt.work/'jobs'/a/'state.json',512*1024); cfg=s['config']; q=s['media_qa']
        if (s.get('job'),s.get('status'),s.get('quality_class'))!=(a,'PASS','PRODUCTION_SHOWCASE'):return None
        if (cfg.get('input_sha256'),cfg.get('product_id'),cfg.get('template'))!=(contract.SOURCE,job,template):return None
        from showcase_structure import structure_plan,verified_duration
        m=read(rt.work/'cad'/job/contract.PATHS['manifest'],contract.SIZES['manifest'])
        # No legacy/smoke exemption: plan must be exactly the one derived from this sealed source.
        from showcase_parity import V2
        plan=cfg.get('showcase_plan') or {}
        if plan.get('policy')!=V2 or plan.get('layout_sha256')!=SEALED_VIEWER_LAYOUT or plan.get('moved')!=9 or not verified_duration(cfg,q,m):return None
        if q.get('full_decode') is not True or (q.get('status'),q.get('width'),q.get('height'),q.get('fps'))!=('PASS',1920,1080,30):return None
        # Bound the cost of a faulty/sparse replacement before the shared native verifier streams these files.
        from iva14_facts import _rel,_plain
        from iva14_runtime import _publication_id
        ev=rt.store.read('event',_publication_id(job,a))
        if not ev or (ev.get('scope'),ev.get('job_id'),ev.get('attempt_id'),ev.get('kind'))!=(rt.scope,job,a,'AUDIT_PUBLICATION_READY'):return None
        pub=ev['payload']; key=rt.store.artifact_id(job,a,_rel(pub['final_rel']))
        if key!=ev.get('artifact_id'):return None
        ar=rt.store.read('artifact',key)
        if (not ar or (ar.get('scope'),ar.get('role'),ar.get('job_id'),ar.get('attempt_id'))!=(rt.scope,'MP4',job,a)
                or type(ar.get('logical_bytes')) is not int or not 0<ar['logical_bytes']<=256*1024*1024):return None
        final=rt.work/_rel(pub['final_rel'])
        if final.parent.parent!=rt.work/'jobs'/a:return None
        for role,maximum in (('qa',2*1024*1024),('ledger',4*1024*1024),('final',ar['logical_bytes'])):
            path=rt.work/_rel(pub[role+'_rel'])
            if path.parent!=final.parent:return None
            _plain(path,check_file=True); length=path.stat().st_size
            if not 0<length<=maximum or role=='final' and length!=maximum:return None
        qa_path=rt.work/_rel(pub['qa_rel'])
        if read(qa_path,2*1024*1024)!=q:return None
        from showcase_history import native_target
        return native_target(v,job,a,contract.SOURCE,q['video_sha256'])[1]
    except (OSError,AttributeError,RuntimeError,ValueError,TypeError,KeyError):return None
