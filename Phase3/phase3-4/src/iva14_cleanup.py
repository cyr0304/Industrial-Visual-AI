"""IVA14 reversible maintenance. Entry points are for the native scheduler, not HTTP."""
from __future__ import annotations
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import shutil

from iva14_cleanup_native import Hold, held_snapshot, inspect_file, nt, plain_file, require, single_maintenance

H = re.compile('[0-9a-f]{64}')
LABEL = re.compile('[A-Za-z0-9_-]{1,96}')
TEMP = re.compile('[A-Za-z0-9_-]{1,96}[.]tmp')
ID_KEYS = ('sha256', 'volume_id', 'file_id', 'logical_bytes', 'allocated_bytes',
           'security_descriptor_sha256', 'creation_filetime', 'write_filetime', 'attributes')
GOOD = {'PASS', 'COMPLETED', 'SUCCESS', 'SUCCEEDED'}
def now():
    return datetime.now(timezone.utc).isoformat()


def expected_paths(store, aid, row):
    require(os.name == 'nt' and store.scope in ('IVA14_PRODUCTION', 'IVA14_FIXTURE', 'IVA14_ISOLATED'),
            'PROTECTED', 'unknown scope or unsupported filesystem')
    root = Path(store.work)
    require(root.is_absolute() and root.drive.upper() == 'D:' and root.resolve(strict=True) == root,
            'PROTECTED', 'trusted D: work root is required')
    require(store.cleanup_root == 'iva14-internal' and store.cleanup_role == 'MAINTENANCE_TEMP'
            and isinstance(store.policy_version, str) and store.policy_version.strip(), 'PROTECTED',
            'exact operator maintenance scope and policy required')
    require(isinstance(aid, str) and H.fullmatch(aid) and isinstance(row, dict)
            and row.get('artifact_id') == aid and row.get('scope') == store.scope
            and row.get('role') == 'MAINTENANCE_TEMP' and row.get('regenerable') is True
            and row.get('protected') is False and row.get('qa_state') == 'PASS', 'PROTECTED',
            'artifact is not a proven regenerable maintenance file')
    job, attempt = row.get('job_id'), row.get('attempt_id')
    require(all(isinstance(x, str) and LABEL.fullmatch(x) and not PureWindowsPath(x).is_reserved()
                for x in (job, attempt)), 'PROTECTED', 'noncanonical owner')
    rel = row.get('relpath', '').split('/')
    require(len(rel) == 4 and rel[:3] == ['iva14-internal', job, attempt] and TEMP.fullmatch(rel[3])
            and not PureWindowsPath(rel[3]).is_reserved(), 'PROTECTED', 'outside owned scratch class')
    require(aid == store.artifact_id(job, attempt, '/'.join(rel)), 'CONFLICT', 'binding mismatch')
    return root.joinpath(*rel), root/'iva14-quarantine'/(aid+'.hold'), root/'iva14-archives'/(aid+'.copy')


def absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def validate_ref(obj, row):
    require(all(type(row.get(k)) is type(obj[k]) and obj[k] == row[k] for k in ID_KEYS),
            'HASH_MISMATCH', 'registered hash, size or real NTFS identity disagrees')


def validate_archive(ob, ar):
    require((ob['volume_id'], ob['file_id']) != (ar['volume_id'], ar['file_id']) and
            ob['sha256'] == ar['sha256'] and ob['logical_bytes'] == ar['logical_bytes'],
            'HASH_MISMATCH', 'independently held archive readback did not match')


def require_terminal(store, row, *, restore=False):
    j = store.read('job', row['job_id']) or {}
    a = store.read('attempt', (row['job_id'], row['attempt_id'])) or {}
    require(j.get('scope') == store.scope and j.get('job_id') == row['job_id'] and
            a.get('scope') == store.scope and a.get('job_id') == row['job_id'] and
            a.get('attempt_id') == row['attempt_id'] and a.get('final_state') in GOOD and
            bool(a.get('finished_utc')), 'PROTECTED', 'a verified successful owning attempt is required')
    if restore:
        # Restoration belongs to the old, immutable artifact. A later attempt's
        # open state is not evidence that this specific archived object is in use.
        d = store.dependencies(row['artifact_id'])
        require(d.get('complete') is True and
                all(d.get(k) == [] for k in ('dependencies','reverse_consumers','active_consumers')),
                'PROTECTED', 'cannot restore with active, unknown or referenced dependencies')
    else:
        require(j.get('status') in GOOD and j.get('current_attempt') == row['attempt_id']
                and bool(j.get('finished_utc')), 'PROTECTED',
                'new isolation requires a successful current job and current attempt')



