"""本地生成中文工程图卡。绘制数据与最终 GLB 共用同一批三角形。"""

import argparse
import math
import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from common import PHASE, bounds, cross, dot, read_json, require, sub, transform, work_directory, write_json
sys.path.insert(0, str(PHASE / "cad-parser"))
from preview import normalized, rasterize, srgb

VIEW = normalized((1, -1, 1))
RIGHT = normalized(cross((0, 0, 1), VIEW))
UP = cross(VIEW, RIGHT)
LIGHT = normalized((0.05, -0.45, 0.95))
INK, MUTED, LINE, FIELD, PAPER = "#172e43", "#405970", "#c9d8e4", "#e5edf3", "#f6f9fb"
PALETTE = ("#4183b5", "#a76036", "#388b78", "#8a6ab5", "#c15966", "#69833e", "#4c9da9", "#a98235", "#5a6b86")


def rgb(color):
    return [int(color[i:i + 2], 16) for i in (1, 3, 5)]


def scale_label(scale):
    decade = 10 ** math.floor(math.log10(172 / scale))
    return max(n * decade for n in (1, 2, 5) if n * decade * scale <= 172)


class Cards:
    def __init__(self, font):
        self.fonts = {s: ImageFont.truetype(str(font), s) for s in (15, 17, 19, 22, 26, 35)}
        self.text_boxes = 0

    def label(self, draw, point, text, size=19, color=INK, max_width=None):
        font = self.fonts[size]
        if max_width is not None:
            require(draw.textlength(text, font=font) <= max_width, f"预览文字超宽 {text}")
        draw.text(point, text, font=font, fill=color)
        self.text_boxes += 1

    def geometry(self, part, size=(760, 500), override_color=None, scale=None):
        projected = []
        for vertices, data in part:
            screen = [(dot(RIGHT, p), dot(UP, p)) for p in vertices]
            depths = [dot(VIEW, p) for p in vertices]
            for face in data["faces"]:
                rgba = face["style"]["rgba_linear"]
                lo, hi = face["start"], face["start"] + face["count"]
                for i, j, k in data["triangles"][lo:hi]:
                    a, b, c = vertices[i], vertices[j], vertices[k]
                    normal = cross(sub(b, a), sub(c, a))
                    intensity = 0.58 + 0.42 * max(0, dot(normalized(normal), LIGHT))
                    if override_color:
                        color = tuple(round(v * intensity) for v in rgb(override_color))
                    else:
                        color = tuple(round(255 * srgb(min(1, max(0, v * intensity)))) for v in rgba[:3])
                    projected.append(((screen[i], screen[j], screen[k]), (depths[i], depths[j], depths[k]), color))
        require(bool(projected), "无法绘制没有三角形的模型。")
        x, y = zip(*(p for triangle, _, _ in projected for p in triangle))
        width, height = size
        fit = min((width - 36) / max(max(x) - min(x), 1e-9), (height - 36) / max(max(y) - min(y), 1e-9))
        scale = min(scale, fit) if scale else fit
        offset_x, offset_y = (min(x) + max(x)) / 2, (min(y) + max(y)) / 2
        # 复用 Phase 3-0 深度缓冲。调整其固定绘制中心到当前图框中心。
        image = Image.new("RGB", size, FIELD)
        rasterize(image, sorted(projected, key=lambda row: max(row[1]), reverse=True),
                  offset_x + (520 - width / 2) / scale,
                  offset_y + (height / 2 - 378) / scale, scale)
        return image, scale

    def background(self, heading, subheading, height=840):
        image = Image.new("RGB", (1440, height), PAPER)
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 1440, 7), fill="#2a7790")
        self.label(draw, (45, 29), heading, 35, max_width=1340)
        self.label(draw, (47, 86), subheading, 19, MUTED, 1340)
        draw.line((46, 126, 1394, 126), fill=LINE, width=2)
        return image, draw

    def overall(self, title, manifest, qa, parts, file):
        image, draw = self.background(title, "整体等轴测  /  原始 CAD 位置")
        picture, scale = self.geometry(parts, (930, 568))
        image.paste(picture, (46, 150))
        unit = scale_label(scale)
        end = 72 + round(unit * scale)
        draw.line((72, 735, end, 735), fill=INK, width=3)
        for x in (72, end):
            draw.line((x, 729, x, 741), fill=INK, width=2)
        self.label(draw, (72, 746), f"{unit:g} 毫米", 15)
        x = 1009
        self.label(draw, (x, 154), "几何与单位验收", 26)
        glb = qa["glb"]
        self.label(draw, (x, 205), "CAD 基准尺寸（毫米）", 19)
        for i, axis in enumerate("XYZ"):
            self.label(draw, (x, 247 + i * 37), f"{axis}   {glb['bounds']['reference_mm']['size'][i]:.3f}", 22)
        self.label(draw, (x, 375), "GLB 尺寸误差（毫米）", 19)
        for i, axis in enumerate("XYZ"):
            error = glb["bounds"]["absolute_error_mm"]["size"][i]
            limit = glb["bounds"]["tolerance_mm"][i]
            self.label(draw, (x, 413 + i * 33), f"{axis}   {error:.3f} / 容限 {limit:.3f}", 17)
        src = "英寸 × 25.4 → 毫米" if manifest["units"]["source_length_to_mm"] == 25.4 else "毫米 → 毫米"
        for i, line in enumerate((f"STEP  {src}", "GLB  毫米 × 0.001 → 米",
                                  f"GLB  {glb['metrics']['triangles']:,} 个三角形",
                                  "几何与单位检查通过" if qa["status"] == "PASS" else "存在待处理的验收项")):
            self.label(draw, (x, 540 + i * 37), line, 19, MUTED, 384)
        status = "原生装配 · 保留源颜色" if manifest["step_occurrence_count"] else "源复合形体 · 中性展示材质 · 限本地内部核验"
        if qa.get("source_overlap_note"):
            status += f"  /  {qa['source_overlap_note']}"
        if manifest["source_discrepancy"]:
            status += "  /  .5IN 与 5IN 规格冲突待核对"
        self.label(draw, (46, 797), status, 17, MUTED, 1320)
        image.save(file)

    def structure(self, title, manifest, nodes, parts, file):
        height = max(800, 240 + math.ceil(len(nodes) / 3) * 280, 380 + len(nodes) * 62)
        image, draw = self.background(title, "结构与层级  /  独立几何观察", height)
        native = bool(manifest["step_occurrence_count"])
        self.label(draw, (48, 156), "STEP 原生装配" if native else "STEP 源复合形体", 26)
        self.label(draw, (48, 203), f"{len(nodes)} 个源组件实例" if native else f"{len(nodes)} 个闭合几何实体", 19)
        self.label(draw, (48, 236), "源零件定义与装配引用" if native else "Solid 层级由转换器派生", 17, MUTED)
        end_y = 303 + (len(nodes) - 1) * 62
        draw.line((60, 273, 60, end_y + 9), fill=LINE, width=2)
        for i, node in enumerate(nodes):
            y = 303 + i * 62
            draw.line((60, y + 9, 76, y + 9), fill=LINE, width=2)
            draw.rounded_rectangle((80, y + 1, 99, y + 20), radius=4, fill=PALETTE[i % len(PALETTE)])
            self.label(draw, (111, y - 5), node["display_name"], 17, max_width=302)
            source = node["source_occurrence"]
            ref = f"引用 {source['step_entity']}  ·  " if source else ""
            self.label(draw, (112, y + 20), f"{ref}几何 {node['source_brep']['step_entity']}", 15, MUTED, 300)
        cell_w, cell_h = 311, 266
        for i, (node, part) in enumerate(zip(nodes, parts, strict=True)):
            x, y = 421 + (i % 3) * 325, 154 + (i // 3) * 280
            color = PALETTE[i % len(PALETTE)]
            picture, _ = self.geometry([part], (cell_w, cell_h - 44), color)
            image.paste(picture, (x, y))
            draw.rectangle((x, y + cell_h - 44, x + cell_w, y + cell_h), fill="#eaf0f5")
            draw.ellipse((x + 13, y + cell_h - 29, x + 25, y + cell_h - 17), fill=color)
            self.label(draw, (x + 34, y + cell_h - 37), node["display_name"], 17, max_width=cell_w - 47)
        note = "分件图各自取景，颜色用于辨识。源位置见整体图。"
        if manifest["license_status"] == "UNKNOWN":
            note += "  限本地内部核验。"
        self.label(draw, (46, height - 55), note, 17, MUTED)
        image.save(file)

    def comparison(self, entries, file):
        image, draw = self.background("三份 STEP 的源结构对照", "等轴测方向一致  /  三图采用相同物理比例", 700)
        scales = []
        for _, _, _, parts in entries:
            screen = [(dot(RIGHT, point), dot(UP, point), 0) for vertices, _ in parts for point in vertices]
            w, h, _ = bounds(screen)["size"]
            scales.append(min((430 - 40) / w, (310 - 40) / h))
        scale = min(scales)
        for i, (title, manifest, nodes, parts) in enumerate(entries):
            x = 46 + i * 454
            picture, _ = self.geometry(parts, (430, 310), scale=scale)
            image.paste(picture, (x, 224))
            self.label(draw, (x, 150), title, 22, max_width=432)
            native = bool(manifest["step_occurrence_count"])
            self.label(draw, (x, 188), "原生装配" if native else "源复合形体", 19, MUTED)
            self.label(draw, (x, 560), f"1 个根装配 → {len(nodes)} 个组件实例" if native else
                       f"1 个源复合形体 → {len(nodes)} 个派生实体节点", 17, max_width=432)
            definitions = sum(d["kind"] == "零件定义" for d in manifest["definitions"])
            colors = manifest["xde_color_table_count"]
            self.label(draw, (x, 593), f"{definitions} 个零件定义 · {colors} 种源颜色" if native else
                       "0 条源装配引用 · 中性展示材质", 17, MUTED, 432)
        self.label(draw, (46, 650), "两份 Asahi 样本限本地内部核验。规格待核对条目保留 .5IN 与 5IN 差异。", 17, MUTED)
        image.save(file)


def main():
    parser = argparse.ArgumentParser(description="生成简体中文整体、结构和样本对照图。")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--font", type=Path, default=Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc")
    args = parser.parse_args()
    out = work_directory(args.out)
    preview_dir = out / "previews"
    require(all(path.resolve().is_relative_to(out) for path in (preview_dir, out / "reports")),
            "预览或报告目录指向复现目录之外。")
    preview_dir.mkdir(exist_ok=True)
    cards = Cards(args.font)
    batch = read_json(out / "reports/转换批次.json")
    entries, evidence = [], []
    for row in sorted(batch["samples"], key=lambda row: row["input_id"], reverse=True):
        sample = row["input_id"]
        qa = read_json(out / "reports" / f"{sample}-QA.json")
        overlap = out / "reports/Innerscene源重叠.json"
        if overlap.is_file():
            evidence_row = read_json(overlap)
            if evidence_row["status"] == "PASS" and evidence_row["input_sha256"] == qa["input_sha256"]:
                qa["source_overlap_note"] = evidence_row["preview_note"]
        require(qa["status"] == "PASS", f"{sample} 尚无通过的 GLB。")
        manifest = read_json(out / "manifests" / sample / "scene-manifest.json")
        mesh_data = read_json(out / "intermediate" / sample / "mesh-data.json")
        nodes = [node for node in manifest["nodes"] if node["mesh_id"]]
        parts = []
        for node in nodes:
            mesh = mesh_data[node["mesh_id"]]
            parts.append(([transform(node["world_transform_mm"], v) for v in mesh["vertices_mm"]], mesh))
        title = manifest["display_title"]
        overall = preview_dir / f"{sample}-整体等轴测.png"
        structure = preview_dir / f"{sample}-结构与层级.png"
        cards.overall(title, manifest, qa, parts, overall)
        cards.structure(title, manifest, nodes, parts, structure)
        entries.append((title, manifest, nodes, parts))
        evidence.extend([overall, structure])
        print(f"{title} 预览已生成", flush=True)
    if len(entries) == 3:
        comparison = preview_dir / "三样本源结构对照.png"
        cards.comparison(entries, comparison)
        evidence.append(comparison)
    files = []
    for path in evidence:
        with Image.open(path) as image:
            image.load()
            require(image.format == "PNG", "输出不是有效 PNG。")
            files.append({"path": path.relative_to(out).as_posix(), "size": image.size})
    write_json(out / "reports/预览自动检查.json", {"status": "PASS", "font": str(args.font), "checked_text_boxes": cards.text_boxes,
                                                  "images": files})


if __name__ == "__main__":
    main()
