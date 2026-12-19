"""发布前组装独立交付目录和逐文件校验清单。"""

import shutil

from config import HOME, inventory, load, save


def generate(stage, out, state):
    product = load(stage / "viewer/products.json")[0]
    for source, target in (
        ("viewer", "viewer"), ("audit/audit.json", "reports/CAD审计.json"),
        ("geometry/source-qa.json", "reports/源几何验收.json"),
        ("export/blender-reopen.json", "reports/Blender重开.json"),
        ("qa/glb-qa.json", "reports/GLB验收.json"), ("browser/browser.json", "reports/浏览器验收.json"),
        ("browser/整体预览.png", "viewer/" + product["preview"]),
        ("browser/分离预览.png", "reports/分离预览.png"), ("blender/model.blend", "blender/model.blend"),
    ):
        origin, destination = stage / source, out / target
        if origin.is_dir():
            shutil.copytree(origin, destination)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(origin, destination)
    for evidence in (stage / "browser").glob("*.png"):
        if evidence.name not in {"整体预览.png", "分离预览.png"}:
            shutil.copyfile(evidence, out / "reports" / evidence.name)
    shutil.copyfile(HOME / "standalone.py", out / "启动查看器.py")
    metrics = load(out / "reports/GLB验收.json")["metrics"]
    cad = load(out / "reports/CAD审计.json")
    report = {
        "status": "PASS", "input": state["input"], "job_id": state["id"], "product": product,
        "cad": {"solids": cad["solid_count"], "assemblies": cad["xde_assembly_definition_count"],
                "instances": cad["xde_component_occurrence_count"], "colors": cad["xde_color_table_count"],
                "compounds": sum(root["shape_type"] == "COMPOUND" for root in cad["root_geometry"]),
                "units": cad["source_units"]}, "glb": metrics,
        "conversion_seconds": round(sum(state["stages"][key]["seconds"] for key in ("geometry", "blender", "export")), 3),
        "production_seconds_before_delivery": round(sum(row.get("seconds", 0) for row in state["stages"].values()), 3),
        "toolchain": state["toolchain"],
    }
    save(out / "reports/交付验收.json", report)
    (out / "README.md").write_text(
        f'# {product["title"]}\n\n{product["distribution"]}。任务 {state["id"]}。\n\n'
        '在交付根目录运行 python -B 启动查看器.py，随后访问 http://127.0.0.1:5334/ 。'
        '可通过 --port 更改本机端口。打开查看器需要支持 WebGL 2 的桌面浏览器。\n\n'
        '查看器使用本目录中的 GLB 与场景清单，可随目录移动。'
        '浏览器与几何验收见 reports，Blender 场景位于 blender。\n',
        encoding="utf-8",
    )
    hashes = inventory(out)
    (out / "SHA256SUMS.txt").write_text("".join(f"{value}  {key}\n" for key, value in hashes.items()), encoding="utf-8")
