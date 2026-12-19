import hashlib
from pathlib import Path
import sys
from threading import Barrier, Thread
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))

from resource_autonomy12 import (CandidateAdmission, Features, Observation, Profile, qualified_allocation,
                                 GIB, CAD_STANDARD, STANDARD, FALLBACK)
from dual_disk_budget import Admission, Bytes, Lane, Sample
from production_gate_adapter import HostSample, ProductionGate

S_CAD=Features("CAD",45000,1,1000,True,CAD_STANDARD,True)
M_VIDEO=Features("VIDEO",200000,10,50000,True,STANDARD,True)


def observations(lane):
    f=S_CAD if lane=="CAD" else M_VIDEO
    return [Observation(str(i)*64,f.grade,lane,f.profile,True,2**30,2**29,
                        "NATIVE_COMPLETE_OWNED_PEAK", vram_peak=2**29) for i in range(3)]


def video_observations():
    return observations("VIDEO")+[
        Observation("0"*64,"M","VIDEO",STANDARD,False,2**30,2**29,"NATIVE_COMPLETE_OWNED_PEAK",
                    "ENCODE_FAILURE",2**29),
        Observation("0"*64,"M","VIDEO",STANDARD,True,2**30,2**29,"NATIVE_COMPLETE_OWNED_PEAK",
                    "RETRY",2**29)]


