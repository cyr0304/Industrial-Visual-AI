"""独立读取管线输出的 GLB 2.0 静态、内嵌、无压缩网格。"""

import json
import math
import struct
from collections import Counter
from functools import lru_cache

from common import (GLTF_TO_SOURCE, IDENTITY, SOURCE_TO_GLTF, bbox_comparison, bounds, box_union, close_values,
                    cross, dot, multiply, require, stable_digest, sub, transform, translation_scale)


def indexed(array, index):
    require(type(index) is int and 0 <= index < len(array), f"GLB 引用索引无效 {index}。")
    return array[index]


def finite(values):
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in values)


def reject_constant(name):
    raise ValueError(f"GLB JSON 含非法数值 {name}。")


def float32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def load_glb(path):
    data = path.read_bytes()
    require(len(data) >= 28, "GLB 文件头或块头缺失。")
    magic, version, size = struct.unpack_from("<4sII", data)
    require((magic, version, size) == (b"glTF", 2, len(data)), "GLB 头标记、版本或文件长度错误。")
    position, chunks = 12, []
    while position < size:
        require(position + 8 <= size, "GLB 块头截断。")
        length, kind = struct.unpack_from("<I4s", data, position)
        position += 8
        require(length % 4 == 0 and position + length <= size, "GLB 块长度或对齐错误。")
        chunks.append((kind, data[position:position + length]))
        position += length
    require([kind for kind, _ in chunks] == [b"JSON", b"BIN\x00"], "预期存在且仅存在 JSON 与 BIN 两个块。")
    doc = json.loads(chunks[0][1].decode("utf-8"), parse_constant=reject_constant)
    require(doc["asset"]["version"] == "2.0" and not doc.get("extensionsRequired"), "GLB 版本或必需扩展不受支持。")
    require(not any(doc.get(key) for key in ("animations", "skins", "cameras", "images")), "预期为静态 CAD 网格。")
    return doc, chunks[1][1]


def geometry_accessors(doc, blob):
    buffers = doc["buffers"]
    require(len(buffers) == 1 and "uri" not in buffers[0], "GLB 未使用单个内嵌缓冲区。")
    size = buffers[0]["byteLength"]
    require(type(size) is int and 0 < size <= len(blob) <= size + 3 and not any(blob[size:]), "BIN 缓冲区大小或填充无效。")
    for view in doc["bufferViews"]:
        offset, count = view.get("byteOffset", 0), view["byteLength"]
        require(view["buffer"] == 0 and not view.get("extensions") and type(offset) is type(count) is int and
                offset >= 0 and offset % 4 == 0 and count > 0 and offset + count <= size, "GLB 缓冲视图范围或对齐错误。")

    @lru_cache(maxsize=None)
    def decode(i):
        accessor = indexed(doc["accessors"], i)
        view = indexed(doc["bufferViews"], accessor["bufferView"])
        count, offset = accessor["count"], accessor.get("byteOffset", 0)
        require(not accessor.get("sparse") and not accessor.get("normalized") and type(count) is int and count > 0,
                "GLB accessor 稀疏、归一化或计数不符合输出约定。")
        type_id, shape = accessor["componentType"], accessor["type"]
        formats = {(5126, "VEC3"): "3f", (5121, "SCALAR"): "B", (5123, "SCALAR"): "H", (5125, "SCALAR"): "I"}
        require((type_id, shape) in formats, "GLB accessor 数据类型不符合输出约定。")
        item = struct.Struct("<" + formats[(type_id, shape)])
        component_size = 4 if shape == "VEC3" else item.size
        stride = view.get("byteStride", item.size)
        require(type(offset) is type(stride) is int and offset >= 0 and offset % component_size == 0 and
                stride >= item.size and stride % component_size == 0 and offset + (count - 1) * stride + item.size <= view["byteLength"],
                "GLB accessor 读取越界或对齐错误。")
        start = view.get("byteOffset", 0) + offset
        values = [item.unpack_from(blob, start + j * stride) for j in range(count)]
        require(all(finite(value) for value in values), "GLB accessor 含 NaN 或无限值。")
        for key, op in (("min", min), ("max", max)):
            if key in accessor:
                actual = [op(axis) for axis in zip(*values)]
                expected = accessor[key]
                require(finite(expected) and len(expected) == len(actual) and
                        actual == [float32(x) if shape == "VEC3" else x for x in expected],
                        f"GLB accessor {i} 的 {key} 与实际解码数值不一致。")
        return values

    for index in range(len(doc["accessors"])):
        decode(index)
    return decode


