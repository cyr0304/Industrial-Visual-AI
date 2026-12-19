"""从最终成品、源登记和历史审计重新执行独立验收。"""

import argparse
import sys
from pathlib import Path

from cad_reader import verified_input
from common import Blocked, box_union, digest, read_json, require, work_directory, write_json
from convert import BASELINE, REGISTRY, VERIFICATION
from glb_validator import inspect
from source_qa import official_references, source_qa


def validate(out, registry, sample, use_baseline):
    ids = {r["input_id"]: r for r in read_json(registry)["files"]}
    record = ids[sample]
    source_path, data, _ = verified_input(record, registry)
    manifest_path = out / "manifests" / sample / "scene-manifest.json"
    manifest = read_json(manifest_path)
    require(record["sha256"] == manifest["input_sha256"], "清单和登记表的 STEP 哈希不同。")
    files = {key: out / row["path"] for key, row in manifest["artifacts"].items()}
    for key, path in files.items():
        require(path.resolve().is_relative_to(out) and digest(path) == manifest["artifacts"][key]["sha256"],
                f"成品哈希校验失败 {key}。")
    meshes = read_json(files["intermediate"])
    baseline, verify = None, None
    if use_baseline:
        baselines, verification = official_references(BASELINE, VERIFICATION)
        baseline, verify = baselines[sample], verification[record["sha256"]]
    checks = source_qa(source_path, data, manifest, baseline, verify, meshes)
    reference = box_union(g["bounds"] for g in baseline["root_geometry"]) if baseline else None
    glb = inspect(files["glb"], manifest, meshes, reference)
    for node in manifest["nodes"]:
        mapped = glb["nodes"][node["id"]]
        for key in ("glb_node_index", "glb_node_name", "glb_mesh_index", "glb_materials"):
            value = mapped[key]
            if key == "glb_materials":
                value = [{**r, "rgba_linear": list(r["rgba_linear"])} for r in value]
            require(value == node[key], f"磁盘 GLB 与清单的映射不一致 {node['id']}。")
    failed = [k for k, v in checks.items() if v["status"] != "PASS"]
    if glb["status"] != "PASS":
        failed.append("GLB 世界包围盒")
    return {"status": "FAIL" if failed else "PASS", "input_id": sample, "input_sha256": record["sha256"],
            "inputs": [str(source_path), str(manifest_path), str(files["intermediate"]), str(files["glb"])],
            "failure_reasons": failed, "source_checks": checks, "glb": glb}


def main():
    parser = argparse.ArgumentParser(description="重新读取最终 GLB，复核源文件、坐标、三角形、层级、颜色和尺寸。")
    parser.add_argument("--out", type=Path, required=True, help="转换结果目录。")
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--input-id", action="append")
    parser.add_argument("--without-phase3-baseline", action="store_true")
    args = parser.parse_args()
    out = work_directory(args.out)
    require((out / "reports").resolve().is_relative_to(out), "报告目录指向复现目录之外。")
    samples = args.input_id or [r["input_id"] for r in read_json(out / "reports/转换批次.json")["samples"]]
    states = []
    for sample in samples:
        require(sample in {row["input_id"] for row in read_json(args.registry)["files"]} and Path(sample).name == sample,
                "待验收输入未登记或 ID 不合法。")
        try:
            result = validate(out, args.registry.resolve(), sample, not args.without_phase3_baseline)
        except (ValueError, OSError, KeyError, TypeError) as error:
            result = {"status": "BLOCKED" if isinstance(error, Blocked) else "FAIL", "input_id": sample,
                      "failure_reasons": [str(error)]}
        write_json(out / "reports" / f"{sample}-独立复验.json", result)
        print(f"{sample}  {result['status']}", flush=True)
        states.append(result["status"])
    return 0 if states and all(s == "PASS" for s in states) else 1


if __name__ == "__main__":
    sys.exit(main())