class ResourceAutonomyTests(unittest.TestCase):
    def setUp(self):
        self.host=dict(c_free=26*GIB,d_free=90*GIB,ram_free=16*GIB,
                       ram_total=24*GIB,c_writer_source_clear=True,vram_free=4*GIB)
        self.clock=0
        self.token=object()
        self.native=ProductionGate(probe=self.native_probe,owner_token=self.token)

    def native_probe(self):
        self.clock+=.01
        h=self.host
        return HostSample(Sample(h["c_free"],h["d_free"],self.clock),h["ram_free"],h["ram_total"])

    def gate(self, rows=(), mixed=False):
        return CandidateAdmission(self.native,self.token,lambda:self.host,Profile(rows),
                                  scope="IVA12_ISOLATED_CANDIDATE",permit_mixed=mixed)

    def test_features_and_sample_dedup(self):
        self.assertEqual(S_CAD.grade,"S")
        self.assertEqual(M_VIDEO.grade,"M")
        self.assertEqual(Features("CAD",100,1,1000,False,CAD_STANDARD,True).grade,"U")
        self.assertEqual(Features("VIDEO",100,1,1000,True,("4k",),True).grade,"U")
        self.assertEqual(Features("VIDEO",100,999,1000,True,STANDARD,True).grade,"L")
        p=Profile([observations("CAD")[0]]*5).forecast(S_CAD)
        self.assertEqual((p.independent_count,p.qualified_count,p.disk.d),(1,1,FALLBACK))

    def test_stratum_complete_peak_not_terminal_or_host_delta(self):
        p=Profile(observations("CAD")).forecast(S_CAD)
        self.assertEqual((p.method,p.disk.d),("CALIBRATED_CANDIDATE",6*GIB))
        p=Profile(observations("VIDEO")).forecast(M_VIDEO)
        self.assertEqual(p.disk.d,FALLBACK)
        p=Profile(video_observations()).forecast(M_VIDEO)
        self.assertEqual((p.method,p.disk.d),("CALIBRATED_CANDIDATE",8*GIB))

    def test_strict_floors_and_reserved_pressure(self):
        g=self.gate()
        self.host["c_free"]=25*GIB-1
        self.assertEqual(g.request("a","one",Lane.CAD).reason,"critical_host_floor")
        self.host["c_free"]=25*GIB
        self.host["d_free"]=32*GIB-1
        self.assertEqual(g.request("a","one",Lane.CAD).reason,"critical_host_floor")
        self.host["d_free"]=56*GIB-1
        self.assertEqual(g.request("a","one",Lane.CAD).reason,"projected_d_below_reserve")
        self.host["d_free"]=56*GIB
        self.assertIsNotNone(g.request("a","one",Lane.CAD).permit)

    def test_fifo_keeps_order_and_unverified_exit_blocks(self):
        g=self.gate(mixed=True)
        a=g.request("a","one",Lane.CAD).permit
        self.assertIsNotNone(a)
        self.assertEqual(g.request("b","two",Lane.VIDEO).reason,"uncalibrated_serial_fallback")
        self.assertEqual(g.request("c","three",Lane.CAD).reason,"fifo_wait")
        with self.assertRaises(RuntimeError):
            g.finish("a","one",a,writers_exited=lambda:False)
        self.assertEqual(g.request("b","two",Lane.VIDEO).reason,"uncalibrated_serial_fallback")
        g.finish("a","one",a,writers_exited=lambda:True)
        self.assertEqual(g.request("c","three",Lane.CAD).reason,"fifo_wait")
        self.assertIsNotNone(g.request("b","two",Lane.VIDEO).permit)
        self.assertEqual(g.request("a","one",Lane.CAD).reason,"attempt_already_started")

    def test_mixed_requires_targeted_proof_and_ram_gpu(self):
        g=self.gate(observations("CAD")+video_observations(),mixed=True)
        self.assertIsNotNone(g.request("a","one",Lane.CAD,S_CAD).permit)
        self.host["c_writer_source_clear"]=False
        self.assertEqual(g.request("b","two",Lane.VIDEO,M_VIDEO).reason,"mixed_concurrency_not_qualified")
        self.host["c_writer_source_clear"]=True
        self.host["ram_free"]=5*GIB
        self.assertEqual(g.request("b","two",Lane.VIDEO,M_VIDEO).reason,"mixed_ram_headroom")
        self.host["ram_free"]=16*GIB
        self.host["vram_free"]=GIB
        self.assertEqual(g.request("b","two",Lane.VIDEO,M_VIDEO).reason,"mixed_vram_headroom_unproven")
        self.host["vram_free"]=4*GIB
        self.assertIsNotNone(g.request("b","two",Lane.VIDEO,M_VIDEO).permit)

    def test_one_native_lease_per_lane_when_threads_race(self):
        g=self.gate(observations("CAD")+video_observations(),mixed=True)
        barrier=Barrier(3)
        decisions=[]
        def try_one(job):
            barrier.wait()
            decisions.append(g.request(job,"one",Lane.CAD,S_CAD))
        threads=[Thread(target=try_one,args=(x,)) for x in ("a","b")]
        for t in threads:t.start()
        barrier.wait()
        for t in threads:t.join()
        self.assertEqual(sum(x.permit is not None for x in decisions),1)
        self.assertIn("same_lane_or_job_serial",[x.reason for x in decisions])

    def test_alias_refresh_single_credit_and_stale_revokes(self):
        g=self.gate()
        p=g.request("a","one",Lane.CAD).permit
        def row(path, n=2):
            return dict(schema=1,scope="T",job_id="a",attempt_id="one",relative_path=path,
                        artifact_id=hashlib.sha256(("T|a|one|"+path).encode()).hexdigest(),
                        volume_id="one",file_id="physical1",allocated_bytes=2*GIB,
                        link_count=n,writer_id="test",writer_state="ACTIVE")
        def current(rows, **kwargs):
            x=dict(volumes={"one":"D"},begin=11,finish=11.2,sampled_after=11.3,
                   census_complete=True,baseline_complete=True)
            x.update(kwargs)
            return qualified_allocation("T","a","one",{"test"},[],rows,**x)
        fact=current([row("frame"),row("alias")])
        self.assertEqual(fact.volume_credit,Bytes(0,2*GIB))
        self.assertEqual(current([row("frame")]).confidence,"UNKNOWN")
        self.host["d_free"]-=2*GIB
        measured=g.refresh("a","one",p,fact,now=12)
        self.assertEqual(measured.disk.remaining.d,FALLBACK-2*GIB)
        self.assertEqual(measured.disk.host_pressure.sample.d_free-measured.disk.remaining.d,(90-24)*GIB)
        self.assertEqual(g.refresh("a","one",p,fact,now=14).disk.remaining.d,FALLBACK)
        self.assertEqual(current([row("frame"),row("FRAME")]).disagreement,True)
        result=g.refresh("a","one",p,current([row("frame"),row("FRAME")]),now=12)
        self.assertEqual(result.disk.remaining.d,FALLBACK)
        self.assertEqual(g.request("b","other",Lane.VIDEO).reason,"artifact_disagreement_or_overrun_hold")


    def test_ingress_shared_in_same_native_projection(self):
        self.host["d_free"]=56*GIB+1024
        g=self.gate()
        ingress,_=self.native.try_ingress(512,owner_token=self.token)
        self.assertIsNotNone(ingress)
        self.assertEqual(g.request("a","one",Lane.CAD).reason,
                         "projected_d_below_reserve_with_uploads")
        self.native.close_ingress(ingress)
        self.assertIsNotNone(g.request("a","one",Lane.CAD).permit)

    def test_two_video_requests_never_share_lane_even_with_proof(self):
        g=self.gate(video_observations(),mixed=True)
        self.assertIsNotNone(g.request("a","one",Lane.VIDEO,M_VIDEO).permit)
        self.assertEqual(g.request("b","one",Lane.VIDEO,M_VIDEO).reason,
                         "same_lane_or_job_serial")

    def test_stale_credit_revoked_before_stage_and_disagreement_holds(self):
        from resource_autonomy12 import ObservedUse
        now=[101.]
        g=CandidateAdmission(self.native, self.token, lambda:self.host,
                             scope="IVA12_ISOLATED_CANDIDATE",clock=lambda:now[0])
        p=g.request("a","one",Lane.CAD).permit
        self.host["d_free"]=55*GIB
        use=ObservedUse("a","one",Bytes(0,2*GIB),100.,"QUALIFIED")
        g.refresh("a","one",p,use,now=now[0])
        self.assertTrue(g.before_stage("a","one",p).allow_new_stage)
        now[0]=103.
        self.assertFalse(g.before_stage("a","one",p).allow_new_stage)
        self.host["d_free"]=90*GIB
        g.refresh("a","one",p,ObservedUse("a","FOREIGN",Bytes(),103.,"UNKNOWN"),
                  now=now[0])
        self.assertEqual(g.before_stage("a","one",p).reason,"artifact_attribution_disagreement")


    def test_scope_is_not_a_browser_request_field(self):
        for s in ("PRODUCTION","SHADOW",""):
            with self.assertRaises(ValueError):
                CandidateAdmission(self.native,self.token,lambda:self.host,scope=s)


if __name__=="__main__":
    unittest.main(verbosity=2)