def node_matrix(node):
    if "matrix" in node:
        values = node["matrix"]
        require(len(values) == 16 and finite(values) and not any(key in node for key in ("translation", "rotation", "scale")),
                "GLB 节点矩阵非法或同时定义了 TRS。")
        matrix = tuple(tuple(values[col * 4 + row] for col in range(4)) for row in range(4))
        require(matrix[3] == (0, 0, 0, 1), "GLB 节点矩阵不是仿射矩阵。")
        return matrix
    t, q, s = node.get("translation", [0, 0, 0]), node.get("rotation", [0, 0, 0, 1]), node.get("scale", [1, 1, 1])
    require(len(t) == len(s) == 3 and len(q) == 4 and finite((*t, *q, *s)) and
            abs(math.hypot(*q) - 1) < 1e-5 and all(v != 0 for v in s), "GLB 节点的平移、旋转或缩放非法。")
    x, y, z, w = q
    rotation = (
        (1 - 2 * (y*y + z*z), 2 * (x*y - z*w), 2 * (x*z + y*w)),
        (2 * (x*y + z*w), 1 - 2 * (x*x + z*z), 2 * (y*z - x*w)),
        (2 * (x*z - y*w), 2 * (y*z + x*w), 1 - 2 * (x*x + y*y)),
    )
    return tuple(tuple(a * b for a, b in zip(row, s)) + (offset,) for row, offset in zip(rotation, t)) + (IDENTITY[3],)


def oriented_triangle(u, v, w):
    return min((u, v, w), (v, w, u), (w, u, v))


def expected_triangles(mesh):
    positions = [tuple(float32(v * 0.001) for v in transform(SOURCE_TO_GLTF, p)) for p in mesh["vertices_mm"]]
    result = {}
    for face in mesh["faces"]:
        key = tuple(float32(v) for v in face["style"]["rgba_linear"])
        counter = result.setdefault(key, Counter())
        for a, b, c in mesh["triangles"][face["start"]:face["start"] + face["count"]]:
            counter[oriented_triangle(positions[a], positions[b], positions[c])] += 1
    return result


