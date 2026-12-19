"""读取经核验的 STEP 并生成 XDE 场景与毫米网格。"""

import io
import re
import sys

from OCP import __version__, collections
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.STEPConstruct import STEPConstruct, STEPConstruct_Tool
from OCP.StepBasic import StepBasic_Product
from OCP.StepRepr import StepRepr_NextAssemblyUsageOccurrence
from OCP.StepShape import (StepShape_GeometricCurveSet,
                           StepShape_GeometricallyBoundedWireframeShapeRepresentation,
                           StepShape_ManifoldSolidBrep)
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDF import TDF_Label
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_DocumentTool as Doc, XCAFDoc_ShapeTool as Shapes

from common import Blocked, PHASE, bounds, box_union, close_values, require, stable_digest, transform
sys.path.insert(0, str(PHASE / "cad-parser"))
from input_manager import inspect_file, sha256
from occt_reader import ascii_value, bounds as cad_bounds, entry, geometry, label_colors, label_name, matrix, shape_items
from mesher import tessellate

UNIT_MM = {
    "MILLIMETRE": 1.0, "MILLIMETER": 1.0, "MM": 1.0, "CENTIMETRE": 10.0, "CENTIMETER": 10.0,
    "CM": 10.0, "METRE": 1000.0, "METER": 1000.0, "M": 1000.0, "INCH": 25.4, "IN": 25.4,
    "FOOT": 304.8, "FEET": 304.8, "FT": 304.8, "MICROMETRE": 0.001, "MICROMETER": 0.001,
}
NEUTRAL = [0.24, 0.28, 0.33, 1.0]


def verified_input(record, registry_path):
    data = None
    for key in ("original_path", "working_copy"):
        path = (registry_path.parent / record[key]).resolve()
        try:
            data = path.read_bytes()
        except OSError as error:
            raise Blocked(f"无法读取登记的 STEP 路径 {path}。") from error
        actual = sha256(data)
        if actual != record["sha256"] or len(data) != record["size_bytes"]:
            raise Blocked(f"登记路径 {path} 的 SHA-256 或字节数不一致。实际 SHA-256 为 {actual}。")
    info = inspect_file(path, data)
    if info["external_reference_signals"]:
        raise Blocked(f"检测到外部 STEP 引用线索 {info['external_reference_signals']}。")
    return path, data, info


def physical_records(data, model):
    """核对物理声明顺序。只对类型匹配的实体附加文件中的 # 编号。"""
    pattern = rb"/\*.*?\*/|'(?:[^']|'')*'|#\s*(\d+)\s*=\s*([A-Z][A-Z_0-9]*|\()"
    found = [(int(match[1]), match[2].decode("ascii").upper()) for match in
             re.finditer(pattern, data, re.S | re.I) if match[1]]
    require(len(found) == model.NbEntities() and len({i for i, _ in found}) == len(found),
            "STEP 物理实体声明和 OCCT 模型索引无法完整对齐。")
    return found


def source_record(model, records, index, entity, types):
    number, token = records[index - 1]
    require(token in types and model.IdentLabel(entity) in (0, number),
            f"STEP 实体索引 {index} 的文件声明和 OCCT 类型无法对应。")
    return {"step_entity": f"#{number}", "occt_entity_index": index}


def color_style(label, default=None, instance_tool=None):
    colors = label_colors(label, instance_tool)
    for kind in ("surface", "general"):
        if kind in colors:
            return {"rgba_linear": colors[kind], "origin": "XDE 源颜色", "xde_label": entry(label), "channel": kind}
    return default


