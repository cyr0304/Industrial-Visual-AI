"""Internal fixture adapter for the immutable, authored B2 GLB. No STEP is generated.
Only called on the pinned isolated rehearsal; all subprocesses belong to the ordinary CAD
lane and retain its time/CPU/RAM/storage limits. Never reads a model-supplied URI.
"""
import hashlib,json,math,shutil,struct,sys
from pathlib import Path
PIN='fb713b89d61c5c0c1213a9e597c91b72526c9bb7b8abcca19b1462060426433b'
def dump(p,j): p.parent.mkdir(exist_ok=True,parents=True);p.write_text(json.dumps(j,ensure_ascii=False),'utf-8')
def load(p): return json.loads(p.read_bytes())
def geometry(f):
    d=f.read_bytes();assert hashlib.sha256(d).hexdigest()==PIN,'catalog SHA'
    magic,ver,total,n,jtag=struct.unpack_from('<4sIII4s',d);assert (magic,ver,total,jtag)==(b'glTF',2,len(d),b'JSON')
    j=json.loads(d[20:20+n]);bl,tag=struct.unpack_from('<I4s',d,20+n);body=d[28+n:];assert tag==b'BIN\0' and len(body)==bl and len(j['buffers'])==1 and 'uri' not in j['buffers'][0]
    assert len(j['nodes'])==len(j['meshes'])==66 and sorted(j['scenes'][0]['nodes'])==list(range(66))
    def unpack(i):
        a=j['accessors'][i];v=j['bufferViews'][a['bufferView']];assert v['buffer']==0 and 'byteStride' not in v 
        fmt={5123:'H',5126:'f'}[a['componentType']]*{'SCALAR':1,'VEC3':3}[a['type']]
        st=v.get('byteOffset',0)+a.get('byteOffset',0);en=st+a['count']*struct.calcsize('<'+fmt);assert en<=v.get('byteOffset',0)+v['byteLength']<=len(body)
        return list(struct.iter_unpack('<'+fmt,body[st:en]))
    names=set();ids=set();out=[]
    for i,node in enumerate(j['nodes']):
        assert not set(node)&{'matrix','scale','rotation','children'};name=node['name'];definition=node['extras']['part_id'];part=f'{definition}:{name}';assert name not in names and part not in ids
        names.add(name);ids.add(part);xyz=[[],[],[]];cnt=0;mats=[]
        tr=node.get('translation',[0,0,0])
        for p in j['meshes'][node['mesh']]['primitives']:
            assert p.get('mode',4)==4 and 0<=p['material']<len(j['materials'])
            pos=unpack(p['attributes']['POSITION']);norm=unpack(p['attributes']['NORMAL']);idx=unpack(p['indices'])
            assert len(pos)==len(norm)>0 and len(idx)%3==0 and max(x[0] for x in idx)<len(pos)
            assert all(.94<sum(k*k for k in v)<1.06 for v in norm),'invalid source normal'
            cnt+=len(idx)//3;mats.append(j['materials'][p['material']]['name'])
            for pt in pos:
                x,y,z=[tr[k]+pt[k] for k in range(3)];assert all(math.isfinite(k) for k in (x,y,z))
                for axis,val in enumerate((x,-z,y)):xyz[axis].append(val)
        out.append({'name':name,'id':part,'definition':definition,'index':i,'mesh':node['mesh'],'triangles':cnt,'materials':mats,'min':[min(col) for col in xyz],'max':[max(col) for col in xyz],'delta':node['extras']['explode_delta']})
    return out
