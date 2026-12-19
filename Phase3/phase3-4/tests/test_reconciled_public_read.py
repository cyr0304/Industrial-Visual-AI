"""External GET contract tests. All media/ledger bytes are synthetic; not confirmation of a real 2IN film."""
import datetime,hashlib,sqlite3,json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace as NS
base=Path(__file__).resolve().parents[1];sys.path[:0]=[str(base/'src'),str(base.parent/'tools/orchestrator')]
from upload_variants import Variants
from iva14_runtime import _publication_id,Runtime
from iva14_facts import Store
from showcase_structure import structure_plan
try:import iva14_cad_adoption as c
except ModuleNotFoundError:import iva14_recovered_public_read as c
class Fence(unittest.TestCase):
 def setUp(self):
  td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup);w=self.w=Path(td.name)/'work';j=self.j=c.JOB;s=self.s='IVA14_FIXTURE';a=self.a=c.video_attempt(s)
  self.mock=patch.object(c,'effective',return_value=True);self.mock.start();self.addCleanup(self.mock.stop)
  def write(p,d):
   p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(d if isinstance(d,bytes) else json.dumps(d).encode());return hashlib.sha256(p.read_bytes()).hexdigest()
  self.write=write;v=self.v=Variants(w,None,None)
  def root(rel):return w/rel
  d=self.dir=w/'jobs'/a;cad=w/'cad'/j
  man={'nodes':[{'id':str(i),'mesh_id':'m','solid_id':'s','glb_mesh_index':i} for i in range(9)]}
  from showcase_parity import bind
  import iva14_reconciled_publication as ip
  h='1'*64;man['artifacts']={'glb':{'sha256':h}}
  for i,n in enumerate(man['nodes']):n.update(glb_node_index=i,source_brep={'step_entity':'#'+str(i)})
  hman=write(cad/c.PATHS['manifest'],man);base=structure_plan(man)
  layout=dict(schema='iva.viewer.displacements/v2',glb=h,manifest=hman,can_expand=True,rows=[[str(i),True,i,'s','#'+str(i),[.001*(i+1),0,0]] for i in range(9)])
  plan,_=bind(man,layout,base,h,hman);self.assertEqual(plan['seconds'],24)
  pin=patch.object(ip,'SEALED_VIEWER_LAYOUT',plan['layout_sha256']);pin.start();self.addCleanup(pin.stop)
  self.write(cad/'state.json',{'artifacts':{k:{'path':c.PATHS[k],'sha256':hman if k=='manifest' else h} for k in ('manifest','glb','glb_qa','blend')}})
  self.write(v.record_path(j,'unified'),{'status':'PASS','attempt':a})
  file=self.f=d/'media/final.mp4';self.b=b'SYNTHETIC-UNIT-FIXTURE-NOT-VIDEO';mh=write(file,self.b)
  st=self.st={'job':a,'status':'PASS','quality_class':'PRODUCTION_SHOWCASE','candidate':'media/final.mp4',
  'config':{'product_id':j,'template':'unified','input_sha256':c.SOURCE,'seconds':24,'showcase_plan':plan,'viewer_layout':layout,'scene_manifest_sha256':hman,'glb_sha256':h,'glb_qa_sha256':h,'blend_sha256':h},
  'media_qa':{'status':'PASS','width':1920,'height':1080,'fps':30,'frames':720,'full_decode':True,'video_sha256':mh,'viewer_parity':dict(layout=plan['layout_sha256'],solver=plan['solver_sha256'],frames=720,restored=True,full_expansion=True)}}
  write(d/'state.json',st);fid='final-artifact'
  payload={'final_rel':file.relative_to(w).as_posix(),'final_sha256':mh,'template':'unified','input_sha256':c.SOURCE,'writer_exit_verified':True}
  for role in ('qa','ledger'):
   p=file.parent/('media-qa.json' if role=='qa' else 'ledger.json');payload[role+'_sha256']=write(p,st['media_qa'] if role=='qa' else {'unit':role});payload[role+'_rel']=p.relative_to(w).as_posix()
  self.ev={'event_id':_publication_id(j,a),'kind':'AUDIT_PUBLICATION_READY','scope':s,'job_id':j,'attempt_id':a,'artifact_id':fid,'payload':payload}
  self.at={'job_id':j,'scope':s,'attempt_id':a,'lane':'video','final_state':'PASS','finished_utc':'2026-12-09T05:45:00Z','lifecycle_managed':True}
  self.ar={'scope':s,'job_id':j,'attempt_id':a,'role':'MP4','lifecycle_state':'QA_PASSED','sha256':mh,'logical_bytes':len(self.b)}
  rows=self.rows={('event',_publication_id(j,a)):self.ev,('attempt',(j,a)):self.at,('artifact',fid):self.ar}
  rt=v.runtime14=NS(scope=s,work=w,store=NS(scope=s,work=w,read=lambda k,key:rows.get((k,key)),artifact_id=lambda j,a,rel:fid));rt.public_allowed=lambda j,a:Runtime.public_allowed(rt,j,a)
 def get(self):return self.v.video(self.j,'unified')
 def test_valid_synthetic_managed_publication(self):self.assertEqual(self.get(),self.f)
 def test_internal_finalize_remains_available_before_promotion(self):
  self.rows.pop(('event',_publication_id(self.j,self.a)))
  self.assertEqual(self.v.media(self.j,'unified',self.a,c.SOURCE),self.f);self.assertIsNone(self.get())
 def test_v1_or_changed_layout_or_changed_qa_never_advertised(self):
  import iva14_reconciled_publication as ip
  with patch.object(ip,'SEALED_VIEWER_LAYOUT','0'*64):self.assertIsNone(self.get())
  with patch.dict(self.st['config']['showcase_plan'],policy='IVA-VIDEO-SIMPLE-001/v1'):
   self.write(self.dir/'state.json',self.st);self.assertIsNone(self.get())
  self.write(self.dir/'state.json',self.st);self.write(self.f.parent/'media-qa.json',{'status':'PASS'});self.assertIsNone(self.get())
 def test_shadow_even_with_outbox_refused(self):
  for x in (None,False,1):
   self.at['lifecycle_managed']=x;self.assertIsNone(self.get())
 def test_unbound_or_missing_proof(self):
  for row,k,vals in ((self.at,'scope',['foreign']),(self.at,'job_id',['foreign']),(self.at,'finished_utc',[None]),(self.at,'final_state',['RUNNING']),(self.ev,'artifact_id',['foreign']),(self.ev,'scope',['foreign']),(self.ev['payload'],'writer_exit_verified',[False]),(self.ar,'role',['GLB']),(self.ar,'sha256',['e'*64]),(self.ar,'logical_bytes',[len(self.b)+1,True,0,1<<40])):
   for val in vals:
    with self.subTest(k=k,val=val),patch.dict(row,{k:val}):self.assertIsNone(self.get())
 def test_smoke_old_or_malformed_adaptive(self):
  for k,val in [('showcase_plan',None),('seconds',36),('seconds',1),('seconds','24')]:
   with patch.dict(self.st['config'],{k:val}):self.write(self.dir/'state.json',self.st);self.assertIsNone(self.get())
 def test_hard_caps(self):
  for path,limit in ((self.v.record_path(self.j,'unified'),65536),(self.dir/'state.json',512*1024),(self.f.parent/'media-qa.json',2*1024*1024),(self.f.parent/'ledger.json',4*1024*1024)):
   saved=path.read_bytes()
   with self.subTest(path=path.name):
    with path.open('r+b') as f:f.truncate(limit+1)
    self.assertIsNone(self.get());path.write_bytes(saved)
 def test_wrong_file_length_or_tamper(self):
  self.f.write_bytes(self.b+b'x');self.assertIsNone(self.get())
  self.f.write_bytes(b'?'*len(self.b));self.assertIsNone(self.get())
 def test_sealed_source_bad_length_refused(self):
  with self.assertRaises(ValueError):c.read(self.f,size=len(self.b)+1)
if __name__=='__main__':unittest.main()