from pathlib import Path
import unittest,inspect,tempfile,json
from datetime import timezone,datetime
import video_job as v
from video_artifact_lifecycle10 import make_terminal_proof,digest
class LatestBoundary(unittest.TestCase):
 def test_recovery_gate_placement(self):
  s=inspect.getsource(v.run_job)
  q=s[s.index('        # Prove decoded bytes'):s.index('    except StagePressureHold')]
  self.assertLess(q.index('save(retention_path, proof)'),q.index('upload_quota.check(force=True)'))
  self.assertLess(q.index('upload_quota.check(force=True)'),q.index('publish_pending=True'))
  self.assertLess(q.index('publish_pending=True'),q.index('video.replace(final)'))
  self.assertLess(q.index('video.replace(final)'),q.index('state.update(status="PASS"'))
 def test_preinstall_proof_verifies_actual_decode_bytes_at_nested_part_path(self):
  with tempfile.TemporaryDirectory() as root:
   p=Path(root).resolve();d=p/('a'*64);m=d/'media';m.mkdir(parents=True)
   old=m/'review.part.mp4';old.write_bytes(b'validated fixture previously scanned by media QA')
   (d/'configuration.json').write_text('{}')
   ledger=d/'frames.json';ledger.write_text(json.dumps({'frames-000001/000001.png':'0'*64}))
   qa=dict(status='PASS',full_decode=True,frames=1,frame_ledger_sha256=digest(ledger),video_sha256=digest(old))
   k=dict(blend_sha256='0'*64,scene_manifest_sha256='0'*64)
   proof=make_terminal_proof(p,d,config=k,tools={'x':'1'*64},media_qa=qa,final=old,ended=datetime.now(timezone.utc).isoformat())
   self.assertEqual(proof['media_sha256'],qa['video_sha256'])
   self.assertFalse((d/'formal.mp4').exists())
   old.write_bytes(b'different bytes')
   with self.assertRaisesRegex(ValueError,'MP4 changed'):
    make_terminal_proof(p,d,config=k,tools={'x':'1'*64},media_qa=qa,final=old,ended=datetime.now(timezone.utc).isoformat())
