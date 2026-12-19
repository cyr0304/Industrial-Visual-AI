"""可重复运行的本地 STEP → Blender → GLB 转换入口。"""

import argparse
import math
import os
import re
import shutil
import subprocess
import sys
import traceback
from pathlib import Path
from time import perf_counter

from cad_reader import extract, verified_input
from common import Blocked, PHASE, box_union, digest, read_json, require, stable_digest, work_directory, write_json
from glb_validator import inspect
from source_qa import official_references, source_qa

DIRECTORIES = ("intermediate", "blender", "glb", "manifests", "reports")
DEFAULT_BLENDER = Path(r"D:\Program Files\Blender Foundation\blender-5.2.3-windows-x64\blender.exe")
REGISTRY = PHASE / "CAD-Inputs/CAD-Input-Registry.json"
BASELINE = PHASE / "outputs/reports/Phase3-0-CAD-Audit.json"
VERIFICATION = PHASE / "qa/phase3-0-verification.json"


def subprocess_blender(blender, manifest, mode, log, *args, project=None):
    command = [str(blender), "-b", "--factory-startup", "--disable-autoexec"]
    if project:
        command.append(str(project))
    command.extend(["--python-exit-code", "9", "--python", str(Path(__file__).with_name("blender_scene.py")),
                    "--", mode, str(manifest), *(str(a) for a in args)])
    with log.open("wb") as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=180, check=False)
    require(result.returncode == 0, f"Blender {mode} 退出码 {result.returncode}。见 {log.name}。")


def run_sample(record, registry, out, blender, settings, names, baseline, verification):
    sample = record["input_id"]
    files = {
        "intermediate": out / "intermediate" / sample / "mesh-data.json",
        "manifest": out / "manifests" / sample / "scene-manifest.json",
        "blend": out / "blender" / f"{sample}.blend",
        "glb": out / "glb" / f"{sample}.glb",
        "blend_reopen": out / "reports" / f"{sample}-Blender重开.json",
        "build_log": out / "reports" / f"{sample}-构建.log",
        "reopen_log": out / "reports" / f"{sample}-重开.log",
        "qa": out / "reports" / f"{sample}-QA.json",
    }
    for path in files.values():
        path.parent.mkdir(parents=True, exist_ok=True)
    require(not any(path.exists() for path in files.values()), f"{sample} 的输出目录已有结果，请选择独立输出目录。")
    result = {"input_id": sample, "input_sha256": record["sha256"], "registry": str(registry),
              "registered_inputs": {key: record[key] for key in ("original_path", "working_copy")},
              "source_license_status": record.get("license_status", "UNKNOWN"),
              "source_discrepancy": record.get("provenance", {}).get("source_discrepancy"),
              "artifacts": {}, "seconds": {}, "status": "FAIL"}
    start = perf_counter()
    stage = "输入哈希"
    try:
        path, data, info = verified_input(record, registry)
        result["input_hash_check"] = {"status": "PASS", "sha256": record["sha256"], "bytes": len(data)}
        if not blender.is_file():
            raise Blocked("找不到 Blender 可执行文件，请指定 --blender。")
        stage = "XDE 读取和 B-rep 三角化"
        timer = perf_counter()
        manifest, meshes = extract(path, data, info, record, settings, names)
        result["seconds"]["xde_and_mesh"] = perf_counter() - timer
        write_json(files["manifest"], manifest)
        write_json(files["intermediate"], meshes)
        stage = "CAD 基准、单位与源实体检查"
        timer = perf_counter()
        result["source_checks"] = source_qa(path, data, manifest, baseline, verification, meshes)
        result["seconds"]["source_qa"] = perf_counter() - timer
        stage = "Blender 构建和导出"
        timer = perf_counter()
        subprocess_blender(blender, files["manifest"], "build", files["build_log"],
                           files["intermediate"], files["blend"], files["glb"])
        require(files["blend"].is_file() and files["glb"].is_file(), "Blender 未写出两种成品。")
        result["seconds"]["blender_build_and_export"] = perf_counter() - timer
        stage = "Blender 工程重开"
        timer = perf_counter()
        subprocess_blender(blender, files["manifest"], "reopen", files["reopen_log"], files["blend_reopen"], project=files["blend"])
        result["blend_reopen"] = read_json(files["blend_reopen"])
        result["seconds"]["blender_reopen"] = perf_counter() - timer
        stage = "独立 GLB 解析"
        timer = perf_counter()
        reference = box_union(row["bounds"] for row in baseline["root_geometry"]) if baseline else None
        result["glb"] = inspect(files["glb"], manifest, meshes, reference)
        result["seconds"]["glb_validation"] = perf_counter() - timer
        for node in manifest["nodes"]:
            glb = result["glb"]["nodes"][node["id"]]
            node.update({key: glb[key] for key in ("glb_node_index", "glb_node_name", "glb_mesh_index", "glb_materials")})
        manifest["artifacts"] = {key: {"path": files[key].relative_to(out).as_posix(), "sha256": digest(files[key])}
                                 for key in ("intermediate", "blend", "glb")}
        write_json(files["manifest"], manifest)
        failed = [name for name, row in result["source_checks"].items() if row["status"] != "PASS"]
        if result["glb"]["status"] != "PASS":
            failed.append("GLB 世界包围盒")
        result["status"] = "PASS" if not failed and result["blend_reopen"]["status"] == "PASS" else "FAIL"
        result["failure_reasons"] = failed
        result["semantic_sha256"] = stable_digest({
            "glb": result["glb"]["semantic_sha256"], "source_checks": result["source_checks"],
            "definitions": manifest["definitions"], "nodes": manifest["nodes"],
            "blender_objects": result["blend_reopen"]["objects"],
        })
    except Exception as error:
        result["status"] = "BLOCKED" if isinstance(error, Blocked) else "FAIL"
        result["failure_stage"] = stage
        result["failure_reasons"] = [str(error)]
        result["traceback"] = traceback.format_exc()
    result["seconds"]["total"] = perf_counter() - start
    for key, file in files.items():
        if file.is_file():
            result["artifacts"][key] = {"path": file.relative_to(out).as_posix(), "sha256": digest(file), "bytes": file.stat().st_size}
    write_json(files["qa"], result)
    return result


