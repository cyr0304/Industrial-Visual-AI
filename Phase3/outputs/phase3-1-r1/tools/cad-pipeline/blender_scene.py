"""在 Blender 后台构建模型、导出 GLB，并从磁盘重开核验工程。"""

import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import close_values, read_json, require, translation_scale, write_json


def material_for(style, materials):
    key = (style["origin"], *style["rgba_linear"])
    if key not in materials:
        name = f"源颜色 {len(materials) + 1:02d}" if style["origin"] == "XDE 源颜色" else style["origin"]
        material = bpy.data.materials.new(name)
        material.use_nodes = True
        shader = next(node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
        rgba = style["rgba_linear"]
        shader.inputs["Base Color"].default_value = rgba
        shader.inputs["Alpha"].default_value = rgba[3]
        shader.inputs["Metallic"].default_value = 0
        shader.inputs["Roughness"].default_value = 0.48
        material.diffuse_color = rgba
        material.use_backface_culling = True
        materials[key] = material
    return materials[key]


def build_mesh(name, mesh_data, materials):
    mesh = bpy.data.meshes.new(f"{name} · 三角网格")
    mesh.from_pydata([tuple(v * 0.001 for v in p) for p in mesh_data["vertices_mm"]], [], mesh_data["triangles"])
    require(not mesh.validate(verbose=True), f"Blender 检测到网格 {name} 需要修复。")
    slots = {}
    for face in mesh_data["faces"]:
        material = material_for(face["style"], materials)
        if material.name not in slots:
            slots[material.name] = len(mesh.materials)
            mesh.materials.append(material)
        for i in range(face["start"], face["start"] + face["count"]):
            mesh.polygons[i].material_index = slots[material.name]
            mesh.polygons[i].use_smooth = True
    mesh.normals_split_custom_set_from_vertices(mesh_data["normals"])
    mesh.update()
    return mesh


def presentation(scene, manifest):
    collection = bpy.data.collections.new("预览相机与照明")
    scene.collection.children.link(collection)
    box = manifest["cad_bounds_mm"]
    center = Vector([(a + b) * 0.0005 for a, b in zip(box["min"], box["max"])])
    span = math.hypot(*box["size"]) * 0.001
    direction = Vector((1, -1, 1)).normalized()
    data = bpy.data.cameras.new("等轴测相机")
    data.type = "ORTHO"
    data.ortho_scale = span * 1.12
    data.clip_start = max(span * 0.0001, 1e-6)
    data.clip_end = max(span * 20, 1.0)
    camera = bpy.data.objects.new(data.name, data)
    collection.objects.link(camera)
    camera.location = center + direction * span * 2.4
    camera.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    scene.camera = camera
    for title, position, strength in (("主光", (0.7, -0.9, 1.4), 750),
                                      ("补光", (-1.1, -0.3, 0.7), 320),
                                      ("轮廓光", (0.4, 1.2, 1.0), 500)):
        lamp = bpy.data.lights.new(title, "AREA")
        lamp.energy = strength * span ** 2
        lamp.shape = "DISK"
        lamp.size = span * 0.7
        obj = bpy.data.objects.new(title, lamp)
        collection.objects.link(obj)
        obj.location = center + Vector(position) * span
        obj.rotation_euler = (center - obj.location).to_track_quat("-Z", "Y").to_euler()
    scene.render.resolution_x = 1280
    scene.render.resolution_y = 960
    scene.render.resolution_percentage = 100
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                space = area.spaces.active
                space.region_3d.view_rotation = camera.rotation_euler.to_quaternion()
                space.region_3d.view_distance = span * 1.5
                space.region_3d.view_location = center
                space.region_3d.view_perspective = "ORTHO"
                space.clip_start = data.clip_start
                space.shading.color_type = "MATERIAL"
                space.overlay.show_floor = False
                space.overlay.show_axis_x = False
                space.overlay.show_axis_y = False


def build(manifest, mesh_data, blend_path, glb_path):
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
    for obj in objects.values():
        obj.select_set(True)
    result = bpy.ops.export_scene.gltf(filepath=str(glb_path), export_format="GLB", use_selection=True,
                                       export_yup=True, export_extras=True, export_normals=True,
                                       export_cameras=False, export_lights=False, export_animations=False,
                                       export_draco_mesh_compression_enable=False)
    require("FINISHED" in result and glb_path.is_file(), "Blender GLB 导出失败。")


def reopen(manifest, result_path):
    scene = bpy.context.scene
    require(scene.unit_settings.system == "METRIC" and scene.unit_settings.scale_length == 1, "Blender 工程单位设置错误。")
    require(scene.camera is not None and sum(obj.type == "LIGHT" for obj in scene.objects) == 3, "预览相机或灯光缺失。")
    model = bpy.data.collections["CAD 几何与层级"]
    require(len(model.objects) == len(manifest["nodes"]), "Blender 中的 CAD 对象数量与清单不同。")
    results = []
    for node in manifest["nodes"]:
        obj = model.objects.get(node["blender_object"])
        require(obj is not None and obj.get("cad_node_id") == node["id"], "Blender 对象身份无法对应。")
        parent = obj.parent.get("cad_node_id") if obj.parent else None
        require(parent == node["parent_id"], f"{obj.name} 的 Blender 父级错误。")
        for actual, expected in zip(obj.matrix_world, translation_scale(node["world_transform_mm"], 0.001), strict=True):
            require(close_values(actual, expected, 2e-7), f"{obj.name} 的 Blender 世界变换错误。")
        if not node["mesh_id"]:
            require(obj.type == "EMPTY", f"{obj.name} 应为层级节点。")
            continue
        inventory = manifest["mesh_inventory"][node["mesh_id"]]
        require(obj.type == "MESH" and obj.get("cad_solid_id") == node["solid_id"], f"{obj.name} 的实体溯源错误。")
        require(len(obj.data.vertices) == inventory["vertices"] and len(obj.data.polygons) == inventory["triangles"],
                f"{obj.name} 的 Blender 网格数与中间件不同。")
        require(obj.data.has_custom_normals, f"{obj.name} 缺少曲面法线。")
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        require(obj.select_get() and len(bpy.context.selected_objects) == 1, f"{obj.name} 无法独立选择。")
        obj.hide_set(True)
        require(obj.hide_get(), f"{obj.name} 无法独立隐藏。")
        obj.hide_set(False)
        results.append({"id": node["id"], "blender_object": obj.name, "vertices": len(obj.data.vertices),
                        "triangles": len(obj.data.polygons), "independent_select_and_hide": "PASS"})
    write_json(result_path, {"status": "PASS", "blender_version": bpy.app.version_string,
                             "input_blend": bpy.data.filepath, "objects": results, "camera_and_lights": "PASS"})


if __name__ == "__main__":
    mode, manifest_file, *args = sys.argv[sys.argv.index("--") + 1:]
    manifest = read_json(Path(manifest_file))
    if mode == "build":
        data_path, blend, glb = map(Path, args)
        build(manifest, read_json(data_path), blend, glb)
    else:
        require(mode == "reopen" and len(args) == 1, "Blender 脚本参数无效。")
        reopen(manifest, Path(args[0]))
