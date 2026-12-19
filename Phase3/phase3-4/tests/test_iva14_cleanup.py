"""IVA14 Track C; native, disposable NTFS tests. No production profile or inputs."""
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
import uuid

from iva14_facts import Store, FactError
import iva14_cleanup as c


@unittest.skipUnless(os.name == 'nt' and bool(os.environ.get('IVA14_C_FIXTURE_BASE')),
                     'requires explicit D: fixture root')
class NativeCase(unittest.TestCase):
    def setUp(self):
        base = Path(os.environ['IVA14_C_FIXTURE_BASE']).resolve(strict=True)
        if base.drive.upper() != 'D:' or Path(r'X:\IVA_EXAMPLE_DATA') in (base, *base.parents):
            self.fail('not an isolated D: fixture directory')
        t = TemporaryDirectory(prefix='iva14c-', dir=base)
        self.addCleanup(t.cleanup)
        root = Path(t.name)
        self.work = root/'work'
        self.j, self.a = 'probe-job', 'probe-attempt'
        rel = f'iva14-internal/{self.j}/{self.a}/encoder.tmp'
        self.src = self.work/rel
        self.src.parent.mkdir(parents=True)
        self.data = b'IVA14-C-generated synthetic scratch only.\n'*256
        self.src.write_bytes(self.data)
        self.store = Store(root/'facts.sqlite3', 'IVA14_FIXTURE', self.work,
                           cleanup_root='iva14-internal', policy_version='fixture-exact-policy-v1')
        self.id = self.store.artifact_id(self.j, self.a, rel)
        self.held = self.work/'iva14-quarantine'/(self.id+'.hold')
        self.archive = self.work/'iva14-archives'/(self.id+'.copy')
        self.held.parent.mkdir(); self.archive.parent.mkdir()
        self.archive.write_bytes(self.data)
        self.orig = c.inspect_file(self.src)
        self.emit('JOB_OPEN', {}, a=False)
        self.emit('ATTEMPT_OPEN', {})
        self.emit('ARTIFACT_CREATED', dict(relpath=rel,role='MAINTENANCE_TEMP',protected=False,
                                           regenerable=True), art=True)
        self.emit('ARTIFACT_WRITING', {}, art=True)
        self.emit('ARTIFACT_PRODUCED', self.orig, art=True)
        self.emit('ARTIFACT_QA_PASSED', {'qa_state':'PASS'}, art=True)
        self.emit('ARTIFACT_CONSUMED', {}, art=True)
        self.emit('ARTIFACT_ARCHIVED', {'archive_verified':True,'archive_sha256':self.orig['sha256']},
                  art=True)

    def emit(self, kind, payload, *, a=True, art=False):
        return self.store.emit(dict(schema=1, scope=self.store.scope, event_id=uuid.uuid4().hex,
                               occurred_utc=datetime.now(timezone.utc).isoformat(), kind=kind,
                               job_id=self.j, attempt_id=self.a if a else None,
                               artifact_id=self.id if art else None, payload=payload))

    def qualify(self, *, seal=True):
        if seal:self.emit('DEPENDENCY_SEAL', {}, art=True)
        self.emit('ATTEMPT_FINISH', {'final_state':'PASS'})
        self.emit('JOB_FINISH', {'final_state':'PASS'})

    def runone(self):
        return c.maintain_one(self.store, self.id, 'test-actor', mode='CANARY', canary_ids=(self.id,))

    def test_roundtrip(self):
        self.qualify()
        q = self.runone()
        self.assertFalse(self.src.exists()); self.assertTrue(self.held.is_file())
        self.assertEqual(q['reclaimed_bytes'], 0)
        self.assertEqual(c.inspect_file(self.held), self.orig)
        self.assertEqual(c.inspect_intent(self.store, self.id)['observed'], 'QUARANTINE')
        with self.assertRaises(FactError):self.store.acquire_use(self.id, 'late', 'read', 5)
        r = c.restore_one(self.store, self.id, 'test-actor')
        self.assertEqual(r['file'], q['file'])
        self.assertEqual(self.src.read_bytes(), self.data)
        self.assertFalse(self.held.exists())
        self.assertEqual(c.inspect_file(self.src), self.orig)
        self.assertEqual(self.store.read('artifact', self.id)['lifecycle_state'], 'RESTORED')

    def test_native_and_registered_readers(self):
        self.qualify()
        t = self.store.acquire_use(self.id, 'consumer', 'read', 5)
        with self.assertRaises(c.Hold):self.runone()
        self.store.release_use(t)
        with self.src.open('rb'):
            with self.assertRaises(OSError):self.runone()
        self.assertTrue(self.src.exists());self.assertFalse(self.held.exists())

    def test_native_reader_during_rename(self):
        self.qualify()
        actual = self.store.guarded_action
        def guard(token,cb):
            with self.assertRaises(OSError):
                with self.src.open('rb'):pass
            with self.assertRaises(FactError):self.store.acquire_use(self.id,'new','write',5)
            return actual(token,cb)
        with patch.object(self.store,'guarded_action',guard):self.runone()

    def test_missing_seal(self):
        self.qualify(seal=False)
        with self.assertRaises(c.Hold):self.runone()

    def test_active(self):
        with self.assertRaises(c.Hold):self.runone()

    def test_archive_changed(self):
        self.qualify()
        self.archive.write_bytes(b'bad')
        with self.assertRaisesRegex(c.Hold, 'HASH_MISMATCH'):self.runone()
        self.assertIsNone(self.store.pending_intent(self.id))

    def test_hash_changed(self):
        self.qualify()
        self.src.write_bytes(b'altered')
        with self.assertRaisesRegex(c.Hold, 'HASH_MISMATCH'):self.runone()

    def test_hardlink(self):
        self.qualify()
        (self.work/'alias').hardlink_to(self.src)
        with self.assertRaisesRegex(c.Hold, 'PROTECTED'):self.runone()

    def test_restore_no_overwrite(self):
        self.qualify(); self.runone()
        self.src.write_bytes(b'new unrelated file')
        with self.assertRaisesRegex(c.Hold, 'CONFLICT'):c.restore_one(self.store,self.id,'test-actor')
        self.assertEqual(self.src.read_bytes(), b'new unrelated file')
        self.assertEqual(self.held.read_bytes(), self.data)

    def test_formal_and_unknown_never_candidates(self):
        row=self.store.read('artifact',self.id)
        for rel in ('official/foo.stp', 'iva14-internal/probe-job/probe-attempt/final.mp4',
                    'iva14-internal/probe-job/probe-attempt/frames/001.png',
                    'iva14-internal/probe-job/probe-attempt/../x.tmp',
                    'iva14-internal/probe-job/probe-attempt/con.tmp'):
            with self.subTest(rel=rel), self.assertRaises(c.Hold):
                c.expected_paths(self.store,self.id,{**row,'relpath':rel,'qa_state':'PASS'})
        for k,v in [('protected',None),('protected',True),('role','FRAME'),('regenerable',None)]:
            with self.subTest(k=k), self.assertRaises(c.Hold):
                c.expected_paths(self.store,self.id,{**row,k:v})

    def test_default_off_shadow_canary_denied(self):
        self.qualify()
        for mode in ['OFF','SHADOW']:
            self.assertEqual(c.maintain_one(self.store,self.id,'test',mode=mode)['outcome'],'KEEP')
        with self.assertRaises(c.Hold):c.maintain_one(self.store,self.id,'test',mode='CANARY')
        self.assertTrue(self.src.exists())

    def test_crash_after_move_stays_excluded(self):
        self.qualify()
        with patch.object(self.store,'finish_quarantine',side_effect=RuntimeError('simulated process stop')):
            with self.assertRaises(RuntimeError):self.runone()
        self.assertEqual(c.inspect_intent(self.store,self.id)['observed'],'QUARANTINE')
        self.assertIsNotNone(self.store.pending_intent(self.id))
        with self.assertRaises(FactError):self.store.acquire_use(self.id,'late','read',5)
        with self.assertRaises(FactError):self.store.adopt_intent(self.id,self.store.read('artifact',self.id)['version'],'new')



    def crash_child(self, where):
        """Exit while the NTFS/SQLite handles are live, no simulated DB updates or PID edits."""
        import subprocess, sys, time
        cmd = """
import os,sys
import iva14_cleanup as c
from iva14_facts import Store
from unittest.mock import patch
s=Store(sys.argv[1], 'IVA14_FIXTURE', sys.argv[2], cleanup_root='iva14-internal', policy_version='fixture-exact-policy-v1')
begin=s.begin_quarantine
s.begin_quarantine=lambda k,v,o,ttl:begin(k,v,o,0.6)
def crash(*args,**kwargs):os._exit(19)
if sys.argv[4]=='after':
    s.finish_quarantine=crash
else:
    s.guarded_action=crash
c.maintain_one(s,sys.argv[3],'real-child',mode='CANARY',canary_ids=[sys.argv[3]])
"""
        res = subprocess.run([sys.executable,'-B','-c',cmd,str(self.store.path),
                              str(self.work),self.id,where], capture_output=True, timeout=10)
        self.assertEqual(res.returncode,19,res.stderr)
        pending=self.store.pending_intent(self.id)
        self.assertTrue(pending)
        time.sleep(max(0,pending['expiry']-time.time())+0.05)

    def test_real_crash_after_move_reconciles(self):
        self.qualify()
        self.crash_child('after')
        r=c.recover_one(self.store,self.id,'recovery-service')
        self.assertEqual(r['outcome'],'QUARANTINED')
        self.assertIsNone(self.store.pending_intent(self.id))
        c.restore_one(self.store,self.id,'roll-back')
        self.assertEqual(self.src.read_bytes(), self.data)

    def test_real_crash_before_move_no_replay(self):
        self.qualify()
        self.crash_child('before')
        r=c.recover_one(self.store,self.id,'recovery-service')
        self.assertEqual(r['outcome'],'ABORTED')
        self.assertIsNone(self.store.pending_intent(self.id))
        self.assertTrue(self.src.exists()); self.assertFalse(self.held.exists())

    def test_only_one_global_maintenance(self):
        import threading
        result = []
        def compete():
            try:
                self.runone()
            except Exception as e:result.append(getattr(e,'code',None))
        self.qualify()
        with c.single_maintenance(self.work):
            t=threading.Thread(target=compete); t.start(); t.join(3)
        self.assertEqual(result,['RESOURCE_HOLD'])



    def test_scheduled_cycle_single_quarantine_no_repeat(self):
        self.qualify()
        shadow=c.maintenance_cycle(self.store,'scheduler',mode='SHADOW')
        self.assertEqual(shadow['kept'][0]['decision'],'QUARANTINE_ELIGIBLE')
        self.assertTrue(self.src.exists())
        self.assertEqual(c.maintenance_cycle(self.store,'scheduler',mode='CANARY')['considered'],0)
        run=c.maintenance_cycle(self.store,'scheduler',mode='CANARY',canary_ids=[self.id])
        self.assertEqual(run['actions'][0]['outcome'],'QUARANTINED')
        c.restore_one(self.store,self.id,'rollback')
        self.assertFalse(c.maintenance_cycle(self.store,'scheduler',mode='PROD_ACTIVE')['actions'])

    def test_modified_timestamp_not_restored_as_original(self):
        self.qualify()
        self.runone()
        st=self.held.stat()
        os.utime(self.held, ns=(st.st_atime_ns,st.st_mtime_ns+10_000_000))
        with self.assertRaisesRegex(c.Hold,'HASH_MISMATCH'):c.restore_one(self.store,self.id,'rollback')
        self.assertTrue(self.held.exists())



    def test_reverse_reference_unqualified(self):
        # A real reverse edge is not negated by a successful terminal attempt.
        rel=f'productions/{self.j}/output.bin'
        aid=self.store.artifact_id(self.j,self.a,rel)
        def event(kind,p):
            return self.store.emit(dict(schema=1,scope=self.store.scope,event_id=uuid.uuid4().hex,
                kind=kind,job_id=self.j,attempt_id=self.a,artifact_id=aid,
                occurred_utc=datetime.now(timezone.utc).isoformat(),payload=p))
        event('ARTIFACT_CREATED',dict(relpath=rel,role='RESULT',protected=True))
        event('DEPENDENCY_ADD',dict(required_artifact_id=self.id))
        self.qualify()
        with self.assertRaises(c.Hold):self.runone()
        self.assertTrue(self.src.exists())

    def test_expired_native_intent_refuses_move(self):
        import time
        self.qualify()
        begin, guard=self.store.begin_quarantine,self.store.guarded_action
        def short(k,v,o,ttl):return begin(k,v,o,0.25)
        def expire(token,callback):time.sleep(0.30);return guard(token,callback)
        with patch.object(self.store,'begin_quarantine',short),patch.object(self.store,'guarded_action',expire):
            with self.assertRaisesRegex(FactError,'STALE_LEASE'):self.runone()
        self.assertTrue(self.src.exists());self.assertFalse(self.held.exists())

    def test_reparse_parent_blocks(self):
        import subprocess
        self.qualify()
        original=self.src.parent
        renamed=original.with_name('real-target')
        original.rename(renamed)
        result=subprocess.run(['cmd','/d','/c','mklink','/J',str(original),str(renamed)],
                              capture_output=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)
        with self.assertRaises(OSError):self.runone()
        self.assertTrue((renamed/self.src.name).exists());self.assertFalse(self.held.exists())


    def second_candidate(self):
        old = self.id
        path = self.src.with_name('second.tmp')
        path.write_bytes(self.data+b'second')
        rel = path.relative_to(self.work).as_posix()
        second = self.store.artifact_id(self.j, self.a, rel)
        dest = self.work/'iva14-archives'/(second+'.copy')
        dest.write_bytes(path.read_bytes())
        try:
            self.id=second;md=c.inspect_file(path)
            self.emit('ARTIFACT_CREATED',dict(relpath=rel,role='MAINTENANCE_TEMP',protected=False,regenerable=True), art=True)
            self.emit('ARTIFACT_WRITING',{},art=True)
            self.emit('ARTIFACT_PRODUCED',md,art=True)
            self.emit('ARTIFACT_QA_PASSED',{'qa_state':'PASS'},art=True)
            self.emit('ARTIFACT_CONSUMED',{},art=True)
            self.emit('ARTIFACT_ARCHIVED',{'archive_verified':True,'archive_sha256':md['sha256']},art=True)
            self.emit('DEPENDENCY_SEAL',{},art=True)
        finally:
            self.id=old
        return second,path

    def test_digest_mismatch_stops_whole_cycle_before_second(self):
        second,path=self.second_candidate();self.qualify()
        self.archive.write_bytes(b'wrong hash despite pass registry')
        with self.assertRaisesRegex(c.Hold,'HASH_MISMATCH'):
            c.maintenance_cycle(self.store,'scheduler',mode='PROD_ACTIVE')
        self.assertTrue(self.src.is_file());self.assertTrue(path.is_file())
        self.assertFalse(self.store.has_pending_intents())
        self.assertEqual(self.store.read('artifact',second)['lifecycle_state'],'ARCHIVED')

    def test_uncertain_native_identity_stops_cycle(self):
        second,path=self.second_candidate();self.qualify()
        self.src.rename(self.src.with_name('operator-moved-original.tmp'))
        with self.assertRaisesRegex(c.Hold,'NATIVE_IDENTITY_UNKNOWN'):
            c.maintenance_cycle(self.store,'scheduler',mode='PROD_ACTIVE')
        self.assertTrue(path.is_file())
        self.assertEqual(self.store.read('artifact',second)['lifecycle_state'],'ARCHIVED')

    def test_other_pending_intent_latches_even_outside_canary(self):
        second,path=self.second_candidate();self.qualify()
        self.store.begin_quarantine(self.id,self.store.read('artifact',self.id)['version'],'maintenance',10)
        with self.assertRaisesRegex(c.Hold,'RECOVERY_REQUIRED'):
            c.maintenance_cycle(self.store,'scheduler',mode='CANARY',canary_ids=[second])
        self.assertTrue(path.is_file())

    def test_restore_old_attempt_after_native_reopen_then_refuse_new_isolation(self):
        self.qualify();self.runone()
        old=self.a
        self.a='probe-attempt-next'
        self.emit('JOB_REOPEN',{'native_queued_attempt':self.a})
        self.emit('ATTEMPT_OPEN',{})
        self.assertEqual(self.store.read('job',self.j)['current_attempt'],self.a)
        result=c.restore_one(self.store,self.id,'operator')
        self.assertEqual(result['attempt_id'],old)
        self.assertEqual(c.inspect_file(self.src),self.orig)
        self.assertEqual(self.store.read('job',self.j)['current_attempt'],self.a)
        with self.assertRaisesRegex(c.Hold,'current attempt'):self.runone()
