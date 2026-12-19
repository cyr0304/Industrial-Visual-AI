"""Blender, geometry-only. No render, upload, save or production side effect."""
import json,sys,math
from pathlib import Path
import bpy
from mathutils import Vector
src=Path(__file__).resolve().parents[1]/'src';sys.path.insert(0,str(src))
from render_scene import product_objects,setup,frame_pose
cmd=json.loads(Path(sys.argv[sys.argv.index('--')+1]).read_text('utf8'))
result=[]
for row in cmd['rows']:
    if row['blend']:bpy.ops.wm.open_mainfile(filepath=row['blend'],load_ui=False,use_scripts=False)
    manifest=json.loads(Path(row['manifest']).read_text('utf8'));plan=row['plan'];scene=bpy.context.scene
    if row['blend']:products=product_objects(scene,manifest)
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True);scene=bpy.context.scene
        bpy.ops.import_scene.gltf(filepath=row['glb'])
        products={n['id']:bpy.data.objects[n['glb_node_name']] for n in manifest['nodes'] if n.get('mesh_id')}
        if any(o.type!='MESH' for o in products.values()): raise ValueError("GLB geometry mismatched")
        cam=bpy.data.objects.new('audit_camera',bpy.data.cameras.new('audit_lens'));scene.collection.objects.link(cam);scene.camera=cam;scene.camera.data.type='ORTHO'
    bpy.context.view_layer.update();origins={k:o.matrix_world.copy() for k,o in products.items()}
    bb=manifest['cad_bounds_mm'];center=Vector([(a+b)*.0005 for a,b in zip(bb['min'],bb['max'])]);span=math.hypot(*bb['size'])*.001;setup(scene,1920,1080)
    cfg={'template':'unified','seconds':plan['seconds'],'showcase_plan':plan};count=cfg['seconds']*30;r=[]
    for p in (0,.095,.20,.25,.28,.4,.52,.67,.70,.73,.78,.82,.89,.94,1):
        i=1+round((count-1)*p);scene.frame_set(i);e=frame_pose(scene,cfg,products,origins,center,span,i);r.append({'i':i,**e})
    assert min(x['expansion'] for x in r)==0 and (max(x['expansion'] for x in r)>.90)==plan['explode']
    assert r[0]['detail_weight']==0 and r[-1]['detail_weight']==0 and max(x['detail_weight'] for x in r)>.95
    for x in r: assert x['detail_vertex'] <len(products[x['detail_mesh']].data.vertices)
    restore=max(abs(obj.matrix_world[u][v]-origins[k][u][v]) for k,obj in products.items() for u in range(4) for v in range(4))
    assert restore<1e-6
    result.append({'job':row['job'],'plan':plan,'native_actual_geometry_poses':r,'restore':restore,'rendered_frames':0})
Path(cmd['out']).write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf8')
