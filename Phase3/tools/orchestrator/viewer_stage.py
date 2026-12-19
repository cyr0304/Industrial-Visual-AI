"""从已验收的 GLB 和 Manifest 创建可移植的产品查看器。"""

import shutil
import threading

from config import Blocked, NODE, VIEWER, digest, load, save
from standalone import listen


def generate(stage, out, job_id):
    app = VIEWER / "dist"
    if not (app / "index.html").is_file():
        raise Blocked("查看器生产构建缺失，请在查看器源码目录运行 npm run build。")
    manifest = load(stage / "qa/scene-manifest.json")
    model = stage / "export/model.glb"
    qa = load(stage / "qa/glb-qa.json")
    if qa["status"] != "PASS" or digest(model) != manifest["artifacts"]["glb"]["sha256"]:
        raise ValueError("GLB 验收结果与场景清单不一致。")
    if any(not row["id"] or row["glb_node_index"] is None for row in manifest["nodes"]):
        raise ValueError("场景清单包含无法绑定的节点。")
    shutil.copytree(app, out, dirs_exist_ok=True)
    cad = out / "cad" / job_id
    cad.mkdir(parents=True)
    shutil.copyfile(model, cad / "model.glb")
    shutil.copyfile(stage / "qa/scene-manifest.json", cad / "scene-manifest.json")
    save(out / "products.json", [{
        "id": job_id, "inputId": manifest["input_id"], "title": manifest["display_title"],
        "model": f"{job_id}/model.glb", "manifest": f"{job_id}/scene-manifest.json",
        "preview": f"cad/{job_id}/整体预览.png", "qa": qa["status"], "distribution": manifest["distribution"],
        "properties": {"solids": qa["metrics"]["mesh_nodes"], "instances": sum(bool(node["is_reference"]) for node in manifest["nodes"]),
                       "source_occurrences": manifest["step_occurrence_count"],
                       "dimensions_mm": manifest["cad_bounds_mm"]["size"], "materials": qa["metrics"]["materials"]},
    }])


def test(stage, out, run, channels):
    if not NODE or not (VIEWER / "node_modules/playwright/package.json").is_file():
        raise Blocked("缺少 Node.js 或 Playwright，请安装查看器锁定依赖。")
    with listen(stage / "viewer") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            run([NODE, VIEWER / "browser.mjs", url, out, ",".join(channels)], timeout=180, browser=True)
        finally:
            server.shutdown()
            thread.join()