def gate(mode, aid, canary_ids):
    if mode in ('OFF', 'SHADOW'):
        return False
    require(mode == 'PROD_ACTIVE' or (mode == 'CANARY' and aid in canary_ids),
            'PROTECTED', 'not in approved canary or active mode')
    return True


def audit(store, kind, row, epoch, data):
    eid = hashlib.sha256((kind + ':' + row['artifact_id'] + ':' + str(epoch)).encode()).hexdigest()
    return store.emit(dict(schema=1, scope=store.scope, event_id=eid, kind=kind,
                           job_id=row['job_id'], attempt_id=row['attempt_id'],
                           artifact_id=row['artifact_id'], occurred_utc=now(), payload=data))


def action(store, aid, owner, *, restore):
    row = store.read('artifact', aid)
    source, held, archive = expected_paths(store, aid, row)
    require_terminal(store, row, restore=restore)
    if not restore:
        retention = store.retention(aid)
        require(retention.get('decision') == 'QUARANTINE_ELIGIBLE' and
                retention.get('policy_version') == store.policy_version and
                retention.get('version') == row.get('version'), 'PROTECTED', 'no current retention grant')
    else:
        require(row.get('lifecycle_state') == 'QUARANTINED', 'CONFLICT', 'not a quarantined entry')
    src, dst = (held, source) if restore else (source, held)
    op = 'RESTORED' if restore else 'QUARANTINED'
    with ExitStack() as stack:
        stack.enter_context(nt.pinned_directories(source.parent, held.parent, archive.parent))
        require(absent(dst), 'CONFLICT', 'destination occupied; never overwrite')
        plain_file(src)
        plain_file(archive)
        f = stack.enter_context(nt.exclusive(src, move=True))
        archive_file = stack.enter_context(nt.exclusive(archive))
        original = held_snapshot(f)
        archived = held_snapshot(archive_file)
        validate_ref(original, row)
        validate_archive(original, archived)
        # Directory pins and a bound share=NONE FILE handle are retained through
        # intent commit, compare-and-rename, verification and projection commit.
        resolve = store.restore if restore else store.begin_quarantine
        token = (resolve(aid, row['version'], owner) if restore else
                 resolve(aid, row['version'], owner, 90))
        evidence = dict(outcome=op, source=src.relative_to(store.work).as_posix(),
                        destination=dst.relative_to(store.work).as_posix(), actor=owner,
                        file=original, sha256=original['sha256'], archive=archived, prepared_utc=now(), scope=store.scope,
                        job_id=row['job_id'], attempt_id=row['attempt_id'], artifact_id=aid,
                        allocated_bytes=original['allocated_bytes'], reclaimed_bytes=0,
                        restore_method='restore_one(store,artifact_id,owner); same-volume no-overwrite')
        # The immutable PREPARED entry plus deterministic paths help distinguish
        # crash-before-rename from crash-after-rename without replaying the move.
        epoch = store.pending_intent(aid)['epoch']
        audit(store, 'AUDIT_CLEANUP_PREPARED', row, epoch, evidence)
        def rename(check_fence):
            require(absent(dst), 'CONFLICT', 'destination appeared')
            check_fence()
            nt.rename_held(f, src, dst)
            require(absent(src) and held_snapshot(f) == original, 'RECOVERY_REQUIRED',
                    'rename metadata/content readback mismatch')
        before = shutil.disk_usage(store.work).free
        store.guarded_action(token, rename)
        evidence.update(verified_utc=now(), measured_volume_delta_bytes=shutil.disk_usage(store.work).free-before)
        store.finish_quarantine(token, op, evidence)
        return evidence


def maintain_one(store, artifact_id, owner, *, mode='OFF', canary_ids=()):
    if not gate(mode, artifact_id, canary_ids):
        return {'outcome': 'KEEP', 'reason': mode, 'reclaimed_bytes': 0}
    with single_maintenance(store.work):
        return action(store, artifact_id, owner, restore=False)


def restore_one(store, artifact_id, owner):
    # Independent of activation so emergency rollback can restore with cleanup OFF.
    with single_maintenance(store.work):
        return action(store, artifact_id, owner, restore=True)


def inspect_intent(store, aid):
    """Read-only reconciliation. Ambiguous, busy or altered layouts never authorize a move."""
    row = store.read('artifact', aid)
    source, held, archive = expected_paths(store, aid, row)
    with nt.pinned_directories(source.parent, held.parent, archive.parent):
        present = [p for p in (source, held) if not absent(p)]
        require(len(present) == 1, 'RECOVERY_REQUIRED', 'both copies present or both absent')
        actual = inspect_file(present[0])
        validate_ref(actual, row)
        validate_archive(actual, inspect_file(archive))
        return dict(observed='SOURCE' if present[0] == source else 'QUARANTINE',
                    file=actual, artifact_id=aid, observed_utc=now(), reclaimed_bytes=0)



