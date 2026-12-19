"""在任务副本中按稳定 CAD ID 布置产品镜头。由 Blender 后台执行。"""

import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector


def point_camera(camera, center, angle, elevation, distance, scale):
    direction = Vector((math.cos(angle) * math.cos(elevation),
                        math.sin(angle) * math.cos(elevation), math.sin(elevation)))
    camera.location = center + distance * direction
    camera.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    camera.data.ortho_scale = scale


def smooth(value):
    value = min(max(value, 0), 1)
    return value * value * (3 - 2 * value)


def product_objects(scene, manifest):
    objects = {}
    expected = {row["id"]: row for row in manifest["nodes"]}
    for obj in scene.objects:
        stable_id = obj.get("cad_node_id")
        if stable_id is None:
            continue
        if stable_id in objects or stable_id not in expected:
            raise ValueError("Blender 物体无法按稳定 CAD ID 唯一对应。")
        row = expected[stable_id]
        if (obj.get("cad_definition_id") != row["definition_id"] or
                obj.get("cad_solid_id") != row["solid_id"] or
                bool(row["mesh_id"]) != (obj.type == "MESH")):
            raise ValueError(f"定义或实体映射不符。{stable_id}")
        objects[stable_id] = obj
    if objects.keys() != expected.keys():
        raise ValueError("Blender 与场景清单的稳定 ID 不完整。")
    return {key: obj for key, obj in objects.items() if obj.type == "MESH"}


def setup(scene, width, height):
    scene.render.engine = "BLENDER_WORKBENCH"
    shade = scene.display.shading
    shade.light = "STUDIO"
    shade.studiolight_rotate_z = 0.25
    shade.color_type = "MATERIAL"
    shade.background_type = "WORLD"
    shade.show_shadows = True
    shade.show_cavity = True
    shade.cavity_type = "BOTH"
    shade.curvature_ridge_factor = 1.25
    shade.curvature_valley_factor = 0.85
    if scene.world is None:
        scene.world = bpy.data.worlds.new("产品展示背景")
    scene.world.color = (0.021, 0.034, 0.055)
    scene.display.render_aa = "8"
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = False
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.compression = 8
    scene.render.fps = 30
    scene.render.fps_base = 1
    scene.view_settings.view_transform = "Standard"
    scene.camera.data.shift_x = -0.115
    scene.camera.data.shift_y = 0.025


def explode_uploaded(products,origins,span,amount):
    # Imported compound solids may all share a Blender origin. Rank their actual
    # geometry centres; stable IDs break ties for concentric bodies.
    centers = {key: origins[key] @ (sum((Vector(p) for p in obj.bound_box), Vector()) / 8)
               for key, obj in products.items()}
    axes = sorted(range(3), key=lambda a: max(p[a] for p in centers.values())
                  - min(p[a] for p in centers.values()), reverse=True)
    keys = sorted(centers, key=lambda key: (*[centers[key][a] for a in axes], key))
    for i, key in enumerate(keys):
        delta = Vector((0, 0, 0))
        delta[axes[0]] = (i / max(1, len(keys) - 1) - .5) * span * 1.15 * amount
        transform = origins[key].copy()
        transform.translation += delta
        products[key].matrix_world = transform


