"""Exercise production handler error paths (real HTTP, loopback-only temp directory); no service reconfiguration."""
import datetime as dt,hashlib,json,os,sys,tempfile,threading,time,unittest,urllib.error,urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from contextlib import contextmanager
from unittest.mock import patch,Mock
from iva14_window import dpapi,sign,grant,present,_window,FLANGE_SHA,SIZE
from iva14_runtime import Runtime
from upload_server import UploadScheduler,Handler
from resource_guard import AdmissionPaused
class WindowAcceptance(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=os.getenv('IVA14_C_FIXTURE_BASE'));self.addCleanup(tmp.cleanup)
        self.p=p=Path(tmp.name);(p/'work').mkdir()
        self.job='upload-a3abab84e0a87b19';self.key=os.urandom(32)
        self.cfg=c=dict(tiny_job=self.job,canary_jobs=[self.job],budget='SHADOW',video='SHADOW',cleanup='SHADOW')
        rt=Runtime.__new__(Runtime);rt.scope='IVA14_FIXTURE';rt.control=p;rt.work=p/'work';rt.probe_cap=object();rt.config=lambda:c
        self.rt=rt; self.sc=sc=UploadScheduler.__new__(UploadScheduler);sc.runtime14=rt;self.hard=False
        sc.production=SimpleNamespace(nonce='0'*32,draining=False,frozen=lambda:self.hard)
        sc.cad_pending=set();sc.films={};sc.dual_gate=SimpleNamespace(lifecycle_counts=lambda:{})
        (p/'local-probe-key.dpapi').write_bytes(dpapi(self.key,seal=True));(p/'local-probe-latched').write_bytes(b'PUBLIC_WRITES_CLOSED_V1')
        self.body=dict(schema=1,purpose='ONE_NATIVE_FLANGE_30',scope=rt.scope,job=self.job,source_sha256=FLANGE_SHA,source_bytes=SIZE,frames=30,controller=sc.production.nonce,pid=os.getpid(),issued_utc=dt.datetime.now(dt.timezone.utc).isoformat(),expires_utc=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(minutes=5)).isoformat(),modes={k:c[k] for k in ('budget','video','cleanup')})
        self.packet()
    def packet(self,key=None,**change):
        b={**self.body,**change};(self.p/'local-probe-only.json').write_text(json.dumps(dict(body=b,mac=sign(key or self.key,b))),'utf8')
    def test_private_cap_is_bound_to_boot_sha_ttl_stage_and_no_hard_freeze(self):
        self.assertEqual(grant(self.rt,self.sc,self.cfg),self.body)
        for change in (dict(source_sha256='a'*64),dict(source_bytes=33),dict(frames=600),dict(pid=os.getpid()+1),dict(job='upload-e7de0bb2b0491516'),dict(modes={}),dict(expires_utc='2000-01-01T00:00:00+00:00')):
            self.packet(**change);self.assertIsNone(grant(self.rt,self.sc,self.cfg));self.assertTrue(self.sc._public_closed())
        self.packet(key=os.urandom(32));self.assertIsNone(grant(self.rt,self.sc,self.cfg))
        self.packet();fake=_window.set((object(),self.body))
        try:
            with self.assertRaises(AdmissionPaused):self.sc._check_new_mutation()
        finally:_window.reset(fake)
        cap=_window.set((self.rt.probe_cap,self.body))
        try:
            self.sc._check_new_mutation();self.hard=True
            with self.assertRaises(AdmissionPaused):self.sc._check_new_mutation()
        finally:_window.reset(cap)
    def test_real_http_rejects_upload_retry_variant_even_bad_or_missing_grant(self):
        service=ThreadingHTTPServer(('127.0.0.1',0),Handler);service.scheduler=self.sc
        thread=threading.Thread(target=service.serve_forever,daemon=True);thread.start();self.addCleanup(service.server_close);self.addCleanup(service.shutdown)
        # Checked host/origin must be legitimate; a legitimate local user still cannot mutate.
        port=service.server_port;url=f'http://127.0.0.1:{port}'
        for state in ('signed','expired','bad','removed'):
            if state=='expired':self.packet(expires_utc='2001-01-01T00:00:00+00:00')
            if state=='bad':(self.p/'local-probe-only.json').write_text('{}')
            if state=='removed':(self.p/'local-probe-only.json').rename(self.p/'archived-grant.json')
            for endpoint in ('/upload','/api/tasks/'+self.job+'/cad-retry','/api/tasks/'+self.job+'/video-variants'):
                req=urllib.request.Request(url+endpoint,data=b'{}',headers={'Origin':url,'Content-Type':'application/json'})
                with self.assertRaises(urllib.error.HTTPError) as failure:urllib.request.urlopen(req)
                self.assertEqual(failure.exception.code,503)
                self.assertEqual(json.load(failure.exception)['code'],'PRODUCTION_FROZEN')
    def test_only_one_embedded_flange_ingresses_with_no_generic_override(self):
        src=Path(os.environ['IVA14_CRASH_FIXTURE'])/'ControlState/probe.step'
        data=src.read_bytes();self.assertEqual(hashlib.sha256(data).hexdigest(),FLANGE_SHA)
        (self.p/'probe.step').write_bytes(data);(self.p/'native-probe.json').write_text(json.dumps(dict(schema=1,job=self.job,sha256=FLANGE_SHA)))
        def accept(name,data,h,mode,*,internal_probe):
            self.assertIs(internal_probe,self.rt.probe_cap);self.sc._check_new_mutation();return self.job
        self.sc.submit=Mock(side_effect=accept);self.rt._probe(self.sc,self.cfg);self.rt._probe(self.sc,self.cfg)
        self.assertEqual(self.sc.submit.call_count,1)
        with self.assertRaises(AdmissionPaused):self.sc._check_new_mutation()
