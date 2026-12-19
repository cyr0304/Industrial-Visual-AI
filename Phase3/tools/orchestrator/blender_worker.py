"""拆分 Blender 场景保存与 GLB 导出，复用 R1 建模和重开检查。"""

import sys
import json
from pathlib import Path

import bpy

sys.dont_write_bytecode = True
mode, upstream, manifest_path, *arguments = sys.argv[sys.argv.index("--") + 1:]
sys.path.insert(0, upstream)
from blender_scene import build_mesh, presentation, reopen
from common import read_json, require, translation_scale
from mathutils import Matrix


def save_scene(manifest, mesh_data, blend_path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = manifest["display_title"]
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1
    scene.unit_settings.length_unit = "MILLIMETERS"
    model = bpy.data.collections.new("CAD 几何与层级")
    scene.collection.children.link(model)
    meshes, materials, objects = {}, {}, {}
    for node in manifest["nodes"]:
        mesh_id = node["mesh_id"]
        if mesh_id and mesh_id not in meshes:
            meshes[mesh_id] = build_mesh(node["blender_object"], mesh_data[mesh_id], materials)
        obj = bpy.data.objects.new(node["blender_object"], meshes.get(mesh_id))
        model.objects.link(obj)
        require(obj.name == node["blender_object"], "Blender 修改了预定对象名称。")
        obj.parent = objects.get(node["parent_id"])
        obj.matrix_basis = Matrix(translation_scale(node["local_transform_mm"], 0.001))
        if not mesh_id:
            obj.empty_display_type = "PLAIN_AXES"
            obj.empty_display_size = 0.01
        obj["cad_node_id"] = node["id"]
        obj["cad_kind"] = node["kind"]
        obj["cad_definition_id"] = node["definition_id"]
        if node["solid_id"]:
            obj["cad_solid_id"] = node["solid_id"]
            obj["cad_step_brep"] = node["source_brep"]["step_entity"]
        if node["source_occurrence"]:
            obj["cad_step_occurrence"] = node["source_occurrence"]["step_entity"]
        if node.get("structure_origin"):
            obj["结构来源"] = node["structure_origin"]
        objects[node["id"]] = obj
    scene["源文件 SHA-256"] = manifest["input_sha256"]
    scene["使用范围"] = manifest["distribution"]
    if manifest["source_discrepancy"]:
        scene["规格待核对"] = manifest["source_discrepancy"]
    presentation(scene, manifest)
    bpy.context.view_layer.update()
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path), compress=True)


manifest = read_json(Path(manifest_path))
if mode == "build":
    mesh_path, blend = map(Path, arguments)
    save_scene(manifest, read_json(mesh_path), blend)
    require(blend.is_file(), "Blender 没有保存场景。")
elif mode == "export":
    output, report = map(Path, arguments)
    reopen(manifest, report)
    bpy.ops.object.select_all(action="DESELECT")
    for obj in bpy.data.collections["CAD 几何与层级"].objects:
        obj.select_set(True)
    pose_evidence = {obj['cad_node_id']: {
        'parent': obj.parent.get('cad_node_id') if obj.parent else None,
        'local': [list(v) for v in obj.matrix_local],
        'basis': [list(v) for v in obj.matrix_basis],
        'world': [list(v) for v in obj.matrix_world],
        'parent_inverse': [list(v) for v in obj.matrix_parent_inverse],
    } for obj in bpy.data.collections['CAD 几何与层级'].objects}
    (report.parent / 'blender-poses.json').write_text(json.dumps({
        'input_sha256': manifest['input_sha256'], 'objects': pose_evidence}, allow_nan=False), encoding='utf-8')
    result = bpy.ops.export_scene.gltf(filepath=str(output), export_format="GLB", use_selection=True,
                                       export_yup=True, export_extras=True, export_normals=True,
                                       export_cameras=False, export_lights=False, export_animations=False,
                                       export_draco_mesh_compression_enable=False)
    require("FINISHED" in result and output.is_file(), "Blender GLB 导出失败。")
else:
    raise ValueError("Blender 阶段参数无效。")