def recover_one(store, aid, owner):
    """After a genuine process death resolve observed bytes; never rename during recovery."""
    with single_maintenance(store.work), ExitStack() as stack:
        pending = store.pending_intent(aid)
        require(pending is not None, 'NOT_FOUND', 'no outstanding maintenance')
        row = store.read('artifact', aid)
        source, hold, archive = expected_paths(store, aid, row)
        stack.enter_context(nt.pinned_directories(source.parent, hold.parent, archive.parent))
        locs = [(p, loc) for p,loc in ((source,'SOURCE'),(hold,'QUARANTINE')) if not absent(p)]
        require(len(locs) == 1, 'RECOVERY_REQUIRED', 'both locations present or both absent')
        p, loc = locs[0]
        plain_file(p); plain_file(archive)
        f = stack.enter_context(nt.exclusive(p))
        ar = stack.enter_context(nt.exclusive(archive))
        snap, ars = held_snapshot(f), held_snapshot(ar)
        validate_ref(snap, row); validate_archive(snap, ars)
        require(pending['operation'] in ('QUARANTINE', 'RESTORE'), 'UNKNOWN', 'unknown intent')
        moved = loc == ('QUARANTINE' if pending['operation'] == 'QUARANTINE' else 'SOURCE')
        original_epoch = pending.get('origin_epoch', pending['epoch'])
        eid = hashlib.sha256(('AUDIT_CLEANUP_PREPARED:'+aid+':'+str(original_epoch)).encode()).hexdigest()
        prep = store.read('event', eid)
        if moved or prep is not None:
            require(prep and prep.get('artifact_id') == aid and prep.get('kind') == 'AUDIT_CLEANUP_PREPARED'
                    and prep.get('payload', {}).get('file') == snap and prep['payload']['archive'] == ars,
                    'RECOVERY_REQUIRED', 'no matching immutable preimage; keep fenced')
        outcome = ('QUARANTINED' if loc == 'QUARANTINE' else 'RESTORED') if moved else 'ABORTED'
        evidence = dict(outcome=outcome, recovered=True, observed_location=loc, sha256=snap['sha256'],
                        prepared_event=eid if prep else None, observed_utc=now(),
                        actor=owner, artifact_id=aid, file=snap, archive=ars, reclaimed_bytes=0)
        token = store.adopt_intent(aid, row['version'], owner)
        def observe(check):
            check()
            require(absent(hold if loc == 'SOURCE' else source), 'RECOVERY_REQUIRED', 'peer appeared')
            require(held_snapshot(f) == snap, 'RECOVERY_REQUIRED', 'native evidence changed')
        store.guarded_action(token, observe)
        store.finish_quarantine(token, outcome, evidence)
        return evidence



def maintenance_cycle(store, owner, *, mode='OFF', canary_ids=()):
    """Registered candidates only; at most one successful rename per maintenance tick."""
    require(mode in ('OFF','SHADOW','CANARY','PROD_ACTIVE'), 'UNKNOWN', 'invalid cleanup switch')
    report = dict(mode=mode, considered=0, kept=[], actions=[], reclaimed_bytes=0)
    if mode == 'OFF':
        return report
    if mode in ('CANARY','PROD_ACTIVE') and store.has_pending_intents():
        raise Hold('RECOVERY_REQUIRED', 'an unresolved maintenance intent exists; restore/reconcile first')
    for aid in store.internal_candidates():
        if mode == 'CANARY' and aid not in canary_ids:
            continue
        report['considered'] += 1
        r = store.retention(aid)
        if r['decision'] != 'QUARANTINE_ELIGIBLE' or mode == 'SHADOW':
            report['kept'].append(dict(artifact_id=aid, decision=r['decision'], reasons=r['reason_codes']))
            continue
        try:
            result = maintain_one(store, aid, owner, mode=mode, canary_ids=canary_ids)
        except (Hold, OSError) as e:
            if store.has_pending_intents():
                raise Hold('RECOVERY_REQUIRED', f'unfinished intent; stop C: {e}') from e
            if isinstance(e, Hold):
                if e.code != 'RESOURCE_HOLD':
                    # An integrity, identity or policy disagreement after selection
                    # invalidates the cycle. Runtime persists this exact stop reason.
                    raise
            elif str(e) not in ('exclusive_open_refused_win32_32', 'exclusive_open_refused_win32_33'):
                # Missing candidates, reparse/identity errors and unknown OS errors
                # are not ordinary file contention. Preserve evidence and stop now.
                raise Hold('NATIVE_IDENTITY_UNKNOWN', str(e)) from e
            report['kept'].append(dict(artifact_id=aid, decision='KEEP', reasons=[str(e)]))
        else:
            report['actions'].append(result)
            break
    return report
