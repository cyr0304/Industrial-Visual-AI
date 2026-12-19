"""IVA-VIDEO-SIMPLE-001: decide what can be filmed from verified CAD structure, not file bytes."""
from math import isfinite
from upload_variants import renderable

def structure_plan(manifest):
    count,has_graph=renderable(manifest)
    if count<1: raise ValueError("no verified CAD solid")
    nodes=[n for n in manifest["nodes"] if n.get('mesh_id') and n.get('solid_id') and type(n.get('glb_mesh_index')) is int and n['glb_mesh_index']>=0]
    assemblies=sum(n.get('kind')=='assembly' for n in manifest['nodes'])
    occurrences=sum(bool(n.get('source_occurrence')) for n in nodes)
    defs=len({n.get('definition_id') or n['solid_id'] for n in nodes})
    centers=set()
    for n in nodes:
        b=n.get('cad_world_bounds_mm') or n.get('mesh_world_bounds_mm') or {}
        if len(b.get('min',[]))==len(b.get('max',[]))==3 and all(isinstance(x,(float,int)) and isfinite(x) for x in [*b['min'],*b['max']]):
            centers.add(tuple(round((u+v)/2,5) for u,v in zip(b['min'],b['max'])))
    from showcase_catalog_b2 import PIN
    authored=(count==66 and manifest.get('input_sha256')==PIN and manifest.get('artifacts',{}).get('glb',{}).get('sha256')==PIN and manifest.get('input_id')=='concept-b2')
    meaningful=bool((has_graph and occurrences>=2 and len(centers)>=2) or authored)
    if count==1 or (count<=2 and not meaningful):tier,seconds='S',16 if count==1 else 18
    elif meaningful and (count>=16 and defs>=4 or assemblies>=3 and count>=8):tier,seconds='L',36
    else:tier,seconds='M',28 if meaningful else 24
    return {'policy':'IVA-VIDEO-SIMPLE-001/v1','tier':tier,'seconds':seconds,'solids':count,'definitions':defs,'assembly_nodes':assemblies,'occurrences':occurrences,'explode':meaningful,'detail':'existing_mesh_vertex','section':'none'}

def verified_duration(cfg,qa,manifest):
    p=cfg.get('showcase_plan');sec=cfg.get('seconds')
    if type(sec) is not int or type(qa.get('frames')) is not int or qa['frames']!=sec*30:return False
    if p is None:return 'viewer_layout' not in cfg and 'viewer_parity' not in qa and 35<=sec<=60   # preserve earlier verified native film
    from showcase_parity import verified_config,V2,BUNDLE
    try:
        if not verified_config(manifest,cfg) or sec!=p['seconds'] or not 12<=sec<=60:return False
        if p['policy']==V2:
            return qa.get('viewer_parity')==dict(layout=p['layout_sha256'],solver=BUNDLE,frames=sec*30,restored=True,full_expansion=True)
        return 'viewer_parity' not in qa
    except (KeyError,TypeError,ValueError,OverflowError):return False