def decode_mesh(doc, decode, index):
    mesh = indexed(doc["meshes"], index)
    require(mesh["primitives"], "GLB 存在空网格。")
    points, materials, primitive_rows = [], {}, []
    for primitive in mesh["primitives"]:
        require(primitive.get("mode", 4) == 4 and not primitive.get("extensions"), "GLB 图元并非未压缩三角形。")
        attributes = primitive["attributes"]
        require(set(attributes) == {"POSITION", "NORMAL"}, "GLB 图元缺少位置、法线或存在额外顶点数据。")
        pos, nor, inds = attributes["POSITION"], attributes["NORMAL"], primitive["indices"]
        pa, na, ia = [indexed(doc["accessors"], i) for i in (pos, nor, inds)]
        require(pa["type"] == na["type"] == "VEC3" and pa["componentType"] == na["componentType"] == 5126 and
                "min" in pa and "max" in pa and ia["type"] == "SCALAR" and ia["componentType"] in (5121, 5123, 5125),
                "GLB 位置、法线或索引的 accessor 类型错误。")
        vertices, normals = decode(pos), decode(nor)
        indices = [value for (value,) in decode(inds)]
        require(len(vertices) == len(normals) and len(indices) % 3 == 0 and min(indices) >= 0 and
                max(indices) < len(vertices) and len(set(indices)) == len(vertices), "GLB 索引越界或存在未使用的顶点。")
        require(all(abs(math.hypot(*v) - 1) < 1e-3 for v in normals), "GLB 含非单位法线。")
        material_index = primitive["material"]
        material = indexed(doc["materials"], material_index)
        rgba = tuple(material["pbrMetallicRoughness"].get("baseColorFactor", [1, 1, 1, 1]))
        require(len(rgba) == 4 and finite(rgba) and all(0 <= x <= 1 for x in rgba), "GLB 材质颜色无效。")
        counter = materials.setdefault(tuple(float32(x) for x in rgba), Counter())
        for a, b, c in zip(indices[::3], indices[1::3], indices[2::3]):
            u, v, w = vertices[a], vertices[b], vertices[c]
            winding = cross(sub(v, u), sub(w, u))
            require(math.hypot(*winding) > 1e-18, f"GLB 网格 {index} 存在零面积或无效三角形。")
            require(sum(dot(winding, normals[j]) for j in (a, b, c)) > 0, f"GLB 网格 {index} 的顶点法线与绕序相反。")
            counter[oriented_triangle(u, v, w)] += 1
        points.extend(vertices)
        primitive_rows.append({"material_index": material_index, "material_name": material.get("name"), "rgba_linear": rgba,
                               "vertices": len(vertices), "triangles": len(indices) // 3})
    return points, materials, primitive_rows


def inspect(path, manifest, intermediate, baseline=None):
    doc, blob = load_glb(path)
    decode = geometry_accessors(doc, blob)
    require(len(doc["scenes"]) == 1, "GLB 场景数量与导出约定不符。")
    scene = indexed(doc["scenes"], doc.get("scene", 0))
    by_id = {node["id"]: node for node in manifest["nodes"]}
    seen, matched, used_meshes, used_materials = set(), set(), set(), set()
    mapping = {}
    decoded_meshes, expected_meshes = {}, {}

    def walk(index, parent_id, parent_world):
        node = indexed(doc["nodes"], index)
        require(index not in seen, "GLB 存在多重父级、重复根或节点循环。")
        seen.add(index)
        extras = node["extras"]
        node_id = extras["cad_node_id"]
        require(node_id in by_id and node_id not in matched, f"GLB 节点 {node_id} 的 CAD 映射重复或缺失。")
        matched.add(node_id)
        source = by_id[node_id]
        require(source["parent_id"] == parent_id and node.get("name") == source["blender_object"] and
                extras.get("cad_kind") == source["kind"] and extras.get("cad_definition_id") == source["definition_id"],
                f"GLB 节点 {node_id} 的名称、层级或定义映射错误。")
        expected_occurrence = source["source_occurrence"]["step_entity"] if source["source_occurrence"] else None
        require(extras.get("cad_step_occurrence") == expected_occurrence, f"GLB 节点 {node_id} 的装配引用错误。")
        local = node_matrix(node)
        world = multiply(parent_world, local)
        for actual, field in ((local, "local_transform_mm"), (world, "world_transform_mm")):
            expected = multiply(multiply(SOURCE_TO_GLTF, translation_scale(source[field], 0.001)), GLTF_TO_SOURCE)
            require(all(close_values(a, b, 2e-7) for a, b in zip(actual, expected)), f"GLB 节点 {node_id} 的 {field} 错误。")
        row = {"glb_node_index": index, "glb_node_name": node["name"], "local_transform_m": local,
               "world_transform_m": world, "glb_mesh_index": node.get("mesh"), "glb_materials": []}
        mapping[node_id] = row
        mesh_id = source["mesh_id"]
        if mesh_id:
            mesh_index = node["mesh"]
            used_meshes.add(mesh_index)
            require(extras.get("cad_solid_id") == source["solid_id"] and
                    extras.get("cad_step_brep") == source["source_brep"]["step_entity"] and
                    extras.get("结构来源") == source.get("structure_origin"), f"GLB 节点 {node_id} 的实体映射错误。")
            if mesh_index not in decoded_meshes:
                decoded_meshes[mesh_index] = decode_mesh(doc, decode, mesh_index)
            if mesh_id not in expected_meshes:
                expected_meshes[mesh_id] = expected_triangles(intermediate[mesh_id])
            vertices, materials, rows = decoded_meshes[mesh_index]
            if materials != expected_meshes[mesh_id]:
                raise ValueError(f"GLB 节点 {node_id} 的逐材质三角形位置、绕序或数量与毫米中间数据不同。")
            actual_box = bounds(tuple(1000 * v for v in transform(GLTF_TO_SOURCE, transform(world, p))) for p in vertices)
            require(all(close_values(actual_box[k], source["mesh_world_bounds_mm"][k], 0.0003) for k in ("min", "max")),
                    f"GLB 节点 {node_id} 的逐实体位置与网格基准不一致。")
            row["bounds"] = bbox_comparison(actual_box, source["cad_world_bounds_mm"])
            row["glb_materials"] = rows
            used_materials.update(r["material_index"] for r in rows)
        else:
            require("mesh" not in node, f"GLB 层级节点 {node_id} 有意外网格。")
        for child in node.get("children", []):
            walk(child, node_id, world)

    for root in scene["nodes"]:
        walk(root, None, IDENTITY)
    require(len(seen) == len(doc["nodes"]) == len(by_id) and len(used_meshes) == len(doc["meshes"]) and
            len(used_materials) == len(doc["materials"]), "GLB 存在不可达节点、网格或材质。")
    leaves = [row for row in mapping.values() if row["glb_mesh_index"] is not None]
    actual = box_union(row["bounds"]["actual_mm"] for row in leaves)
    overall = bbox_comparison(actual, baseline or manifest["cad_bounds_mm"])
    passed = overall["status"] == "PASS" and all(row["bounds"]["status"] == "PASS" for row in leaves)
    geometry = [r for mesh_index in sorted(decoded_meshes) for r in decoded_meshes[mesh_index][2]]
    return {"status": "PASS" if passed else "FAIL", "bounds": overall, "nodes": mapping,
            "checks": {"glb_binary_and_accessors": "PASS", "hierarchy_and_source_ids": "PASS",
                       "triangles_and_materials": "PASS", "local_and_world_transforms": "PASS", "normal_direction": "PASS",
                       "per_solid_bounds": "PASS" if all(r["bounds"]["status"] == "PASS" for r in leaves) else "FAIL"},
            "metrics": {"nodes": len(doc["nodes"]), "mesh_nodes": len(leaves), "meshes": len(doc["meshes"]),
                        "materials": len(doc["materials"]), "buffer_views": len(doc["bufferViews"]), "accessors": len(doc["accessors"]),
                        "vertices": sum(r["vertices"] for r in geometry), "triangles": sum(r["triangles"] for r in geometry),
                        "file_bytes": path.stat().st_size},
            "semantic_sha256": stable_digest({"nodes": mapping, "meshes": manifest["mesh_inventory"]})}