def main():
    parser = argparse.ArgumentParser(description="使用登记的 STEP 文件转换、构建 Blender、导出并独立核验 GLB。")
    parser.add_argument("--registry", type=Path, default=REGISTRY, help="输入登记表。")
    parser.add_argument("--input-id", action="append", help="按登记 ID 选样，可重复传入。")
    parser.add_argument("--out", type=Path, required=True, help="本轮独立输出目录。")
    parser.add_argument("--blender", type=Path, default=Path(os.environ.get("CAD_PIPELINE_BLENDER",
                        shutil.which("blender") or DEFAULT_BLENDER)), help="Blender 可执行文件。")
    parser.add_argument("--linear-mm", type=float, default=0.12, help="OCCT 绝对线性挠度，单位毫米。")
    parser.add_argument("--angular-rad", type=float, default=0.25, help="OCCT 角度挠度，单位弧度。")
    parser.add_argument("--without-phase3-baseline", action="store_true", help="仅对新输入独立验收，跳过 Phase 3-0 对照。")
    args = parser.parse_args()
    require(math.isfinite(args.linear_mm) and args.linear_mm > 0 and
            math.isfinite(args.angular_rad) and 0 < args.angular_rad <= math.pi, "网格参数超出范围。")
    out = work_directory(args.out)
    require(not (out / "reports/转换批次.json").exists(), "输出目录已有批次，请选择独立目录。")
    registry = args.registry.resolve()
    records = read_json(registry)["files"]
    ids = [row["input_id"] for row in records]
    require(len(set(ids)) == len(ids) and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", s) for s in ids),
            "登记表的输入 ID 重复或含无效字符。")
    if args.input_id:
        require(set(args.input_id) <= set(ids), "存在未登记的输入 ID。")
        records = [r for r in records if r["input_id"] in args.input_id]
    require(bool(records), "没有可处理的登记输入。")
    baselines, verification = ({}, {}) if args.without_phase3_baseline else official_references(BASELINE, VERIFICATION)
    require(args.without_phase3_baseline or all(row["input_id"] in baselines and row["sha256"] in verification for row in records),
            "部分输入缺少 Phase 3-0 记录，新输入请使用 --without-phase3-baseline。")
    require(not registry.is_relative_to(out) and not any((registry.parent / row[key]).resolve().is_relative_to(out) for row in records
                    for key in ("original_path", "working_copy")), "输出目录包含登记的输入文件。")
    settings = {"linear_mm": args.linear_mm, "angular_rad": args.angular_rad}
    display_names = read_json(Path(__file__).with_name("display-names.json"))
    out.mkdir(parents=True, exist_ok=True)
    lock = out / ".转换运行.lock"
    try:
        with lock.open("x", encoding="utf-8") as stream:
            stream.write(str(os.getpid()))
    except FileExistsError as error:
        raise Blocked("此输出目录已有正在运行或中断的转换，请选择独立目录。") from error
    try:
        require(not (out / "reports/转换批次.json").exists(), "输出目录已有批次，请选择独立目录。")
        for directory in DIRECTORIES:
            path = out / directory
            require(path.resolve().is_relative_to(out), "输出子目录指向交付目录之外。")
            path.mkdir(parents=True, exist_ok=True)
        results = []
        for row in records:
            result = run_sample(row, registry, out, args.blender.resolve(), settings, display_names,
                                baselines.get(row["input_id"]), verification.get(row["sha256"]))
            results.append(result)
            print(f"{row['input_id']}  {result['status']}  {result['seconds']['total']:.2f} 秒", flush=True)
            for reason in result["failure_reasons"]:
                print(f"  {reason}", flush=True)
        return summarize(out, args.blender.resolve(), settings, results)
    finally:
        lock.unlink()


def summarize(out, blender, settings, results):
    states = {row["status"] for row in results}
    state = "FAIL" if "FAIL" in states else "BLOCKED" if "BLOCKED" in states else "PASS"
    write_json(out / "reports/转换批次.json", {"status": state, "tessellation": settings,
               "blender_executable": str(blender), "python_version": sys.version.split()[0],
               "samples": [{key: row.get(key) for key in ("input_id", "status", "semantic_sha256", "seconds")} for row in results]})
    return 0 if state == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
