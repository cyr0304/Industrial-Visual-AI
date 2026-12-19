"""阶段子进程入口，复用冻结版 OCCT/XDE、网格与 GLB 验收程序。"""

import json
import sys
import traceback
from pathlib import Path

from config import PHASE, UPSTREAM, PARSER, Blocked, digest, load, save

sys.path[:0] = [str(UPSTREAM), str(PARSER)]
from common import Blocked as CadBlocked, box_union
from input_manager import inspect_file


def verified(stage):
    meta = load(stage / "receive/source.json")
    path = stage / "receive/input.step"
    data = path.read_bytes()
    if len(data) != meta["size_bytes"] or digest(path) != meta["sha256"]:
        raise Blocked("任务 STEP 的 SHA-256 或字节数与登记不一致。")
    info = inspect_file(path, data)
    if info["external_reference_signals"]:
        raise Blocked("文件引用外部 STEP 资源。")
    return meta, path, data, info


def references(record):
    if not record["reference_baseline"]:
        return None, None
    from source_qa import official_references
    audits, verified_units = official_references(PHASE / "outputs/reports/Phase3-0-CAD-Audit.json",
                                                  PHASE / "qa/phase3-0-verification.json")
    return audits[record["input_id"]], verified_units[record["sha256"]]


def audit(stage, out, settings):
    from occt_reader import inspect
    record, path, data, info = verified(stage)
    result, _, _ = inspect(path, info["external_reference_signals"])
    solids = sum(root["solid_count"] for root in result["root_geometry"])
    result.update(input_sha256=record["sha256"], solid_count=solids)
    save(out / "audit.json", result)
    legacy_candidate = False
    if result["assembly_status"] == "PARTIAL" and result.get("step_assembly_usage_count", 0):
        from occurrence_provenance import audit_mapped_items
        try:
            proof = audit_mapped_items(data)
        except ValueError as error:
            proof = {"diagnostic_only": True, "publish_authorized": False, "diagnostic": str(error)}
        save(out / "mapped-item-diagnostic.json", proof)
        rows = proof.get("rows") or ()
        # Eligibility for geometric verification only. This is not a publish gate.
        legacy_candidate = (not result.get("step_usage_labels_mapped") and
                            len(rows) == proof.get("mapped_item_count") == result["step_assembly_usage_count"]
                            and not proof.get("cdsr_count") and not proof.get("unsupported")
                            and all(row["status"] in {"SINGLE_STRUCTURAL_CANDIDATE", "AMBIGUOUS"} for row in rows))
    if not solids or result["source_unit_status"] != "PASS":
        raise Blocked("文件无有效封闭 Solid，或源长度单位不受支持。")
    if result["geometry_status"] != "PASS":
        raise ValueError("源 B-rep 几何质量检查失败。")
    if result["assembly_status"] == "PARTIAL" and not legacy_candidate:
        raise ValueError("STEP 装配引用无法恢复，未通过 CAD 审计。")


def geometry(stage, out, settings):
    from cad_reader import extract
    from source_qa import source_qa
    record, path, data, info = verified(stage)
    manifest, mesh = extract(path, data, info, record, settings, load(UPSTREAM / "display-names.json"))
    source, unit = references(record)
    checks = source_qa(path, data, manifest, source, unit, mesh)
    save(out / "source-qa.json", checks)
    failed = [name for name, row in checks.items() if row["status"] != "PASS"]
    if failed:
        raise ValueError("源几何检查失败。" + "、".join(failed))
    manifest["source_file"] = "原始 STEP 的任务内副本"
    save(out / "draft-manifest.json", manifest)
    save(out / "mesh-data.json", mesh)


def qa(stage, out, settings):
    from glb_validator import inspect
    record = load(stage / "receive/source.json")
    manifest = load(stage / "geometry/draft-manifest.json")
    mesh = load(stage / "geometry/mesh-data.json")
    glb = stage / "export/model.glb"
    baseline, _ = references(record)
    bounds = box_union(row["bounds"] for row in baseline["root_geometry"]) if baseline else None
    result = inspect(glb, manifest, mesh, bounds)
    legacy = manifest.get("legacy_assembly_compatibility")
    if legacy:
        result["assembly_compatibility"] = "PARTIAL"
        result["publish_authorized"] = False
    reopen = load(stage / "export/blender-reopen.json")
    save(out / "glb-qa.json", result)
    if result["status"] != "PASS" or reopen["status"] != "PASS":
        raise ValueError("GLB 尺寸或 Blender 重开检查失败。")
    for row in manifest["nodes"]:
        observed = result["nodes"][row["id"]]
        row.update({key: observed[key] for key in ("glb_node_index", "glb_node_name", "glb_mesh_index", "glb_materials")})
    manifest["artifacts"] = {"glb": {"path": "model.glb", "sha256": digest(glb)}}
    save(out / "scene-manifest.json", manifest)


if __name__ == "__main__":
    try:
        name, root, settings = sys.argv[1:]
        {"audit": audit, "geometry": geometry, "qa": qa}[name](Path(root), Path.cwd(), json.loads(settings))
        print("阶段校验通过。", flush=True)
    except (Blocked, CadBlocked):
        traceback.print_exc()
        sys.exit(23)
    except Exception:
        traceback.print_exc()
        sys.exit(1)
