import tempfile,unittest,json,hashlib,sys
from pathlib import Path
from types import SimpleNamespace as NS
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'tools'/'orchestrator'))
from showcase_history import projection,migration_label
from upload_variants import Variants
S='upload-0000000000000001';O='upload-0000000000000002';A=O+'-unified-123456abcdef';H='a'*64
class Test(unittest.TestCase):
 def setUp(self):
    self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);root=Path(self.tmp.name);w=root/'work'
    self.v=Variants(w,None,None);control=root/'control';self.rec=control/'history-showcase'/(S+'.json')
    def write(path,data):path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(data),encoding='utf8')
    self.write=write
    self.original={'id':S,'input_sha256':H,'display_mode':'standard'};write(self.v.paths(S)[0]/'receipt.json',self.original)
    self.dst={'id':O,'input_sha256':H,'display_mode':'unified','display_name':migration_label(S)};write(self.v.paths(O)[0]/'receipt.json',self.dst)
    self.pointer=self.v.record_path(O,'unified');write(self.pointer,{'attempt':A,'status':'PASS'})
    file=w/'jobs'/A/'media'/'movie.mp4';file.parent.mkdir(parents=True);file.write_bytes(b'immutable-unit-fixture');h=hashlib.sha256(file.read_bytes()).hexdigest();self.file=file
    payload={'template':'unified','writer_exit_verified':True,'input_sha256':H,'final_sha256':h,'final_rel':file.relative_to(w).as_posix()}
    for name in ['qa','ledger']:
        p=file.with_name(name+'.json');write(p,{'passed':True});payload[name+'_sha256']=hashlib.sha256(p.read_bytes()).hexdigest();payload[name+'_rel']=p.relative_to(w).as_posix()
    self.ev={'kind':'AUDIT_PUBLICATION_READY','artifact_id':'k','job_id':O,'attempt_id':A,'payload':payload}
    self.a={'final_state':'PASS'}; data={'attempt':self.a,'artifact':{'job_id':O,'attempt_id':A,'sha256':h,'lifecycle_state':'QA_PASSED'},'event':self.ev}
    self.v.runtime14=NS(control=control,work=w,store=NS(read=lambda k,i:data[k],artifact_id=lambda *args:'k'))
    self.v.media=lambda *args:file
    self.row={'schema':1,'source_job_id':S,'source_sha256':H,'state':'READY','archival_count':3,'owner_job_id':O,'attempt_id':A,'sha256':h,'artifact_id':'k'}
 def get(self):return projection(self.v,S,{'variants':[]})['showcase_migration']
 def ready(self):self.write(self.rec,self.row);return self.get()
 def test_default(self):self.assertEqual(self.get()['state'],'WAITING');self.assertFalse(self.rec.exists())
 def test_new_not_shadowed(self):self.assertNotIn('showcase_migration',projection(self.v,O,{'variants':[]}))
 def test_success(self):m=self.ready();self.assertEqual(m['state'],'READY');self.assertEqual(m['artifact']['owner_job_id'],O)
 def test_poison(self):
    for field,val in [('source_job_id',O),('source_sha256','x'),('owner_job_id',S),('attempt_id',O+'-showcase-123456abcdef'),('sha256','a'*64),('artifact_id','foreign'),('artifact_id',None),('artifact_id','')]:
        with self.subTest(field=field):
            self.write(self.rec,{**self.row,field:val});self.assertEqual(self.get()['state'],'FAILED')
 def test_replaced(self):self.file.write_bytes(b'changed');self.assertNotIn('artifact',self.ready())
 def test_unfinished(self):self.a['final_state']='RUNNING';self.assertNotIn('artifact',self.ready())
 def test_stale_pointer(self):self.write(self.pointer,{'status':'PASS','attempt':'stale'});self.assertNotIn('artifact',self.ready())
 def test_missing_ledger(self):self.file.with_name('ledger.json').unlink();self.assertNotIn('artifact',self.ready())
 def test_reused_source(self):self.write(self.v.paths(O)[0]/'receipt.json',{**self.dst,'display_name':'OTHER.step'});self.assertNotIn('artifact',self.ready())
 def test_http_short_rejects_legacy_exemption(self):
    self.v.runtime14.public_allowed=lambda j,a:True
    self.v.describe=lambda job:{'variants':[{'template':'unified','video_url':'/native'}]}
    self.write(self.v.work/'jobs'/A/'state.json',{'config':{'seconds':16},'media_qa':{'video_sha256':self.row['sha256']}})
    self.assertEqual(self.v.video(O,'unified'),self.file)
    self.ev['kind']='AUDIT_OTHER';self.assertIsNone(self.v.video(O,'unified'))
    self.ev['kind']='AUDIT_PUBLICATION_READY';self.ev['payload']['writer_exit_verified']=False;self.assertIsNone(self.v.video(O,'unified'))
    self.ev['payload']['writer_exit_verified']=True;self.a['final_state']='RUNNING';self.assertIsNone(self.v.video(O,'unified'))
    self.v.runtime14=None;self.assertIsNone(self.v.video(O,'unified'))
 def test_real_frame_progress(self):
    self.write(self.rec,{**self.row,'state':'RUNNING'});self.write(self.pointer,{'attempt':A,'status':'RUNNING'})
    path=self.v.work/'jobs'/A/'state.json';self.write(path,{'job':A,'config':{'product_id':O,'seconds':16},'stages':{'render-000001':{'status':'PASS'},'render-000031':{'status':'RUNNING'}}})
    m=self.get();self.assertEqual(m['progress_pct'],6);self.assertNotIn('artifact',m)
 def test_waitstates(self):
    for s in ['WAITING','RUNNING','UNAVAILABLE','FAILED']:
        self.write(self.rec,{**self.row,'state':s,'progress_pct':120});m=self.get();self.assertNotIn('progress_pct',m);self.assertNotIn('artifact',m);self.assertEqual(m['state'],s)
if __name__=='__main__':unittest.main()