def extract(path, data, info, record, settings, names):
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    if reader.ReadStream(path.name, io.BytesIO(data)) != IFSelect_RetDone:
        raise ValueError("OCCT 无法读取 STEP 字节。")
    step = reader.ChangeReader()
    seq = [collections.Sequence_TCollection_AsciiString() for _ in range(3)]
    step.FileUnits(*seq)
    length, angle, solid_angle = [sorted({value.ToCString() for value in row}) for row in seq]
    factor = UNIT_MM.get(length[0].strip().upper()) if len(length) == 1 else None
    if factor is None:
        raise Blocked(f"暂不支持此 STEP 的长度单位 {length}。")
    step.SetSystemLengthUnit(1.0)
    doc = TDocStd_Document(TCollection_ExtendedString("XmlXCAF"))
    require(reader.Transfer(doc), "OCCT 无法将 STEP 转移到 XDE。")
    if reader.ExternFiles().Size():
        raise Blocked("XDE 发现外部文件，须先核对外部依赖。")
    shape_tool, color_tool = Doc.ShapeTool_s(doc.Main()), Doc.ColorTool_s(doc.Main())
    roots = collections.Sequence_TDF_Label()
    shape_tool.GetFreeShapes(roots)
    require(roots.Size() > 0, "XDE 没有根形体。")

    model = step.StepModel()
    records = physical_records(data, model)
    pmi_tokens = {token for _, token in records}
    products, occurrences, solid_sources = [], {}, []
    unresolved_occurrences, legacy_assembly = [], None
    transfer = STEPConstruct_Tool(step.WS())
    shape_map = reader.GetShapeLabelMap()
    process = step.WS().TransferReader().TransientProcess()
    pmi = None
    resolve_pmi_face = lambda _face: {}
    if pmi_tokens & {"DIMENSIONAL_SIZE", "PLUS_MINUS_TOLERANCE", "DATUM"}:
        from pmi_reader import extract_pmi, make_face_resolver, supply_cad_units
        pmi = extract_pmi(data)
        supply_cad_units(pmi, factor)
        resolve_pmi_face = make_face_resolver(pmi, model, records, process)
    reference_shapes, reference_geometry = [], []
    raw_entities = None
    for index in range(1, model.NbEntities() + 1):
        rep = model.Value(index)
        if not isinstance(rep, StepShape_GeometricallyBoundedWireframeShapeRepresentation):
            continue
        reference_rep = source_record(model, records, index, rep,
                                      {"GEOMETRICALLY_BOUNDED_WIREFRAME_SHAPE_REPRESENTATION"})
        # OCCT does not always preserve the file number on nested representation
        # handles. Resolve the curve set through the verified physical STEP IDs.
        from occurrence_provenance import records as entity_records
        if raw_entities is None:
            by_id = {number: k for k, (number, _) in enumerate(records, 1)}
            raw_entities = {number: args for number, _, args in entity_records(data)}
        rep_number = records[index - 1][0]
        item_list = re.fullmatch(rb"\s*''\s*,\s*\(([^()]*)\)\s*,\s*#\s*\d+\s*",
                                 raw_entities.get(rep_number, b""))
        if not item_list:
            continue
        for item_number in re.findall(rb"#\s*(\d+)", item_list[1]):
            item_index = by_id[int(item_number)]
            item = model.Value(item_index)
            if not isinstance(item, StepShape_GeometricCurveSet):
                continue
            source_item = source_record(model, records, item_index, item, {"GEOMETRIC_CURVE_SET"})
            shape = STEPConstruct.FindShape_s(process, item)
            if not shape.IsNull():
                reference_shapes.append((shape, reference_rep, source_item))

    for index in range(1, model.NbEntities() + 1):
        entity = model.Value(index)
        if isinstance(entity, StepBasic_Product):
            source = source_record(model, records, index, entity, {"PRODUCT"})
            products.append({**source, "id": ascii_value(entity.Id()), "name": ascii_value(entity.Name())})
        if isinstance(entity, StepRepr_NextAssemblyUsageOccurrence):
            source = source_record(model, records, index, entity, {"NEXT_ASSEMBLY_USAGE_OCCURRENCE"})
            label = reader.FindInstance_s(entity, shape_tool, transfer, shape_map)
            if label.IsNull() or entry(label) in occurrences:
                unresolved_occurrences.append(source["step_entity"])
            else:
                occurrences[entry(label)] = {**source, "id": ascii_value(entity.Id()), "name": ascii_value(entity.Name())}
        if isinstance(entity, StepShape_ManifoldSolidBrep):
            source = source_record(model, records, index, entity, {"MANIFOLD_SOLID_BREP", "BREP_WITH_VOIDS", "FACETED_BREP", "("})
            shape = STEPConstruct.FindShape_s(process, entity)
            if not shape.IsNull():
                solid_sources.append((shape, {**source, "name": ascii_value(entity.Name())}))

    if unresolved_occurrences:
        # Never mix bindings derived from two different encoding families.
        require(not occurrences, "Some native STEP assembly references could not be uniquely resolved")
        from legacy_step_mapping import prove
        legacy_assembly = prove(data, model, records, process, roots, factor)
        require(len(unresolved_occurrences)==legacy_assembly["source_occurrence_count"],
                "Not all native references are accounted for in the partial assembly report")

    nodes, definitions, meshes, cad_shapes = [], {}, {}, {}
    bounds_candidates = {}
    root_bounds = []
    default_style = {"rgba_linear": NEUTRAL, "origin": "中性展示材质", "xde_label": None, "channel": None}
    palette = collections.Sequence_TDF_Label()
    color_tool.GetColors(palette)
    shape_count = 0

    def visit(label, parent, parent_location, label_path=(), ancestry=(), inherited=default_style):
        nonlocal shape_count
        label_id = entry(label)
        label_path = (*label_path, label_id)
        path_id = "/".join(label_path)
        ref = Shapes.IsReference_s(label)
        definition = TDF_Label() if ref else label
        require(not ref or Shapes.GetReferredShape_s(label, definition), f"XDE 组件 {label_id} 的引用无法读取。")
        definition_id = entry(definition)
        require(definition_id not in ancestry, f"XDE 装配有循环引用 {definition_id}。")
        placed_shape = Shapes.GetShape_s(label)
        def_shape = Shapes.GetShape_s(definition)
        require(not placed_shape.IsNull() and not def_shape.IsNull(), f"XDE 节点 {label_id} 缺少形体。")
        local = placed_shape.Location()
        world = parent_location.Multiplied(local)
        base_shape = def_shape.Located(TopLoc_Location())
        assembly = Shapes.IsAssembly_s(definition)
        fallback = color_style(definition, inherited)
        style = color_style(label, fallback, color_tool) if ref else fallback
        original_name = label_name(definition)
        exact_products = [p for p in products if original_name and p["name"] == original_name]
        solids = [] if assembly else shape_items(base_shape, TopAbs_SOLID)
        is_compound = not assembly and base_shape.ShapeType().name == "TopAbs_COMPOUND"
        single = not assembly and not is_compound and len(solids) == 1
        definitions.setdefault(definition_id, {
            "xde_label": definition_id, "source_name": original_name, "source_product_exact_name_match":
                exact_products[0] if len(exact_products) == 1 else None,
            "kind": "装配定义" if assembly else "复合形体定义" if is_compound else "零件定义",
            "xde_colors_linear_rgba": label_colors(definition),
        })
        if not assembly:
            shape_count += 1
        kind = "assembly" if assembly else "source_solid" if single else "compound"
        title = names.get(original_name, ("根装配" if not parent else "子装配") if assembly else
                          f"组件 {shape_count:02d}" if single else "源复合形体")
        if not parent:
            title = f"{record.get('provenance', {}).get('preview_title', '本地 STEP')} · {title}"
        node = {"id": f"xde:{path_id}", "parent_id": parent, "kind": kind, "display_name": title,
                "blender_object": f"{title}〔{len(nodes) + 1:02d}〕", "xde_label": label_id,
                "definition_id": definition_id, "source_label_name": label_name(label),
                "source_occurrence": occurrences.get(label_id), "is_reference": ref,
                "local_transform_mm": matrix(local), "world_transform_mm": matrix(world),
                "xde_reference_transform_mm": matrix(Shapes.GetLocation_s(label)) if ref else None,
                "mesh_id": None, "solid_id": None}
        if legacy_assembly and label_id in legacy_assembly["placements"]:
            node["source_mapped_placement"] = legacy_assembly["placements"][label_id]
        nodes.append(node)
        if assembly:
            children = collections.Sequence_TDF_Label()
            require(Shapes.GetComponents_s(definition, children) and children.Size(), f"装配 {label_id} 缺少组件。")
            for child in children:
                visit(child, node["id"], world, label_path, (*ancestry, definition_id), style)
            return

        if not solids:
            references = [(rep, item) for candidate, rep, item in reference_shapes
                          if base_shape.IsSame(candidate.Located(TopLoc_Location()))]
            if (references and not shape_items(base_shape, TopAbs_FACE)
                    and not shape_items(base_shape, TopAbs_SHELL) and shape_items(base_shape, TopAbs_EDGE)):
                require(base_shape.IsPartner(placed_shape), "Reference wireframe differs from its STEP definition")
                definitions[definition_id]["solid_ids"] = []
                definitions[definition_id]["kind"] = "reference_wireframe"
                node["kind"] = "reference_wireframe"
                reference_geometry.append({
                    "node_id": node["id"], "world_transform_mm": node["world_transform_mm"],
                    "geometry_type": "reference_wireframe", "mesh_status": "SOURCE_METADATA_ONLY",
                    "sources": [{"representation": rep, "curve_set": item} for rep, item in references],
                    "edge_count": len(shape_items(base_shape, TopAbs_EDGE)),
                    "bounds_mm": cad_bounds(base_shape.Moved(world)),
                })
                return
            raise Blocked(f"XDE 形体 {label_id} 没有闭合实体。当前管线仅处理可追溯的 Solid。")
        if reference_shapes and not single:
            # This compatibility case covers a separate, proven reference leaf,
            # not stray geometry inside a mixed solid/curve definition.
            solid_edges = [e for solid in solids for e in shape_items(solid, TopAbs_EDGE)]
            require(all(any(e.IsSame(owned) for owned in solid_edges)
                        for e in shape_items(base_shape, TopAbs_EDGE)),
                    f"Mixed STEP definition {definition_id} has unverified edges outside its solids")
        all_faces = shape_items(base_shape, TopAbs_FACE)
        solid_faces = [face for solid in solids for face in shape_items(solid, TopAbs_FACE)]
        require(all(any(face.IsSame(candidate) for candidate in solid_faces) for face in all_faces),
                f"XDE 形体 {label_id} 含不属于 Solid 的面，未作丢弃。")
        require(base_shape.IsPartner(placed_shape), f"引用 {label_id} 的实际形体与定义不同。")
        parent_node = node
        definition_solids = []
        for i, solid in enumerate(solids, 1):
            cad_shape = cad_shapes.get((definition_id, i))
            if cad_shape is None:
                cad_shape = geometry(solid)
                cad_shapes[(definition_id, i)] = cad_shape
            require(cad_shape["valid_brep"] and cad_shape["solid_count"] == 1 and
                    cad_shape["closed_shell_count"] == cad_shape["shell_count"] and
                    cad_shape["individual_solid_volumes"][0] > 0, f"定义 {definition_id} 的实体 {i} 无效。")
            source_matches = [s for shape, s in solid_sources if solid.IsPartner(shape)]
            require(len(source_matches) == 1, f"定义 {definition_id} 的实体 {i} 无法唯一追溯到源 B-rep。")
            source = source_matches[0]
            solid_id = f"{record['input_id']}:{source['step_entity']}"
            definition_solids.append(solid_id)
            if not single:
                node = {"id": f"{parent_node['id']}/solid:{i:02d}", "parent_id": parent_node["id"],
                        "kind": "derived_solid", "display_name": f"几何实体 {i:02d}",
                        "blender_object": f"几何实体 {i:02d}〔{len(nodes) + 1:02d}〕", "xde_label": label_id,
                        "definition_id": definition_id, "source_label_name": label_name(label),
                        "source_occurrence": None, "is_reference": False,
                        "local_transform_mm": matrix(TopLoc_Location()), "world_transform_mm": matrix(world),
                        "xde_reference_transform_mm": None, "structure_origin": "转换器派生结构"}
                nodes.append(node)
            node.update(solid_id=solid_id, source_brep=source, solid_index_in_definition=i,
                        cad_world_bounds_mm=cad_bounds(solid.Moved(world)),
                        cad_solid_volume_mm3=cad_shape["individual_solid_volumes"][0],
                        cad_face_count=cad_shape["face_count"])

            def face_style(face):
                sublabel = TDF_Label()
                original_face = face.Moved(def_shape.Location())
                if shape_tool.FindSubShape(definition, original_face, sublabel):
                    return {"style": color_style(sublabel, style), "face_xde_label": entry(sublabel), **resolve_pmi_face(face)}
                return {"style": style, "face_xde_label": None, **resolve_pmi_face(face)}

            mesh_id = f"{definition_id}/{i:02d}/{stable_digest(style)[:12]}"
            if mesh_id not in meshes:
                meshes[mesh_id] = tessellate(solid, settings, face_style)
            node["mesh_id"] = mesh_id
            mesh = meshes[mesh_id]
            node["mesh_world_bounds_mm"] = bounds(transform(node["world_transform_mm"], v) for v in mesh["vertices_mm"])
            if not record["reference_baseline"]:
                from common import bbox_comparison
                if bbox_comparison(node["mesh_world_bounds_mm"], node["cad_world_bounds_mm"])["status"] != "PASS":
                    # This gates effort only. The source certificate below does
                    # not consume mesh positions, tolerances or target bounds.
                    bounds_candidates[node["id"]] = solid.Moved(world)
        definitions[definition_id]["solid_ids"] = definition_solids

    for root in roots:
        shape = Shapes.GetShape_s(root)
        require(not shape.IsNull(), "XDE 根形体为空。")
        cad_root = geometry(shape)
        require(cad_root["valid_brep"] and cad_root["solid_count"] > 0, "XDE 根形体无有效实体。")
        root_bounds.append({"xde_label": entry(root), **cad_root})
        visit(root, None, TopLoc_Location())
    leaves = [node for node in nodes if node["mesh_id"]]
    if legacy_assembly:
        require(len(leaves)==legacy_assembly["world_solid_count"] and
                {node["xde_label"] for node in nodes if node.get("source_mapped_placement")} ==
                set(legacy_assembly["placements"]),
                "Verified legacy assembly placements are missing from the output geometry")
    require(len(leaves) == sum(g["solid_count"] for g in root_bounds), "输出实体数与 XDE 根形体不同。")
    require({node["xde_label"] for node in nodes if node["source_occurrence"]} == set(occurrences),
            "存在未放入场景的 STEP 装配引用。")
    overall_box = box_union(row["bounds"] for row in root_bounds)
    expanded_box = box_union(node["cad_world_bounds_mm"] for node in leaves)
    cad_box = overall_box
    if reference_geometry:
        cad_box = box_union(cad_bounds(solid) for shape_label in roots
                            for solid in shape_items(Shapes.GetShape_s(shape_label), TopAbs_SOLID))
        covered_box = box_union([cad_box, *(row["bounds_mm"] for row in reference_geometry)])
        require(all(close_values(overall_box[key], covered_box[key], 1e-5) for key in ("min", "max")),
                "STEP root includes geometry not accounted for by solids and reference wireframes")
    require(all(close_values(cad_box[key], expanded_box[key], 1e-5) for key in ("min", "max")),
            "逐实体的 CAD 世界范围与 XDE 根范围不同。")
    manifest = {
        "schema_version": 1, "input_id": record["input_id"], "input_sha256": record["sha256"],
        "source_file": str(path), "source_file_name": record["file_name"], "source_header": info["header"],
        "display_title": record.get("provenance", {}).get("preview_title", "本地 STEP"),
        "license_status": record.get("license_status", "UNKNOWN"),
        "source_discrepancy": record.get("provenance", {}).get("source_discrepancy"),
        "distribution": "限本地内部技术验证" if record.get("license_status") == "UNKNOWN" else "按源许可记录使用",
        "units": {"source": {"length": length, "angle": angle, "solid_angle": solid_angle},
                  "source_length_to_mm": factor, "occt_transfer_target_mm": step.SystemLengthUnit(),
                  "intermediate": "mm", "blender": "m", "glb": "m", "mm_to_m": 0.001},
        "coordinates": {"source": "原 STEP 右手 XYZ，保留原点与轴向",
                        "blender": "沿用 STEP XYZ，将长度写为米",
                        "glb": "右手 Y 向上，(X, Y, Z) → (X, Z, -Y)",
                        "local_transform_convention": "行存矩阵乘列向量，世界矩阵 = 父世界矩阵 × 局部矩阵"},
        "backend": {"occt_binding": __version__}, "tessellation": settings,
        "cad_bounds_mm": cad_box, "cad_roots": root_bounds, "xde_color_table_count": palette.Size(),
        "step_occurrence_count": len(occurrences), "definitions": list(definitions.values()), "nodes": nodes,
    }
    if legacy_assembly:
        manifest["legacy_assembly_compatibility"] = legacy_assembly
    if reference_geometry:
        manifest["source_overall_bounds_mm"] = overall_box
        manifest["reference_geometry"] = reference_geometry
    # Keep the independent aggregate B-rep checks above conservative; change
    # only the per-solid reference whose bounds admit a source-only proof.
    if bounds_candidates:
        from revolution_bounds import tighten_closed_solid_bounds
        for node in leaves:
            if node["id"] not in bounds_candidates:
                continue
            box = node["cad_world_bounds_mm"]
            low, high = tighten_closed_solid_bounds(bounds_candidates[node["id"]], box["min"], box["max"])
            if list(low) != box["min"] or list(high) != box["max"]:
                node["cad_world_bounds_conservative_mm"] = box
                node["cad_world_bounds_mm"] = {"min": list(low), "max": list(high),
                                               "size": [hi - lo for lo, hi in zip(low, high, strict=True)]}
                node["cad_world_bounds_basis"] = "certified_trimmed_analytic_revolution"
    if pmi and pmi["annotations"]:
        from pmi_reader import bind_scene_pmi
        bind_scene_pmi(pmi, nodes, meshes)
        manifest["engineering_pmi"] = pmi
    manifest["mesh_inventory"] = {
        key: {"vertices": len(mesh["vertices_mm"]), "triangles": len(mesh["triangles"]), "brep_faces": len(mesh["faces"]),
              "signed_volume_mm3": mesh["mesh_signed_volume_mm3"],
              "zero_area_triangles_omitted": mesh["zero_area_triangles_omitted"],
              "opposing_normal_triangles": mesh["opposing_normal_triangles"],
              "face_styles": mesh["faces"], "content_sha256": stable_digest(mesh)}
        for key, mesh in meshes.items()
    }
    return manifest, meshes
