"""Native tiny D: NTFS files with injected headroom. No external writers or media render."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from threading import Event
import unittest
from uuid import uuid4
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from cross_evidence12 import ingest
from dual_disk_budget import Bytes, Lane, Sample
from production_gate_adapter import ActiveLease, HostSample, ProductionGate, active_stage_gate
from resource_autonomy12 import CandidateAdmission, GIB
from retention12 import checksum, observe_artifact
from video_lifecycle12 import VideoFacts

ROOT=Path(r"X:\IVA-SAMPLE-VERIFY\evidence\budget")
JOB="upload-cross-fixture"
ATTEMPT=JOB+"-showcase-c00000000001"


def reseal(packet):
    packet["sha256"]=checksum({k:v for k,v in packet.items() if k!="sha256"})
    return packet


@unittest.skipUnless(os.name=="nt" and ROOT.is_dir(),"exact isolated Windows volume only")
class Tests(unittest.TestCase):
    def setUp(self):
        self.root=ROOT/("native-cross-"+uuid4().hex[:10])
        self.root.mkdir()
        self.attempt=self.root/"jobs"/ATTEMPT
        self.attempt.mkdir(parents=True)
        self.frame=self.attempt/"frame.png"
        self.alias=self.attempt/"alias.png"
        self.frame.write_bytes(bytes(range(251))*40)
        os.link(self.frame,self.alias)
        self.facts=VideoFacts(self.root,self.attempt,JOB,ATTEMPT)
        original=self.facts.note(self.frame,"FRAME",ended=self.facts.now(),sha=True)
        self.facts.note(self.alias,"FRAME_ALIAS",active=True,dependencies=(original["artifact_id"],))
        c=0
        def sample():
            nonlocal c
            c+=1
            return HostSample(Sample(26*GIB,80*GIB,float(c)),5*GIB,16*GIB)
        owner=object()
        self.gate=ProductionGate(probe=sample,owner_token=owner)
        self.adapter=CandidateAdmission(self.gate,owner,lambda:dict(c_free=26*GIB,d_free=80*GIB,
                           ram_free=5*GIB,ram_total=16*GIB),scope="IVA12_ISOLATED_CANDIDATE")
        permit=self.adapter.request(JOB,ATTEMPT,Lane.VIDEO).permit
        self.active=ActiveLease(self.gate,permit,self.root,Event())
        self.active.adapter=self.adapter
        self.active.job=JOB
        self.active.attempt=ATTEMPT

    def packet(self):
        return reseal({"schema":1,"observed_at":datetime.now(timezone.utc).isoformat(),
                       "artifacts":list(self.facts.rows.values())})

    def test_video_facts_roundtrip_with_real_link_matches_native(self):
        token=active_stage_gate.set(self.active)
        try:self.facts.snapshot("render-000001")
        finally:active_stage_gate.reset(token)
        x=json.loads((self.attempt/"artifact-growth.jsonl").read_text().splitlines()[0])
        cr=x["resource_cross_evidence"]
        self.assertEqual(cr["result"],"OBSERVED_NO_CREDIT")
        self.assertEqual(cr["deduplicated_aliases"],1)
        self.assertGreater(cr["observed_physical_bytes"],0)
        self.assertEqual(cr["observed_physical_bytes"],x["known_distinct_allocated_bytes"])
        self.assertEqual(cr["native_remaining_d"],24*GIB)
        self.assertEqual(cr["credit_d_bytes"],0)
        self.assertFalse(cr["cleanup_eligible"])
        self.assertEqual(self.active.observe().disk.remaining,Bytes(0,24*GIB))

    def test_resealed_mismatched_alias_blocks_the_native_lane(self):
        b=self.packet()
        b["artifacts"][1]["dependencies"]=["0"*64]
        with self.assertRaisesRegex(ValueError,"encoder_alias_owner_disagreement"):
            ingest(self.active,reseal(b),"encode-start")
        self.assertEqual(self.adapter.before_stage(JOB,ATTEMPT,self.active.permit).reason,
                         "artifact_attribution_disagreement")
        self.assertEqual(self.adapter.request("other","other",Lane.CAD).reason,
                         "artifact_disagreement_or_overrun_hold")

    def test_checksum_and_scope_errors_hold(self):
        b=self.packet()
        b["sha256"]="f"*64
        with self.assertRaisesRegex(ValueError,"snapshot_checksum"):ingest(self.active,b,"encode-start")
        b=self.packet()
        row=observe_artifact(self.root,self.frame.relative_to(self.root).as_posix(),
             scope="CANDIDATE_VIDEO",job_id="different-job",attempt_id=ATTEMPT,role="FRAME")
        b["artifacts"]=[row]
        with self.assertRaisesRegex(ValueError,"snapshot_attempt"):ingest(self.active,reseal(b),"encode-start")

    def test_same_file_conflicting_physical_sizes(self):
        b=self.packet()
        b["artifacts"][0]["allocated_bytes"]+=4096
        with self.assertRaisesRegex(ValueError,"snapshot_physical_disagreement"):
            ingest(self.active,reseal(b),"encode-start")

    def test_detached_fixture_does_not_report_live_lease(self):
        self.facts.snapshot("render-000001")
        x=json.loads((self.attempt/"artifact-growth.jsonl").read_text().splitlines()[0])
        self.assertEqual(x["resource_cross_evidence"]["result"],"DETACHED_NO_NATIVE_LEASE")


if __name__=="__main__":
    unittest.main(verbosity=2)
