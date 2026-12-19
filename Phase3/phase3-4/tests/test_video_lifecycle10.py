import json,tempfile,unittest,shutil
from pathlib import Path
from datetime import datetime,timezone,timedelta
from PIL import Image,PngImagePlugin
import video_artifact_lifecycle10 as v
class VideoProof(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.base=Path(self.tmp.name).resolve()
 def png(self,p,color,when='then'):
  text=PngImagePlugin.PngInfo()
  for k,val in {'Date':when,'File':str(p),'RenderTime':when,'Title':'retained'}.items():text.add_text(k,val)
  Image.new('RGB',(7,11),color).save(p,pnginfo=text)
 def test_known_metadata_only(self):
  a=self.base/'a.png';b=self.base/'b.png';self.png(a,'red');self.png(b,'red','now')
  self.assertNotEqual(v.digest(a),v.digest(b))
  self.assertEqual(v.strip_new_png_volatile_metadata(a),3)
  self.assertEqual(v.strip_new_png_volatile_metadata(b),3)
  self.assertEqual(v.digest(a),v.digest(b))
  with Image.open(a) as q:self.assertEqual(q.getpixel((0,0)),(255,0,0));self.assertEqual(q.info['Title'],'retained');self.assertNotIn('Date',q.info)
  self.assertEqual(v.strip_new_png_volatile_metadata(a),0)
  self.png(b,'blue');v.strip_new_png_volatile_metadata(b);self.assertNotEqual(v.digest(a),v.digest(b))
 def test_corrupt_png_fails_closed_without_output_replacement(self):
  p=self.base/'bad.png';self.png(p,'red');d=bytearray(p.read_bytes());d[-1]^=1;p.write_bytes(d)
  with self.assertRaisesRegex(ValueError,'CRC'):v.strip_new_png_volatile_metadata(p)
  self.assertEqual(p.read_bytes(),d);self.assertFalse(p.with_suffix('.metadata.part').exists())
 def test_path_and_incomplete_frame_proof(self):
  p=self.base/'frames.json';p.write_text(json.dumps({'frames-000002/000001.png':'0'*64}))
  with self.assertRaisesRegex(ValueError,'canonical'):v.verified_frame_ledger(p,1)
 def test_historic_review_without_lifecycle_refused(self):
  s=self.base/('a'*64);s.mkdir();p=s/'frames.json';p.write_text(json.dumps({'frames-000001/000001.png':'0'*64}))
  record=dict(candidate=s.name+'/candidate.mp4',status='PASS',media_qa=dict(status='PASS',full_decode=True,frames=1,frame_ledger_sha256=v.digest(p),video_sha256='0'*64))
  with self.assertRaisesRegex(ValueError,'legacy approval'):v.approved_frame_certificate(self.base,record,1)
 def test_expiry_invalid_never_action(self):
  row=dict(schema=2,phase='MEDIA_QA_PASS_COMPLETE_DECODE',dependency_on_older_png=False)
  r=v.candidate_status(row,now=datetime.now(timezone.utc),current_receipt_matches=True,payload_archive_sha_verified=True,consumer_census_complete=True,consumer_count=0,writer_exit_verified=True)
  self.assertEqual(r,'HOLD_RETENTION_UNPROVEN')
 def test_tools_and_policy_pinned_in_new_proof(self):
  a=self.base/'a';s=a/('a'*64);s.mkdir(parents=True)
  mp=s/'ok.mp4';mp.write_bytes(b'previously verified fixture standin')
  c=s/'configuration.json';c.write_text('{}')
  p=s/'frames.json';p.write_text(json.dumps({'frames-000001/000001.png':'0'*64}))
  q=dict(status='PASS',full_decode=True,frames=1,frame_ledger_sha256=v.digest(p),video_sha256=v.digest(mp))
  q=v.make_terminal_proof(a,s,config=dict(blend_sha256='0'*64,scene_manifest_sha256='0'*64),tools={'x':'1'*64},media_qa=q,final=mp,ended=datetime.now(timezone.utc).isoformat())
  self.assertEqual(q['retention_policy_sha256'],v.digest(v.TOOL_FILE))
  self.assertEqual(q['lifecycle_engine_sha256'],v.digest(Path(v.__file__)))
