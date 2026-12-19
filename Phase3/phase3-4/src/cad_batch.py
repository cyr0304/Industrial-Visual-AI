"""从 STEP 生成可重开的 Blender、GLB 与独立 CAD 验收记录。"""

import argparse
import json
import sys
from pathlib import Path

from cad_rotation import normalize_glb_rotation
from resource_guard import owned_quota, policy
import shutil
import time

ROOT = Path(__file__).resolve().parents[1]
PHASE = ROOT.parent
R1 = PHASE / "tools/orchestrator"
sys.path.insert(0, str(R1))
from config import BLENDER, UPSTREAM, Blocked, MAX_STAGE, digest, load, save
from limits import run
from process_limits import guard_local, writer_callbacks
from production_gate_adapter import StagePressureHold, WorkerGateRequired, check_stage_boundary, require_worker_start


def compatibility_disposition(audit, manifest, glb_qa):
    """A validated mesh does not automatically prove the full STEP assembly."""
    legacy = manifest.get("legacy_assembly_compatibility")
    if audit.get("assembly_status") == "PARTIAL":
        if (not isinstance(legacy, dict) or legacy.get("assembly_status") != "PARTIAL"
                or legacy.get("publish_authorized") is not False
                or glb_qa.get("assembly_compatibility") != "PARTIAL"
                or glb_qa.get("publish_authorized") is not False):
            raise ValueError("CAD partial assembly proof missing or inconsistent; not published")
        return {"status":"BLOCKED","assembly_compatibility":"PARTIAL","publish_authorized":False,
                "failure_code":"ASSEMBLY_GEOMETRY_ONLY",
                "reason":"旧式装配几何已验证，但 STEP 原始装配编号无法全部唯一确认；未发布。"}
    if (audit.get("assembly_status") not in {"PASS", "NOT_APPLICABLE"} or legacy is not None
            or glb_qa.get("status") != "PASS" or glb_qa.get("publish_authorized", True) is not True
            or glb_qa.get("assembly_compatibility") is not None):
        raise ValueError("Unrecognized STEP assembly publication disposition")
    return {"status":"PASS"}


