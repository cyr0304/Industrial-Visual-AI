"""基于 OCCT 三角化绘制低成本的正交审计预览。"""

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from OCP.BRep import BRep_Tool
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

from occt_reader import shape_items


def triangles(shapes, deflection_mm):
    for shape, colors in shapes:
        mesher = BRepMesh_IncrementalMesh(shape, deflection_mm, False, 0.35, False)
        if not mesher.IsDone():
            raise ValueError("审计预览的 OCCT 三角化失败。")
        color = colors.get("surface", colors.get("general", [0.23, 0.32, 0.46, 1.0]))
        for item in shape_items(shape, TopAbs_FACE):
            face = TopoDS.Face(item)
            location = TopLoc_Location()
            mesh = BRep_Tool.Triangulation_s(face, location)
            if mesh is None or not mesh.NbTriangles():
                raise ValueError("审计预览的 B-rep 面缺少三角形。")
            transform = location.Transformation()
            points = {i: mesh.Node(i).Transformed(transform).Coord() for i in range(1, mesh.NbNodes() + 1)}
            for index in range(1, mesh.NbTriangles() + 1):
                a, b, c = mesh.Triangle(index).Get()
                if face.Orientation() == TopAbs_REVERSED:
                    b, c = c, b
                yield (points[a], points[b], points[c]), color


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def sub(a, b):
    return [x - y for x, y in zip(a, b)]


def cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def normalized(vector):
    length = math.sqrt(dot(vector, vector))
    return [value / length for value in vector]


def srgb(value):
    return 12.92 * value if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055


def rasterize(image, projected, center_x, center_y, scale):
    width, height = image.size
    pixels = image.load()
    depth_buffer = [float("-inf")] * (width * height)
    for screen, depths, color in projected:
        (ax, ay), (bx, by), (cx, cy) = [
            (520 + (x - center_x) * scale, 378 - (y - center_y) * scale) for x, y in screen
        ]
        denominator = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        if abs(denominator) < 1e-8:
            continue
        min_x = max(0, math.ceil(min(ax, bx, cx) - 0.5))
        max_x = min(width - 1, math.floor(max(ax, bx, cx) - 0.5))
        min_y = max(0, math.ceil(min(ay, by, cy) - 0.5))
        max_y = min(height - 1, math.floor(max(ay, by, cy) - 0.5))
        a_dx = (by - cy) / denominator
        b_dx = (cy - ay) / denominator
        for y in range(min_y, max_y + 1):
            row = y * width
            a = ((by - cy) * (min_x + 0.5 - cx) + (cx - bx) * (y + 0.5 - cy)) / denominator
            b = ((cy - ay) * (min_x + 0.5 - cx) + (ax - cx) * (y + 0.5 - cy)) / denominator
            for x in range(min_x, max_x + 1):
                c = 1 - a - b
                if min(a, b, c) >= -1e-8:
                    depth = a * depths[0] + b * depths[1] + c * depths[2]
                    if depth > depth_buffer[row + x]:
                        depth_buffer[row + x] = depth
                        pixels[x, y] = color
                a += a_dx
                b += b_dx


def render(path, title, shapes, root_geometry, font_path):
    if not Path(font_path).is_file():
        raise ValueError("预览需要支持简体中文的字体，请用 --font 指定。")
    diagonal = max(math.hypot(*record["bounds"]["size"]) for record in root_geometry)
    deflection = max(0.03, diagonal / 850)
    viewing = normalized([1, -1, 1])
    right = normalized(cross([0, 0, 1], viewing))
    up = cross(viewing, right)
    light = normalized([0.1, -0.45, 0.9])
    projected = []
    for points, color in triangles(shapes, deflection):
        normal = cross(sub(points[1], points[0]), sub(points[2], points[0]))
        if dot(normal, normal) < 1e-20:
            continue
        screen = [(dot(right, p), dot(up, p)) for p in points]
        depths = [dot(viewing, point) for point in points]
        factor = 0.52 + 0.48 * max(0, dot(normalized(normal), light))
        rgb = tuple(round(255 * srgb(min(1, max(0, value * factor)))) for value in color[:3])
        projected.append((screen, depths, rgb))
    if not projected:
        raise ValueError("审计预览没有可绘制的三角形。")
    xs = [x for screen, _, _ in projected for x, _ in screen]
    ys = [y for screen, _, _ in projected for _, y in screen]
    center_x = (max(xs) + min(xs)) / 2
    center_y = (max(ys) + min(ys)) / 2
    scale = min(850 / max(max(xs) - min(xs), 1e-12), 492 / max(max(ys) - min(ys), 1e-12))
    image = Image.new("RGB", (1040, 720), "#f0f4f7")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(font_path), 30)
    small = ImageFont.truetype(str(font_path), 18)
    draw.rectangle((38, 106, 1002, 650), fill="#e1e9ef")
    rasterize(image, projected, center_x, center_y, scale)
    draw.text((38, 24), "STEP 几何审计预览", fill="#162d41", font=font)
    draw.text((38, 66), title, fill="#314e63", font=small)
    draw.text((38, 673), "正交等轴方向 · 本地几何抽检 · 视图比例随模型自动适配", fill="#314e63", font=small)
    image.save(path)
    return {"status": "PASS", "linear_deflection_mm": deflection, "projected_triangles": len(projected)}
