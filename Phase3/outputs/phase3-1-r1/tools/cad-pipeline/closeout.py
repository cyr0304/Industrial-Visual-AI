"""汇总已完成的本地验收证据并生成交付校验清单。"""

import argparse
from collections import Counter
from pathlib import Path

from common import DELIVERY, digest, read_json, require, write_json

LIMITATIONS = [
    "两份 Asahi 均为单个源 Compound。各 9 个可选 Solid 节点是转换器派生结构，源没有逐件零件定义、原生装配引用或颜色。",
    "Asahi 规格待核对样本的下载条目使用 5IN，STEP 内部 FILE_NAME 与 PRODUCT 使用 .5IN。实际公称规格待核对，当前几何及单位以 STEP 为准。",
    "两份 Asahi 的公开展示和再分发许可待确认，衍生文件与预览限本地内部技术验证。",
    "未覆盖共享定义的多位置复用、非单位组件变换、复杂嵌套装配及其他 CAD 产品类型。当前 Innerscene 的 6 个组件局部变换均为单位矩阵。",
    "当前支持带可追溯闭合 Solid 的单一已知长度单位 STEP。混合或未知单位、外部依赖、开放曲面、源 B-rep 无法唯一映射等情况须重新验证或扩展。",
    "颜色验收范围为本批实际存在的 XDE 表面颜色。复杂实例着色、透明件、PMI、制造公差、机械干涉设计验收和材料牌号未覆盖。",
    "Innerscene 阀体与两端法兰在源 STEP 中有实体交集和同半径内孔。整体预览局部条纹来自孔壁重叠，位置与重叠按源保留。",
    "本批 Blender 工程验证使用后台重开及逐件选择和隐藏。预览由同一毫米中间网格在 CPU 绘制，未开展 Blender 图形界面或 Web Viewer 性能验收。",
    "两次运行的 GLB 字节完全相同，Blender 工程重开数据一致而文件哈希存在差异。复现门禁以模型数据和验收数值为准。",
]


def inventory(out, excluded):
    files = sorted((p for p in out.rglob("*") if p.is_file() and p not in excluded), key=lambda p: p.relative_to(out).as_posix())
    require(all(p.resolve().is_relative_to(out) for p in files), "交付文件指向交付目录以外。")
    return files


