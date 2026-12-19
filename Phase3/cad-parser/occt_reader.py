"""通过 OCCT/XDE 读取 STEP 形体、装配、属性及源记录。"""

import hashlib
import io
import math
from collections import Counter
from time import perf_counter

from bbox_guard import InvalidBounds, SourceIssueHints, checked_box

from OCP import __version__, collections
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.Quantity import Quantity_ColorRGBA
from OCP.StepBasic import StepBasic_Product
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.STEPConstruct import STEPConstruct_Tool
from OCP.StepRepr import StepRepr_NextAssemblyUsageOccurrence
from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name, TDataStd_TreeNode
from OCP.TDF import TDF_AttributeIterator, TDF_Label, TDF_Tool
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import (
    XCAFDoc, XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_ColorCurv,
    XCAFDoc_ColorTool, XCAFDoc_DocumentTool, XCAFDoc_Material,
    XCAFDoc_ShapeTool as Shapes,
)


def shape_items(shape, kind):
    items = collections.IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher()
    TopExp.MapShapes_s(shape, kind, items)
    return list(items)


def bounds(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return checked_box(box)


def geometry(shape, read_bounds=bounds):
    solids = shape_items(shape, TopAbs_SOLID)
    shells = shape_items(shape, TopAbs_SHELL)
    faces = shape_items(shape, TopAbs_FACE)
    valid = BRepCheck_Analyzer(shape).IsValid()
    volumes = []
    if valid:
        for solid in solids:
            properties = GProp_GProps()
            BRepGProp.VolumeProperties_s(solid, properties, 1e-7, True, False)
            volumes.append(properties.Mass())
    return {
        "shape_type": shape.ShapeType().name.removeprefix("TopAbs_"),
        "valid_brep": valid,
        "solid_count": len(solids),
        "shell_count": len(shells),
        "face_count": len(faces),
        "closed_shell_count": sum(shell.Closed() for shell in shells),
        "bounds": read_bounds(shape) if faces else None,
        "individual_solid_volumes": volumes,
    }


def entry(label):
    value = TCollection_AsciiString()
    TDF_Tool.Entry_s(label, value)
    return value.ToCString()


def attribute_for(label, identifier):
    iterator = TDF_AttributeIterator(label)
    while iterator.More():
        attribute = iterator.Value()
        if attribute.ID().IsSame(identifier):
            return attribute
        iterator.Next()
    return None


def label_name(label):
    name = attribute_for(label, TDataStd_Name.GetID_s())
    return name.Get().ToExtString() if name else None


def label_colors(label, instance_tool=None):
    result = {}
    for key, kind in (("surface", XCAFDoc_ColorSurf), ("general", XCAFDoc_ColorGen), ("curve", XCAFDoc_ColorCurv)):
        rgba = Quantity_ColorRGBA()
        found = XCAFDoc_ColorTool.GetColor_s(label, kind, rgba)
        if instance_tool is not None and not found:
            found = instance_tool.GetInstanceColor(Shapes.GetShape_s(label), kind, rgba)
        if found:
            rgb = rgba.GetRGB()
            result[key] = [rgb.Red(), rgb.Green(), rgb.Blue(), rgba.Alpha()]
    return result


def material(label):
    reference = attribute_for(label, XCAFDoc.MaterialRefGUID_s())
    if not isinstance(reference, TDataStd_TreeNode) or not reference.HasFather():
        return None
    attribute = attribute_for(reference.Father().Label(), XCAFDoc_Material.GetID_s())
    if isinstance(attribute, XCAFDoc_Material):
        name = attribute.GetName()
        return {"source_name": name.ToCString() if name else None, "source": "XDE"}
    return None


def matrix(location):
    transform = location.Transformation()
    return [[transform.Value(row, col) for col in range(1, 5)] for row in range(1, 4)] + [[0, 0, 0, 1]]


def ascii_value(value):
    return value.ToCString() if value else None


def inspect(path, reference_signals):
    if reference_signals:
        raise ValueError("检测到外部引用线索，需先核对关联文件再做 XDE 几何转移。")
    start = perf_counter()
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    reader.SetMatMode(True)
    reader.SetPropsMode(True)
    reader.SetMetaMode(True)
    reader.SetProductMetaMode(True)
    source_bytes = path.read_bytes()
    if reader.ReadStream(path.name, io.BytesIO(source_bytes)) != IFSelect_RetDone:
        raise ValueError("OCCT 无法读取 STEP。")
    source_digest = hashlib.sha256(source_bytes).digest()
    del source_bytes
    step = reader.ChangeReader()
    model = step.StepModel()
    sequences = [collections.Sequence_TCollection_AsciiString() for _ in range(3)]
    step.FileUnits(*sequences)
    length, angle, solid_angle = [sorted({value.ToCString() for value in seq}) for seq in sequences]
    known_unit = len(length) == 1 and length[0].strip().upper() in {
        "MILLIMETRE", "MILLIMETER", "MM", "CENTIMETRE", "CENTIMETER", "CM",
        "METRE", "METER", "M", "INCH", "IN", "FOOT", "FEET", "FT",
        "MICROMETRE", "MICROMETER",
    }
    step.SetSystemLengthUnit(1.0)
    read_seconds = perf_counter() - start
    start = perf_counter()
    document = TDocStd_Document(TCollection_ExtendedString("XmlXCAF"))
    if not reader.Transfer(document):
        raise ValueError("OCCT 无法将 STEP 转移到 XDE 文档。")
    transfer_seconds = perf_counter() - start
    start = perf_counter()
    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    color_tool = XCAFDoc_DocumentTool.ColorTool_s(document.Main())
    roots = collections.Sequence_TDF_Label()
    shape_tool.GetFreeShapes(roots)
    if not roots.Size():
        raise ValueError("XDE 文档中没有可读取的根形体。")

    types = Counter()
    products = []
    occurrences = {}
    transfer_tool = STEPConstruct_Tool(step.WS())
    shape_map = reader.GetShapeLabelMap()
    for index in range(1, model.NbEntities() + 1):
        entity = model.Value(index)
        types[entity.DynamicType().Name()] += 1
        if isinstance(entity, StepBasic_Product):
            products.append({"occt_entity_index": index, "id": ascii_value(entity.Id()), "name": ascii_value(entity.Name())})
        if isinstance(entity, StepRepr_NextAssemblyUsageOccurrence):
            label = reader.FindInstance_s(entity, shape_tool, transfer_tool, shape_map)
            if not label.IsNull():
                occurrences[entry(label)] = {
                    "occt_entity_index": index,
                    "occurrence_id": ascii_value(entity.Id()),
                    "occurrence_name": ascii_value(entity.Name()),
                }

    root_shapes = []
    definitions = {}
    assembly_labels = set()
    instance_count = 0
    mapped_occurrence_labels = set()
    preview_shapes = []
    issues = []
    source_hints = SourceIssueHints(path, source_digest, model, step)
    unsupported_shells = {}

    def issue(code, context, **details):
        details.update(context)
        occ = occurrences.get(context.get("xde_label"))
        if context["scope"] == "instance" and occ:
            details["source_occurrence_step"] = source_hints.physical(
                occ["occt_entity_index"], "NEXT_ASSEMBLY_USAGE_OCCURRENCE"
            )
            details["occurrence_id"] = occ["occurrence_id"]
        issues.append({"code": code, **details})

    def audit_bounds(shape, context):
        try:
            return bounds(shape)
        except InvalidBounds as error:
            issue("INVALID_BOUNDS", context, reason=str(error))
            return None

    def visit(label, parent_location, ancestors=(), path=(), display_colors=None):
        nonlocal instance_count
        label_id = entry(label)
        definition = label
        is_reference = Shapes.IsReference_s(label)
        if is_reference:
            definition = TDF_Label()
            if not Shapes.GetReferredShape_s(label, definition):
                raise ValueError(f"XDE 组件 {label_id} 的定义无法解析。")
        definition_id = entry(definition)
        if definition_id in ancestors:
            raise ValueError(f"XDE 装配中存在循环引用 {definition_id}。")
        source_label_name = label_name(label)
        label_matches = [p for p in products if p["name"] and p["name"] == label_name(definition)]
        local = Shapes.GetLocation_s(label)
        world = parent_location.Multiplied(local)
        path = (*path, label_id)
        colors = label_colors(label, color_tool if is_reference else None)
        definition_colors = label_colors(definition)
        effective_colors = colors or definition_colors or display_colors or {}
        node = {
            "instance_path": "/".join(path),
            "xde_label": label_id,
            "definition_xde_label": definition_id,
            "xde_label_name": source_label_name,
            "source_occurrence": occurrences.get(label_id),
            "local_transform": matrix(local),
            "world_transform": matrix(world),
            "xde_colors_linear_rgba": colors,
            "children": [],
        }
        if label_id in occurrences:
            mapped_occurrence_labels.add(label_id)
        if is_reference:
            instance_count += 1
        if Shapes.IsAssembly_s(definition):
            assembly_labels.add(definition_id)
            node["kind"] = "assembly"
            children = collections.Sequence_TDF_Label()
            Shapes.GetComponents_s(definition, children)
            node["children"] = [
                visit(child, world, (*ancestors, definition_id), path, effective_colors)
                for child in children
            ]
        else:
            node["kind"] = "shape"
            local_shape = Shapes.GetShape_s(definition)
            if local_shape.IsNull():
                raise ValueError(f"XDE 定义 {definition_id} 缺少形体。")
            definition_context = {
                "scope": "definition", "xde_label": definition_id,
                "definition_name": label_name(definition),
            }
            if definition_id not in definitions:
                definitions[definition_id] = {
                    "xde_label": definition_id,
                    "xde_label_name": label_name(definition),
                    "source_product_exact_name_match": label_matches[0] if len(label_matches) == 1 else None,
                    "xde_colors_linear_rgba": definition_colors,
                    "xde_material": material(definition),
                    **geometry(local_shape, lambda s: audit_bounds(s, definition_context)),
                }
                # Distinguish unsupported free shell geometry from a valid solid's
                # own boundaries. Never sew/close a shell or estimate a missing box.
                open_shells = [s for s in shape_items(local_shape, TopAbs_SHELL) if not s.Closed()]
                if open_shells:
                    owned = [s for solid in shape_items(local_shape, TopAbs_SOLID)
                             for s in shape_items(solid, TopAbs_SHELL)]
                    free = [s for s in open_shells if not any(s.IsSame(o) for o in owned)]
                    if free:
                        unsupported_shells[definition_id] = {
                            "open_shell_count": len(free),
                            "source_open_shells": source_hints.source_shells(free),
                        }
            # 参考件由组件位置放置，普通根形体保留其原有位置。
            preview_shape = Shapes.GetShape_s(label).Moved(parent_location)
            instance_context = {
                "scope": "instance", "instance_path": node["instance_path"],
                "xde_label": label_id, "definition_xde_label": definition_id,
                "definition_name": definition_context["definition_name"],
            }
            if definition_id in unsupported_shells:
                code = ("UNSUPPORTED_MIXED_SHELL" if definitions[definition_id]["solid_count"] else "UNSUPPORTED_OPEN_SHELL")
                issue(code, instance_context, **unsupported_shells[definition_id])
            node["located_bounds"] = (audit_bounds(preview_shape, instance_context)
                                      if shape_items(preview_shape, TopAbs_FACE) else None)
            preview_shapes.append((preview_shape, effective_colors))
        return node

    tree = []
    root_geometry = []
    for label in roots:
        shape = Shapes.GetShape_s(label)
        if shape.IsNull():
            raise ValueError(f"XDE 根 {entry(label)} 缺少形体。")
        root_shapes.append(shape)
        root_context = {"scope": "root", "xde_label": entry(label)}
        root_geometry.append({"xde_label": entry(label), **geometry(shape, lambda s: audit_bounds(s, root_context))})
        tree.append(visit(label, TopLoc_Location()))
    palette = collections.Sequence_TDF_Label()
    color_tool.GetColors(palette)
    materials = collections.Sequence_TDF_Label()
    XCAFDoc_DocumentTool.MaterialTool_s(document.Main()).GetMaterialLabels(materials)
    assembly_seconds = perf_counter() - start
    external_count = reader.ExternFiles().Size()
    source_occurrence_count = types["StepRepr_NextAssemblyUsageOccurrence"]
    valid = all(row["valid_brep"] and row["face_count"] for row in root_geometry)
    valid = bool(valid and all(
        row["valid_brep"] and all(math.isfinite(v) and v > 0 for v in row["individual_solid_volumes"])
        for row in definitions.values()
    ))
    result = {
        "backend": {"name": "OCCT/XDE via OCP", "binding_version": __version__},
        "source_units": {"length": length, "angle": angle, "solid_angle": solid_angle},
        "source_unit_status": "PASS" if known_unit else "BLOCKED",
        "transfer_coordinate_unit": "mm" if known_unit else "UNKNOWN",
        "occt_transfer_length_scale_mm_per_unit": step.SystemLengthUnit(),
        "step_entity_count": model.NbEntities(),
        "step_entity_types": dict(sorted(types.items())),
        "step_products": products,
        "step_assembly_usage_count": source_occurrence_count,
        "step_usage_labels_mapped": len(mapped_occurrence_labels),
        "external_files_loaded": external_count,
        "xde_root_count": len(tree),
        "xde_assembly_definition_count": len(assembly_labels),
        "xde_component_occurrence_count": instance_count,
        "xde_color_table_count": palette.Size(),
        "xde_material_table_count": materials.Size(),
        "root_geometry": root_geometry,
        "shape_definitions": list(definitions.values()),
        "assembly_tree": tree,
        "geometry_issues": issues,
        "geometry_status": "PASS" if valid and not external_count and not issues else "FAIL",
        "assembly_status": (
            "PARTIAL" if source_occurrence_count != len(mapped_occurrence_labels)
            else "PASS" if assembly_labels and instance_count
            else "NOT_APPLICABLE"
        ),
        "seconds": {
            "read_and_units": read_seconds,
            "xde_transfer": transfer_seconds,
            "topology_and_assembly": assembly_seconds,
        },
    }
    return result, root_shapes, preview_shapes
