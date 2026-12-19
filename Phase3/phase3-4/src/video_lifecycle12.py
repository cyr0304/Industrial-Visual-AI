"""Video lifecycle fact producer for the exact IVA12 candidate workbench.

No filesystem mutation other than writing retained observations to its own attempt.
A stage observation can consume known disk capacity, but cannot itself grant cleanup.
"""
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread
import os
import re

class VideoFacts:
    @classmethod
    def attach(cls, work, target, config, local_upload):
        if not local_upload or os.environ.get("IVA_VIDEO_FACTS12") != "1":
            return None
        work = work.absolute()
        if work != Path(r"X:\IVA-SAMPLE-VERIFY\candidate\Phase3\phase3-4\work\A"):
            raise ValueError("IVA12 facts are candidate-only")
        job, attempt = config["product_id"], target.name
        if not re.fullmatch(re.escape(job + "-" + config["template"] + "-") + r"[0-9a-f]{12}", attempt):
            raise ValueError("invalid candidate Job/Attempt binding")
        return cls(work, target, job, attempt)

    def __init__(self, work, target, job, attempt):
        from retention12 import observe_artifact, publish_artifact_snapshot, allocated_distinct, canonical_bytes
        from retention12_support.facts import aid, free
        self.observe, self.publish, self.allocate, self.serialize = observe_artifact, publish_artifact_snapshot, allocated_distinct, canonical_bytes
        self.aid, self.free = aid, free
        self.work, self.target, self.job, self.attempt = work, target, job, attempt
        self.store = None
        self.consumers = ()
        self.rows = {}
        self.sha_by_path = {}
        self.render_dependencies = ()
        self.scope = "CANDIDATE_VIDEO"

    def key(self, path):
        return self.aid(self.scope, self.job, self.attempt, path.relative_to(self.work).as_posix())

    def append(self, row):
        with (self.target / "artifact-growth.jsonl").open("ab") as f:
            f.write(self.serialize(row))

    def note(self, path, role, *, active=False, ended=None, qa="PENDING", dependencies=(), consumers=(), sha=False):
        rel = path.relative_to(self.work).as_posix()
        row = self.observe(self.work, rel, scope=self.scope, job_id=self.job, attempt_id=self.attempt, role=role,
                           phase="WRITING" if active else "QA_PASSED" if qa == "PASS" else "PRODUCED",
                           qa=qa, writer_state="ACTIVE" if active else "EXIT_VERIFIED" if ended else "UNKNOWN",
                           writer_id="video-controller:"+str(os.getpid()), consumers=consumers, dependencies=dependencies,
                           completed_at=ended, archive_verified=False, protected=True, include_sha=sha,
                           regenerable=(role in {"BLEND", "FRAME", "FFMPEG_TEMP", "FRAME_LEDGER", "RENDER_SCRIPT"}),
                           dependency_proof="DECLARED")
        self.rows[rel] = row
        return row

    def register_cad_inputs(self, paths):
        for path, role in paths:
            self.note(path, role, qa="PASS", sha=True, ended=self.now())
        self.render_dependencies = tuple(self.key(path) for path, role in paths
                                         if role in {"BLEND", "VIDEO_CONFIG", "RENDER_SCRIPT"}
                                         or path.name == "scene-manifest.json")

    def snapshot(self, stage, *, coverage="COMPLETE_TRACKED_ROLES"):
        from production_gate_adapter import active_stage_gate
        from cross_evidence12 import hold, ingest
        active = active_stage_gate.get()
        try:
            packet = self.publish(self.target / "artifact-facts.json", sorted(self.rows.values(), key=lambda r:r["relative_path"]))
            measured = self.allocate(self.rows.values())
            if active is None:
                # Tooling/fixture replay without an attached native permit is not a live observation.
                cross = dict(result="DETACHED_NO_NATIVE_LEASE", credit_c_bytes=0, credit_d_bytes=0)
            else:
                method = getattr(active, "accept_snapshot", None)
                cross = method(packet, stage) if method is not None else ingest(active, packet, stage)
                if cross["observed_physical_bytes"] != measured["known_distinct_allocated_bytes"]:
                    raise ValueError("allocation disagreement across native lease and artifact facts")
            self.append(dict(when=self.now(), stage=stage, job_id=self.job, attempt_id=self.attempt,
                             snapshot_sha256=packet["sha256"], volumes=self.free(), coverage=coverage,
                             resource_cross_evidence=cross, **measured))
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
            if getattr(active, "adapter", None) is not None:
                active.cross_evidence12_held = True
                hold(active)
            self.append(dict(when=self.now(), stage=stage, job_id=self.job, attempt_id=self.attempt,
                             cross_evidence_hold=type(error).__name__))
            raise
        return packet["sha256"]

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    def after_chunk(self, chunk, frame_paths, hashes, pose_path):
        # These SHA values were already measured by the regular video pipeline after PNG verification.
        stage = chunk.name
        ended = self.now()
        declared = self.render_dependencies or (self.key(self.store / "configuration.json"),)
        for path in frame_paths:
            row = self.note(path, "FRAME", ended=ended, dependencies=declared)
            row["sha256"] = hashes[path.name]
        self.note(pose_path, "FRAME_POSES", ended=ended, dependencies=declared, sha=True)
        self.snapshot(stage)

    def start_encoding(self, video, sequence, frame_paths):
        temp_id = self.key(video)
        overlay = video.parent / "overlay.png"
        self.note(overlay, "ENCODE_OVERLAY", sha=True, ended=self.now())
        self.consumers = tuple(self.key(p) for p in frame_paths)
        for original in frame_paths:
            # The existing file allocation is sampled with its temporary alias, not charged twice.
            alias = sequence / original.name
            existing = self.rows[original.relative_to(self.work).as_posix()]
            self.note(original, "FRAME", ended=existing["completed_at"], consumers=(temp_id,),
                      dependencies=existing["dependencies"], sha=False)["sha256"] = self.sha_by_path[original.name]
            self.note(alias, "FRAME_ALIAS", active=True, dependencies=(self.key(original),))
        self.snapshot("encode-start")

        stop = Event()
        def poll():
            while not stop.wait(0.4):
                try:
                    row = self.observe(self.work, video.relative_to(self.work).as_posix(), scope=self.scope,
                                job_id=self.job, attempt_id=self.attempt, role="FFMPEG_TEMP", phase="WRITING",
                                writer_state="ACTIVE", writer_id="video-controller-owns-ffmpeg-stage:"+str(os.getpid()),
                                protected=True, dependency_proof="DECLARED", dependencies=self.consumers)
                    self.append(dict(when=self.now(), stage="encode-live", volumes=self.free(), artifact=row,
                                     job_id=self.job, attempt_id=self.attempt, coverage="FFMPEG_TEMP_ONLY"))
                except (FileNotFoundError, PermissionError, ValueError):
                    continue
        thread = Thread(target=poll, name=f"IVA12-encode-{self.attempt}", daemon=True)
        thread.start()
        return stop, thread

    def after_encoding(self, video):
        self.rows = {path: row for path, row in self.rows.items() if row["role"] != "FRAME_ALIAS"}
        for path, row in list(self.rows.items()):
            if row["role"] != "FRAME":
                continue
            # Confirm consumed bytes and return link census from 2 to 1 after the transient aliases are closed.
            self.note(self.work / path, "FRAME", ended=row["completed_at"], dependencies=row["dependencies"])["sha256"] = row["sha256"]
        if video.is_file():
            self.note(video, "FFMPEG_TEMP", ended=self.now(), dependencies=self.consumers)
        self.snapshot("encode-closed")