def main():
    parser = argparse.ArgumentParser(description="根据验收文件汇总 Phase 3-1 门禁和全量 SHA-256。")
    parser.add_argument("--out", type=Path, default=DELIVERY)
    args = parser.parse_args()
    out = args.out.resolve()
    require(out == DELIVERY.resolve(), "正式汇总应从 Phase 3-1 正式交付目录运行。")
    reports = out / "reports"
    report = reports / "Phase3-1-Final-Report.md"
    qa_path = reports / "Phase3-1-QA.json"
    sha_path = out / "manifests/Phase3-1-SHA256SUMS.txt"
    require(report.is_file() and (reports / "从原始STEP复现.md").is_file(), "缺少正式报告或复现说明。")
    batch = read_json(reports / "转换批次.json")
    repeat = read_json(reports / "复现检查.json")
    negative = read_json(reports / "拒绝测试.json")
    protection = read_json(reports / "原件与冻结保护.json")
    previews = read_json(reports / "预览人工检查.json")
    preview_automation = read_json(reports / "预览自动检查.json")
    overlap = read_json(reports / "Innerscene源重叠.json")
    source_colors, samples, meshes = set(), [], {}
    for row in batch["samples"]:
        sample = row["input_id"]
        detail = read_json(reports / f"{sample}-QA.json")
        independent = read_json(reports / f"{sample}-独立复验.json")
        manifest = read_json(out / "manifests" / sample / "scene-manifest.json")
        nodes = [n for n in manifest["nodes"] if n["mesh_id"]]
        meshes[sample] = manifest
        colors = {tuple(m["rgba_linear"]) for n in nodes for m in n["glb_materials"]}
        if manifest["xde_color_table_count"]:
            source_colors.update(colors)
        samples.append({
            "input_id": sample, "title": manifest["display_title"], "status": detail["status"],
            "independent_glb_status": independent["status"], "blender_reopen_status": detail["blend_reopen"]["status"],
            "sha256": detail["input_sha256"], "metrics": detail["glb"]["metrics"], "seconds": detail["seconds"],
            "source_occurrences": manifest["step_occurrence_count"], "geometry_solids": len(nodes),
            "source_colors": manifest["xde_color_table_count"], "glb_bounds": detail["glb"]["bounds"],
            "source_length_to_mm": manifest["units"]["source_length_to_mm"],
            "specification_conflict": manifest["source_discrepancy"], "license_status": manifest["license_status"],
            "artifacts": detail["artifacts"], "sample_qa": f"reports/{sample}-QA.json",
            "independent_qa": f"reports/{sample}-独立复验.json",
        })
    native = [s for s in samples if s["source_occurrences"]]
    derived = [s for s in samples if not s["source_occurrences"]]
    all_samples_pass = len(samples) == 3 and all(s["status"] == "PASS" for s in samples)
    native_structure = len(native) == 1 and (
        native[0]["source_occurrences"] == native[0]["geometry_solids"] == 6 and
        sum(d["kind"] == "零件定义" for d in meshes[native[0]["input_id"]]["definitions"]) == 6 and
        sum(n["kind"] == "assembly" and n["parent_id"] is None for n in meshes[native[0]["input_id"]]["nodes"]) == 1)
    derived_structure = len(derived) == 2 and all(
        s["geometry_solids"] == 9 and s["metrics"]["mesh_nodes"] == 9 and
        all(n.get("structure_origin") == "转换器派生结构" for n in meshes[s["input_id"]]["nodes"] if n["mesh_id"]) and
        s["source_colors"] == 0 and s["license_status"] == "UNKNOWN" for s in derived)
    assets_match = True
    for s in samples:
        for asset in s["artifacts"].values():
            path = out / asset["path"]
            assets_match &= path.is_file() and digest(path) == asset["sha256"]
    preview_match = len(previews["images"]) == len(preview_automation["images"]) == 7 and all(
        digest(out / item["path"]) == item["sha256"] and item["status"] == "PASS" for item in previews["images"])
    gates = {
        "三份 STEP 完成真实几何转换": all_samples_pass,
        "三份 Blender 场景后台重开": all(s["blender_reopen_status"] == "PASS" for s in samples),
        "三份 GLB 独立解析": all(s["independent_glb_status"] == "PASS" for s in samples),
        "Innerscene 6 个组件全部追溯": native_structure,
        "Innerscene 4 种源颜色": len(native) == 1 and native[0]["source_colors"] == len(source_colors) == 4,
        "两份 Asahi 各 9 个源 Solid": derived_structure,
        "英寸、毫米与米的换算": all_samples_pass and all(s["source_length_to_mm"] == 25.4 for s in derived),
        "零件、位置与包围盒符合基准": all_samples_pass and overlap["status"] == "PASS",
        "可重复运行和故障拒绝": repeat["status"] == negative["status"] == "PASS",
        "原始 CAD 与 BV-02 冻结保护": protection["status"] == "PASS",
        "产物哈希复核": assets_match,
        "简体中文预览": preview_automation["status"] == previews["status"] == "PASS" and preview_match,
        "限制和覆盖缺口": bool(LIMITATIONS) and sum(bool(s["specification_conflict"]) for s in samples) == 1,
    }
    status = "PASS" if all(gates.values()) else "FAIL"
    files = inventory(out, {qa_path, sha_path})
    counts = dict(sorted(Counter(p.relative_to(out).parts[0] for p in (*files, qa_path, sha_path)).items()))
    aggregate = {"phase": "3-1", "revision": "R1", "status": status, "ready_for_phase_3_2": status == "PASS",
                 "scope_for_next_phase": "后续阶段的本地技术工作，Asahi 仍限本地内部核验",
                 "gates": {k: "PASS" if v else "FAIL" for k, v in gates.items()}, "samples": samples,
                 "deliverables": {"file_count_including_sha_list": len(files) + 2, "sha256_entries": len(files) + 1,
                                  "file_count_by_top_directory": counts, "final_report": report.relative_to(out).as_posix(),
                                  "sha256_manifest": sha_path.relative_to(out).as_posix()},
                 "evidence": {"repeatability": "reports/复现检查.json", "negative_tests": "reports/拒绝测试.json",
                              "original_protection": "reports/原件与冻结保护.json", "visual_checks": "reports/预览人工检查.json",
                              "source_overlap": "reports/Innerscene源重叠.json",
                              "reproduction_guide": "reports/从原始STEP复现.md"},
                 "known_limitations": LIMITATIONS}
    write_json(qa_path, aggregate)
    sha_path.write_text("".join(f"{digest(p)}  {p.relative_to(out).as_posix()}\n" for p in inventory(out, {sha_path})),
                        encoding="utf-8", newline="\n")
    from verify_checksums import verify
    verified = verify(out, sha_path)
    require(verified == aggregate["deliverables"]["sha256_entries"], "交付清单条目数不一致。")
    print(f"Phase 3-1 {status}，{len(samples)} 份样本，{verified} 项 SHA-256 复核通过。")
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