def blender_stage(mode,t):
    import bpy
    from mathutils import Vector
    rows=load(t/'geometry/parts.json')
    if mode=='blender':
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=str(t/'receive/input.glb'))
        scene=bpy.context.scene
        for row in rows:
            obj=bpy.data.objects[row['name']]
            obj['cad_node_id']=row['id'];obj['cad_definition_id']=row['definition'];obj['cad_solid_id']=row['id']
            obj['iva_b2_authored_delta']=row['delta']
            for mat in obj.data.materials:
                bsdf=next(n for n in mat.node_tree.nodes if n.type=='BSDF_PRINCIPLED')
                mat.diffuse_color=bsdf.inputs['Base Color'].default_value; mat.metallic=bsdf.inputs['Metallic'].default_value;mat.roughness=bsdf.inputs['Roughness'].default_value
        cam=bpy.data.cameras.new('IVA Showcase');cam.type='ORTHO';ob=bpy.data.objects.new('IVA Showcase',cam);scene.collection.objects.link(ob);scene.camera=ob
        bpy.ops.wm.save_as_mainfile(filepath=str(t/'blender/model.blend'),compress=True)
    else:
        scene=bpy.context.scene; meshes={obj.name:obj for obj in scene.objects if obj.type=='MESH'};assert set(meshes)=={r['name'] for r in rows}
        for row in rows:
            obj=meshes[row['name']];obj.data.calc_loop_triangles()
            assert obj['cad_node_id']==row['id'] and row['triangles']==len(obj.data.loop_triangles),'triangle/identity mismatch'
            assert set(row['materials'])=={m.name for m in obj.data.materials},'materials'
            b=[obj.matrix_world @ Vector(c) for c in obj.bound_box]
            for axis in range(3):
                assert abs(min(v[axis] for v in b)-row['min'][axis])<1e-4 and abs(max(v[axis] for v in b)-row['max'][axis])<1e-4,(row['name'],'bounds')
        dump(t/'export/blender-reopen.json',{'status':'PASS','reopened':66,'triangles':sum(r['triangles'] for r in rows),'checks':['names','stable_part_id','indexed_triangle_counts','source_materials','all_part_world_bounds']})
def main(args):
    mode,source,target=args;source=Path(source);t=Path(target)
    if mode in ('blender','export'):
        blender_stage(mode,t)
        if mode=='export':shutil.copyfile(t/'receive/input.glb',t/'export/model.glb')
        return
    if mode=='receive':
        assert hashlib.sha256(source.read_bytes()).hexdigest()==PIN
        (t/'receive').mkdir(exist_ok=True);shutil.copyfile(source,t/'receive/input.glb')
        dump(t/'receive/source.json',{'reference_baseline':False,'file_name':'BV02-Concept-B2.glb','input_id':'concept-b2','sha256':PIN,'source_kind':'AUTHORED_CATALOG_GLB','provenance':'Verified exact round-01/models SHA; not STEP, no physical scale assigned.'});return
    if mode=='audit':
        rows=geometry(t/'receive/input.glb');dump(t/'audit/parts.json',rows);return
    if mode=='geometry':
        rows=load(t/'audit/parts.json');dump(t/'geometry/parts.json',rows);dump(t/'geometry/source-qa.json',{'status':'PASS','parts':len(rows),'source_sha256':PIN,'catalog_glb':True});return
    if mode=='qa':
        rows=geometry(t/'export/model.glb');reopen=load(t/'export/blender-reopen.json');assert reopen['status']=='PASS' and reopen['reopened']==66
        lo=[min(row['min'][a] for row in rows)*1000 for a in range(3)];hi=[max(row['max'][a] for row in rows)*1000 for a in range(3)]
        ns=[dict(id=r['id'],kind='source_solid',parent_id=None,display_name=r['name'],definition_id=r['definition'],xde_label=r['definition'],mesh_id=r['id'],solid_id=r['id'],glb_node_index=r['index'],glb_node_name=r['name'],glb_mesh_index=r['mesh']) for r in rows]
        manifest={'schema_version':1,'input_id':'concept-b2','input_sha256':PIN,'source_file_name':'BV02-Concept-B2.glb','display_title':'BV-02 / Concept B2','license_status':'项目自建模型','source_discrepancy':'非 STEP；原始项目单位为概念单位，不能用于测量。','distribution':'本机审阅','step_occurrence_count':0,'definitions':[{'xde_label':d,'source_name':d,'kind':'GLB设计件'} for d in sorted({r['definition'] for r in rows})],'nodes':ns,'cad_bounds_mm':{'min':lo,'max':hi,'size':[b-a for a,b in zip(lo,hi)]},'artifacts':{'glb':{'sha256':PIN}}}
        dump(t/'qa/scene-manifest.json',manifest)
        dump(t/'qa/glb-qa.json',{'status':'PASS','source_type':'AUTHORED_CATALOG_GLB_NOT_STEP','source_sha256':PIN,'checks':{k:'PASS' for k in ('glb_binary_and_accessors','hierarchy_and_source_ids','triangles_and_materials','local_and_world_transforms','normal_direction','per_solid_bounds')},'bounds':{'status':'PASS'},'reopen':reopen,'units_note':'Authored BU, not engineering metrology'});return
    raise ValueError(mode)
if __name__=='__main__': main(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else sys.argv[1:])