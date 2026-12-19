"""按 Phase 3-0 审计和独立 OCCT 转移验证源几何。"""

import io

from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_SOLID
from occt_reader import shape_items

from cad_reader import cad_bounds
from common import box_union, close_values, read_json, require


def matrix_close(left, right):
    return all(close_values(a, b, 1e-8) for a, b in zip(left, right, strict=True))


def box_close(left, right, tolerance=1e-5):
    return all(close_values(left[key], right[key], tolerance) for key in ("min", "max", "size"))


def independent_bounds(path, data, unit, *, solid_only=False):
    reader = STEPControl_Reader()
    require(reader.ReadStream(path.name, io.BytesIO(data)) == IFSelect_RetDone, "STEPControl 独立读取失败。")
    reader.SetSystemLengthUnit(unit)
    require(reader.TransferRoots() > 0, "STEPControl 独立转移失败。")
    shape = reader.OneShape()
    if not solid_only:
        return cad_bounds(shape)
    solids = shape_items(shape, TopAbs_SOLID)
    require(solids, "STEPControl found no solid for independent bounds verification")
    return box_union(cad_bounds(solid) for solid in solids)


def source_qa(path, data, manifest, audit, verification, meshes):
    checks = {}

    def check(key, condition, actual, expected):
        checks[key] = {"status": "PASS" if condition else "FAIL", "actual": actual, "expected": expected}

    mm = independent_bounds(path, data, 1)
    native_factor = manifest["units"]["source_length_to_mm"]
    native = independent_bounds(path, data, native_factor)
    native_in_mm = {key: [v * native_factor for v in values] for key, values in native.items()}
    overall = manifest.get("source_overall_bounds_mm", manifest["cad_bounds_mm"])
    if manifest.get("reference_geometry"):
        solid_mm = independent_bounds(path, data, 1, solid_only=True)
        solid_native = independent_bounds(path, data, native_factor, solid_only=True)
        actual_mm = {key: [v * native_factor for v in values] for key, values in solid_native.items()}
        check("Independent STEPControl solid-only bounds",
              box_close(solid_mm, actual_mm) and box_close(solid_mm, manifest["cad_bounds_mm"]),
              {"mm": solid_mm, "source_converted_to_mm": actual_mm}, manifest["cad_bounds_mm"])
    check("独立 STEPControl 单位转换", box_close(mm, native_in_mm) and box_close(mm, overall),
          {"目标毫米": mm, "目标源单位": native, "源单位乘换算系数后": native_in_mm, "换算系数": native_factor},
          {"XDE 毫米范围": overall, "绝对容差毫米": 1e-5})

    mesh_nodes = [node for node in manifest["nodes"] if node["mesh_id"]]
    volumes = []
    for node in mesh_nodes:
        mesh = meshes[node["mesh_id"]]
        actual = mesh["mesh_signed_volume_mm3"]
        expected = node["cad_solid_volume_mm3"]
        volumes.append({"solid_id": node["solid_id"], "cad_mm3": expected, "mesh_mm3": actual,
                        "relative_error": abs(actual - expected) / expected,
                        "zero_area_triangles_omitted": mesh["zero_area_triangles_omitted"],
                        "brep_faces_retained": len(mesh["faces"])})
    check("B-rep 面覆盖和有向体积", all(v["relative_error"] <= 0.02 and v["brep_faces_retained"] == n["cad_face_count"]
                                    for v, n in zip(volumes, mesh_nodes, strict=True)), volumes,
          {"volume_relative_error_limit": 0.02, "brep_faces": "每张源 B-rep 面均有非零面积三角形"})
    if audit is None:
        return checks
    require(verification is not None and verification["status"] == "PASS", "缺少 Phase 3-0 独立单位校验。")
    compare_roots = [g["bounds"] for g in audit["root_geometry"]]
    root_sizes = [g["bounds"] for g in manifest["cad_roots"]]
    check("Phase 3-0 归一化 CAD 基准",
          audit["sha256"] == verification["sha256"] == manifest["input_sha256"] and
          len(root_sizes) == len(compare_roots) and all(box_close(a, b) for a, b in zip(root_sizes, compare_roots)) and
          close_values(mm["size"], verification["independent_transfer_size_mm"], 1e-5) and
          manifest["units"]["source"] == audit["source_units"], root_sizes, compare_roots)

    source_nodes = {node["id"].removeprefix("xde:"): node for node in manifest["nodes"] if node["kind"] != "derived_solid"}

    def flatten(tree):
        for row in tree:
            yield row
            yield from flatten(row["children"])

    audit_nodes = {row["instance_path"]: row for row in flatten(audit["assembly_tree"])}
    matched = []
    for key in audit_nodes.keys() & source_nodes.keys():
        old, new = audit_nodes[key], source_nodes[key]
        old_occ, new_occ = old["source_occurrence"], new["source_occurrence"]
        if new["definition_id"] == old["definition_xde_label"] and (
            (old_occ is None and new_occ is None) or
            (old_occ is not None and new_occ is not None and old_occ["occt_entity_index"] == new_occ["occt_entity_index"])
        ) and all(matrix_close(new[f"{field}_transform_mm"], old[f"{field}_transform"]) for field in ("local", "world")):
            if old["kind"] == "shape":
                group = [new] if new["mesh_id"] else [n for n in mesh_nodes if n["parent_id"] == new["id"]]
                if not group or not box_close(box_union(n["cad_world_bounds_mm"] for n in group), old["located_bounds"]):
                    continue
            matched.append(key)
    check("源装配层级、引用、实例与世界位置", len(matched) == len(audit_nodes) == len(source_nodes) and
          manifest["step_occurrence_count"] == audit["step_assembly_usage_count"],
          {"matches": sorted(matched), "step_occurrences": manifest["step_occurrence_count"]},
          {"paths": sorted(audit_nodes), "step_occurrences": audit["step_assembly_usage_count"]})

    new_defs = {d["xde_label"]: d for d in manifest["definitions"] if d["kind"] != "装配定义"}
    old_defs = {d["xde_label"]: d for d in audit["shape_definitions"]}
    definition_counts_ok = new_defs.keys() == old_defs.keys() and all(
        len(new_defs[k]["solid_ids"]) == row["solid_count"] for k, row in old_defs.items()
    )
    solid_count = sum(g["solid_count"] for g in audit["root_geometry"])
    check("定义和 Solid 完整性", definition_counts_ok and len(mesh_nodes) == solid_count,
          {"definitions": {k: len(d["solid_ids"]) for k, d in new_defs.items()},
           "solid_ids": [n["solid_id"] for n in mesh_nodes]},
          {"definitions": {k: d["solid_count"] for k, d in old_defs.items()}, "solid_count": solid_count})
    check("Solid 源编号与原始 CAD 体积", len({(n["id"], n["solid_id"]) for n in mesh_nodes}) == solid_count and
          close_values(sorted(n["cad_solid_volume_mm3"] for n in mesh_nodes),
                       sorted(v for g in audit["root_geometry"] for v in g["individual_solid_volumes"]), 1e-4),
          [n["source_brep"]["step_entity"] for n in mesh_nodes], solid_count)

    observed_palette = set()
    colors_correct = True
    for node in mesh_nodes:
        expected = old_defs[node["definition_id"]]["xde_colors_linear_rgba"]
        color = expected.get("surface", expected.get("general"))
        faces = meshes[node["mesh_id"]]["faces"]
        for face in faces:
            style = face["style"]
            if color is None:
                colors_correct &= style["origin"] == "中性展示材质"
            else:
                colors_correct &= style["origin"] == "XDE 源颜色" and close_values(style["rgba_linear"], color, 1e-7)
                observed_palette.add(tuple(style["rgba_linear"]))
    check("源颜色与展示材质的来源", colors_correct and len(observed_palette) == audit["xde_color_table_count"],
          sorted(observed_palette), {"source_color_count": audit["xde_color_table_count"]})
    return checks


def official_references(audit_path, verification_path):
    audit, verification = read_json(audit_path), read_json(verification_path)
    require(audit["gate"] == verification["status"] == "PASS", "Phase 3-0 输入门禁不通过。")
    return ({r["input_id"]: r for r in audit["files"]}, {r["sha256"]: r for r in verification["files"]})