_detail_cache={}
def observed_point(products,origins,center,span):
    # Choose an actual source mesh vertex in a visible upper quadrant. Persistent across frame chunks.
    cache_key=tuple(sorted((k,o.as_pointer()) for k,o in products.items()))
    if cache_key not in _detail_cache:
        # Bounded deterministic sample from actual mesh; no synthetic surface/interior.
        nearest=None;best=None
        for key in sorted(products):
            obj=products[key];verts=obj.data.vertices
            for i in range(0,len(verts),max(1,len(verts)//160)):
                pt=origins[key] @ verts[i].co; d=(pt-center)/max(span,1e-8)
                score=-abs(d.x-.16)-abs(d.z-.18)-.55*abs(d.y+.27)
                if best is None or score>best:best=score;nearest=(key,i)
        if nearest is None:raise ValueError("no mesh vertex available for detail")
        _detail_cache[cache_key]=nearest
    key,i=_detail_cache[cache_key];obj=products[key]
    return obj.matrix_world @ obj.data.vertices[i].co,key,i

def showcase_pose(products,origins,center,span,scene,progress,plan,viewer_offsets=None):
    # Unwrapped yaw: keeps a full revolution, without an endpoint jump.
    def ease(a,b):
        return smooth((progress-a)/(b-a))
    yaw=-54+12*ease(0,.095)+58*ease(.095,.169)-81*ease(.169,.25)+360*ease(.25,.52)+17*ease(.52,.67)-24*ease(.67,.77)+13*ease(.77,.91)+8*ease(.91,1)
    pitch=22+11*ease(.095,.169)-15*ease(.169,.25)+5*ease(.25,.52)+8*ease(.52,.67)-12*ease(.67,.77)+7*ease(.77,.91)
    amount=ease(.52,.67)*(1-ease(.77,.91))
    assembled=plan["explode"]
    if not assembled:
        yaw=-54+10*ease(0,.11)+58*ease(.11,.19)-81*ease(.19,.28)+360*ease(.28,.70)+10*ease(.70,.89)+8*ease(.89,1)
        pitch=22+15*ease(.11,.19)-16*ease(.19,.28)+5*ease(.28,.70)+6*ease(.70,.78)-8*ease(.89,1)
        amount=0
    if assembled and len(products)>1:
        if viewer_offsets is not None:
            if products.keys()!=viewer_offsets.keys():raise ValueError("viewer/blend stable IDs differ")
            # Apply parent first; child world matrices already contain inherited Viewer delta.
            def depth(o):
                count=0
                while o.parent is not None:o=o.parent;count+=1
                return count
            for key in sorted(products,key=lambda k:depth(products[k])):
                obj=products[key];pose=origins[key].copy();pose.translation+=amount*Vector(viewer_offsets[key]);obj.matrix_world=pose
                if obj.children:bpy.context.view_layer.update()
        elif all(o.get("iva_b2_authored_delta") is not None for o in products.values()):
            # Original B2 author authored each vector (Blender world axes); never infer hidden geometry.
            for key,obj in products.items():
                pose=origins[key].copy();pose.translation += amount*Vector(obj["iva_b2_authored_delta"]);obj.matrix_world=pose
        else:explode_uploaded(products,origins,span,amount)
    direction=math.radians(yaw)
    point_camera(scene.camera,center,direction,math.radians(pitch),span*4,span*2)
    scene.camera.data.shift_x=scene.camera.data.shift_y=0
    bpy.context.view_layer.update()
    rot=scene.camera.rotation_euler.to_quaternion(); inv=rot.inverted()
    corners=[inv @ (obj.matrix_world @ Vector(c)-center) for obj in products.values() for c in obj.bound_box]
    xs=[v.x for v in corners]; ys=[v.y for v in corners]
    w=max(xs)-min(xs);h=max(ys)-min(ys);aspect=scene.render.resolution_x/scene.render.resolution_y
    # Project *current* transformed corners, fit width or height as limiting constraint.
    focus=center+rot @ Vector(((max(xs)+min(xs))*.5,(max(ys)+min(ys))*.5,0))
    fill=.80+.035*ease(.095,.25)+.012*ease(.67,.72)-.022*ease(.77,.91)
    scale=max(w/.89,h*aspect/fill,span*.015)
    detail=(ease(.67,.705)*(1-ease(.75,.77))) if assembled else (ease(.70,.765)*(1-ease(.86,.94)))
    pt,key,vertex=observed_point(products,origins,center,span)
    if viewer_offsets is None:focus=focus.lerp(pt,detail*.70);scale*=1-.27*detail
    # A multi-solid geometric spread stays fully in frame even during detail/hold.
    err=0
    if viewer_offsets is not None:
        for key,obj in products.items():
            goal=origins[key].copy();goal.translation+=amount*Vector(viewer_offsets[key])
            err=max(err,max(abs(obj.matrix_world[i][j]-goal[i][j]) for i in range(4) for j in range(4)))
        if err>1e-6:raise ValueError("Viewer-to-Blender transform discrepancy")
    point_camera(scene.camera,focus,direction,math.radians(pitch),span*4,scale)
    return {"tier":plan["tier"],"detail_weight":detail,"detail_mesh":key,"detail_vertex":vertex,"yaw_degrees":yaw,"pitch_degrees":pitch,"expansion":amount,"projected_width":w/scale,"projected_height":h*aspect/scale,"pieces":len(products),"section_source":"authored_surface_only","viewer_max_matrix_error":err,"layout_sha256":plan.get("layout_sha256"),"path":"exact_viewer_geometric" if viewer_offsets is not None else "authored_b2_offsets" if all(o.get("iva_b2_authored_delta") is not None for o in products.values()) else "cad_centers_stable_id"}

def frame_pose(scene, config, products, origins, center, span, frame, engineering=None):
    count = config["seconds"] * 30
    progress = (frame - 1) / (count - 1)
    template = config["template"]
    elevation = math.radians(25)
    angle = math.radians(-56)
    scale = span * 1.64
    if template == "unified":
        layout=config.get("viewer_layout")
        offsets={r[0]:(r[5][0],-r[5][2],r[5][1]) for r in layout["rows"]} if layout is not None else None
        return showcase_pose(products,origins,center,span,scene,progress,config["showcase_plan"],offsets)
    if template == "showcase":
        shot = min(int(progress * 3), 2)
        phase = progress * 3 - shot
        angle += math.radians((0, 108, 38)[shot] + (24, 20, -21)[shot] * smooth(phase))
        elevation += math.radians((0, 13, -7)[shot])
        scale *= (1, 0.84, 1)[shot]
        if config["authorization_id"].startswith("本机上传-"):
            scale *= 1.35
    elif template == "turntable":
        angle += math.tau * (frame - 1) / count
    elif template == "exploded" and config["authorization_id"].startswith("本机上传-"):
        amount = smooth((progress - 0.12) / 0.30) * (1 - smooth((progress - 0.66) / 0.27))
        explode_uploaded(products,origins,span,amount)
        angle += math.radians(12 * amount)
    elif template == "exploded":
        amount = smooth((progress - 0.12) / 0.30) * (1 - smooth((progress - 0.66) / 0.27))
        levels = {key: round((original @ sum((Vector(v) for v in obj.bound_box), Vector()) / 8).z, 5)
                  for key, obj in products.items() for original in (origins[key],)}
        z_values = sorted(set(levels.values()))
        for key, obj in products.items():
            original = origins[key]
            delta = (original.translation - center) * 0.26
            delta.z = (z_values.index(levels[key]) - (len(z_values) - 1) / 2) * span * 0.36
            obj.matrix_world = original.copy()
            obj.matrix_world.translation = original.translation + delta * (1.05 * amount)
        scale *= 1 + 0.36 * amount
        angle += math.radians(12 * amount)
    elif template == "operation":
        motion = engineering["rows"][frame - 1]
        transform = Matrix(motion["rotation"])
        for key in engineering["moving"]:
            products[key].matrix_world = transform @ origins[key]
        # 后半段隐藏固定外壳以看清阀芯。字幕逐帧注明这一显示状态。
        for key in products.keys() - set(engineering["moving"]):
            products[key].hide_render = frame >= 226
        if frame >= 226:
            center = Vector((0, 0, 0.02))
            scale *= 0.68
        angle = math.radians(-64 + 10 * progress)
    elif template == "cutaway":
        angle = math.radians(-88 + 21 * smooth(progress))
        elevation = math.radians(14 + 7 * smooth(progress))
    point_camera(scene.camera, center, angle, elevation, span * 3, scale)
    if template in ("turntable", "exploded") and config["authorization_id"].startswith("本机上传-"):
        # Fit CAD bounds including shifted pieces; keep the subject centred.
        scene.camera.data.shift_x = scene.camera.data.shift_y = 0
        bpy.context.view_layer.update()
        inv = scene.camera.rotation_euler.to_quaternion().inverted()
        extents = [inv @ (obj.matrix_world @ Vector(p) - center) for obj in products.values()
                   for p in obj.bound_box]
        aspect = scene.render.resolution_x / scene.render.resolution_y
        scene.camera.data.ortho_scale = max(max(abs(p.x) / .44, abs(p.y) * aspect / .41)
                                            for p in extents) * 1.07


def apply_section(products, section):
    cap = bpy.data.materials.new("剖切面高亮")
    cap.diffuse_color = (0.75, 0.43, 0.16, 1)
    for key in section["removed"]:
        products[key].hide_render = True
    for key, data in section["meshes"].items():
        obj = products[key]
        inverse = obj.matrix_world.inverted()
        mesh = bpy.data.meshes.new("闭合剖面")
        mesh.from_pydata([inverse @ (Vector(v) * 0.001) for v in data["vertices_mm"]], [], data["triangles"])
        if mesh.validate():
            raise ValueError("剖面网格需要修复。")
        mesh.materials.append(obj.data.materials[0])
        mesh.materials.append(cap)
        caps = set(data["cap_triangles"])
        for polygon in mesh.polygons:
            if polygon.index in caps:
                polygon.material_index = 1
            else:
                polygon.use_smooth = True
        mesh.update()
        obj.data = mesh


def main():
    manifest_path, config_path, directory, width, height, *frames = sys.argv[sys.argv.index("--") + 1:]
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    engineering = None
    if config["template"] in ("operation", "cutaway"):
        engineering = json.loads(Path(config_path).with_name("engineering.json").read_text(encoding="utf-8"))
    frames = [int(frame) for frame in frames]
    scene = bpy.context.scene
    products = product_objects(scene, manifest)
    bpy.context.view_layer.update()
    origins = {key: obj.matrix_world.copy() for key, obj in products.items()}
    if config["template"] == "cutaway":
        apply_section(products, engineering["section"])
    box = manifest["cad_bounds_mm"]
    center = Vector([(a + b) * 0.0005 for a, b in zip(box["min"], box["max"])])
    span = math.hypot(*box["size"]) * 0.001
    if scene.camera is None or not products or span <= 0:
        raise ValueError("场景缺少相机或产品几何。")
    setup(scene, int(width), int(height))
    if config["template"]=="unified":
        scene.display.shading.studio_light="paint.sl"
        scene.display.shading.show_specular_highlight=True
        scene.display.shading.studiolight_rotate_z=.42
        scene.render.image_settings.compression=74
        scene.view_settings.exposure=.32
    output = Path(directory)
    poses = []
    for frame in frames:
        scene.frame_set(frame)
        evidence=frame_pose(scene, config, products, origins, center, span, frame, engineering)
        bpy.context.view_layer.update()
        row = {"frame": frame, "camera": [list(row) for row in scene.camera.matrix_world],
                      "ortho_scale": scene.camera.data.ortho_scale,
                      "restoration_error": max(abs(obj.matrix_world[row][col] - origins[key][row][col])
                          for key, obj in products.items() for row in range(4) for col in range(4))}
        if config["template"] == "operation":
            expected = Matrix(engineering["rows"][frame - 1]["rotation"])
            delta = max(abs(products[key].matrix_world[i][j] - (expected @ origins[key])[i][j])
                        for key in engineering["moving"] for i in range(4) for j in range(4))
            if delta > 1e-6:
                raise ValueError(f"运动实例矩阵与逐帧证据不一致。{delta}")
            row["motion_matrix_error"] = delta
        if evidence:row["shot"]=evidence
        poses.append(row)
        final = output / f"{frame:06d}.png"
        temp = final.with_suffix(".part.png")
        scene.render.filepath = str(temp)
        bpy.ops.render.render(write_still=True)
        temp.replace(final)
    (output / f"poses-{frames[0]:06d}.json").write_text(json.dumps(poses), encoding="utf-8")


if __name__ == "__main__":
    main()