def convert(source, target, title=None, *, normalize=False, on_stage=None):
    source = source.resolve(strict=True)
    target = target.resolve()
    if not target.is_relative_to(ROOT / "work") or target.exists():
        raise ValueError("CAD 产物必须写入 3-4 work 内尚未使用的目录。")
    app_work = ROOT / "work/A"
    active = require_worker_start("cad", app_work, target)
    if active is not None:
        check_stage_boundary("cad", app_work, target)
    target.mkdir(parents=True)
    (target / "logs").mkdir()
    result = {"input": source.name, "input_sha256": digest(source), "status": "RUNNING", "stages": {}}
    save(target / "state.json", result)
    cad = [sys.executable, "-I", "-B", ROOT / "src/cad_stage.py"]
    blend = [BLENDER, "-b", "--factory-startup", "--disable-autoexec", "--offline-mode", "-t", "4"]
    blender_worker = ["--python-exit-code", "9", "--python", R1 / "blender_worker.py", "--"]
    manifest = target / "geometry/draft-manifest.json"
    scene = target / "blender/model.blend"
    commands = {
        "receive": [*cad, "receive", source, target / "receive"],
        "audit": [*cad, "audit", target],
        "geometry": [*cad, "geometry", target],
        "blender": [*blend, *blender_worker, "build", UPSTREAM, manifest, target / "geometry/mesh-data.json", scene],
        "export": [*blend, scene, *blender_worker, "export", UPSTREAM, manifest, target / "export/model.glb",
                   target / "export/blender-reopen.json"],
        "qa": [*cad, "qa", target],
    }
    is_catalog=source.suffix.lower()==".glb"
    if is_catalog:
        from showcase_catalog_b2 import PIN
        if active is None or source.parent.parent!=app_work/"upload" or source.name!="input.glb" or ROOT != Path(r"X:\IVA-SAMPLE-RENDER\release\Phase3\phase3-4") or digest(source)!=PIN:raise ValueError("GLB catalog scope/hash mismatch")
        adapter=ROOT/"src/showcase_catalog_b2.py"
        result["source_kind"]="AUTHORED_CATALOG_GLB"
        def importer(mode):
            tail=[mode,source,target]
            if mode in ("blender","export"):
                return [*blend,*([scene] if mode=="export" else []),"--python-exit-code","9","--python",adapter,"--",*tail]
            return [sys.executable,"-I","-B",adapter,*tail]
        commands={mode:importer(mode) for mode in ("receive","audit","geometry","blender","export","qa")}
    # Never cancel a CAD child merely because host memory falls. Where storage is exhausted,
    # close the current independently bounded stage before starting another. Never publish a partial.
    cfg=policy()
    quota=owned_quota(target,app_work if active is not None else target.parent.parent,cfg,Blocked)
    def checkpoint():
        quota.check(force=True)
        if active is not None:
            guard_local(app_work, target, cfg=cfg)
            return
        disk=shutil.disk_usage(target)
        if (disk.free < cfg["legacy_disk_floor_gib"]*(1<<30) or
            disk.free <= max(cfg["disk_critical_gib"]*(1<<30), cfg["disk_critical_pct"]/100*disk.total)):
            raise Blocked("磁盘临界：当前阶段已结束，不启动下一个 CAD 阶段。")
    try:
        for name, command in commands.items():
            folder = target / name
            if name != "receive":
                folder.mkdir()
            log = target / "logs" / f"{name}.log"
            current = {"status": "RUNNING", "log": log.relative_to(target).as_posix(), "resources": []}
            failure_codes = dict(receive="STEP_INPUT_INVALID", audit="STEP_AUDIT_FAILED",
                                 geometry="GEOMETRY_OR_SOURCE_QA_FAILED", blender="BLENDER_SCENE_BUILD_FAILED",
                                 export="GLB_EXPORT_FAILED", qa="GLB_REOPEN_OR_QA_FAILED")
            result["stages"][name] = current
            save(target / "state.json", result)
            if on_stage:
                on_stage(name, current["status"])
            try:
                checkpoint()
                if active is not None:
                    check_stage_boundary("cad", app_work, target)
                    checkpoint()
                # Preserve the established 512 MiB per-stage ceiling; apply any tighter remaining job budget.
                remaining=quota.limit-quota.peak
                next_owned_check = 0.0
                def monitor_own_storage():
                    # This stage is already running: honor only its independent local caps.
                    # Global C/D/RAM admission is checked outside the running callback.
                    nonlocal next_owned_check
                    if time.monotonic() >= next_owned_check:
                        quota.check(force=True)
                        guard_local(app_work, target, cfg=cfg)
                        next_owned_check = time.monotonic() + cfg["quota_poll_seconds"]
                    return False
                run(command, target if name == "receive" else folder, log,
                    monitor_own_storage if active is not None else lambda: False,
                    current["resources"], timeout=180, max_stage_bytes=min(MAX_STAGE,max(1,remaining)),
                    **writer_callbacks(active))
                checkpoint()
                if name == "receive" and title:
                    record = load(folder / "source.json")
                    if record["reference_baseline"] or not source.is_relative_to(ROOT / "tests/fixtures"):
                        raise Blocked("冻结样本的登记文案必须沿用原记录。")
                    record.update(license_status="自建技术夹具")
                    record["provenance"]["preview_title"] = title
                    save(folder / "source.json", record)
                if not is_catalog and name == "export" and (title or normalize) and not load(target / "receive/source.json")["reference_baseline"]:
                    glb = folder / "model.glb"
                    raw = digest(glb)
                    if normalize:
                        sys.path.insert(0, str(UPSTREAM))
                        from common import GLTF_TO_SOURCE, SOURCE_TO_GLTF, multiply, translation_scale
                        from glb_validator import node_matrix
                        from cad_pose_export import preserve_rigid_cad_poses
                        expected = {row["id"]: multiply(multiply(SOURCE_TO_GLTF,
                                                    translation_scale(row["local_transform_mm"], 0.001)), GLTF_TO_SOURCE)
                                    for row in load(manifest)["nodes"]}
                        current["preserved_rigid_poses"] = preserve_rigid_cad_poses(
                            glb, load(manifest), folder / "blender-poses.json", node_matrix)
                        current["normalized_rotations"] = normalize_glb_rotation(glb, expected, node_matrix)
                    else:
                        current["normalized_rotations"] = normalize_glb_rotation(glb)
                    current["original_glb_sha256"] = raw
            except StagePressureHold as error:
                current.update(status="DEFERRED", reason=str(error))
                raise
            except Exception as error:
                current.update(status="BLOCKED" if isinstance(error, Blocked) else "FAIL",
                               reason=str(error), failure_code=failure_codes[name])
                if name == "audit":
                    report = folder / "audit.json"
                    if report.is_file():
                        audit_record = load(report)
                        if audit_record.get("geometry_status") != "PASS":
                            current["failure_code"] = "SOURCE_GEOMETRY_QA_FAILED"
                        elif audit_record.get("assembly_status") == "PARTIAL":
                            current["failure_code"] = "ASSEMBLY_IDENTITY_UNRESOLVED"
                if name == "geometry" and (folder / "source-qa.json").is_file():
                    current["failure_code"] = "SOURCE_GEOMETRY_QA_FAILED"
                raise
            current["status"] = "PASS"
            save(target / "state.json", result)
            if on_stage:
                on_stage(name, current["status"])
        artifacts = {"manifest": "qa/scene-manifest.json", "blend": "blender/model.blend",
                     "glb": "export/model.glb", "glb_qa": "qa/glb-qa.json",
                     "reopen": "export/blender-reopen.json", "source_qa": "geometry/source-qa.json"}
        result["artifacts"] = {key: {"path": path, "sha256": digest(target / path)} for key, path in artifacts.items()}
        meta = load(target / "receive/source.json")
        if meta["reference_baseline"]:
            baseline = PHASE / "outputs/phase3-1-r1/glb" / (meta["input_id"] + ".glb")
            expected = digest(baseline)
            actual = result["artifacts"]["glb"]["sha256"]
            result["baseline_comparison"] = {"expected": expected, "actual": actual}
            if expected != actual:
                raise ValueError("回归 GLB 与 3-1 R1 正式产物的 SHA-256 不符。")
        if is_catalog:
            result["status"] = "PASS"
        else:
            result.update(compatibility_disposition(load(target / "audit/audit.json"),
                            load(target / "qa/scene-manifest.json"),load(target / "qa/glb-qa.json")))
    except StagePressureHold as error:
        result.update(status="DEFERRED", reason=str(error), task_disk=quota.evidence())
        save(target / "state.json", result)
        raise
    except Exception as error:
        result.update(status="BLOCKED" if isinstance(error, Blocked) else "FAIL", reason=str(error))
        if len(result["stages"]) == len(commands) and all(
                step["status"] == "PASS" for step in result["stages"].values()):
            result["failure_code"] = "RESULT_PUBLICATION_PRECHECK_FAILED"
    result["task_disk"]=quota.evidence()
    save(target / "state.json", result)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("step", type=Path)
    p.add_argument("target", type=Path)
    p.add_argument("--fixture-title")
    args = p.parse_args()
    try:
        state = convert(args.step, args.target, args.fixture_title)
    except WorkerGateRequired as error:
        p.exit(2, f"{error}\n")
    print(json.dumps({"status": state["status"], "target": str(args.target), "reason": state.get("reason")},
                     ensure_ascii=False))
    sys.exit(state["status"] != "PASS")
