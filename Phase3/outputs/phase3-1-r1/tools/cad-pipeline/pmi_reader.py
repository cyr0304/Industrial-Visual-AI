"""Conservative, read-only P21 PMI subset. Preserve physical IDs, never infer by names/order."""
import math
import re
from collections import defaultdict

BLOCK = re.compile(r"/\*.*?\*/|'(?:[^']|'')*'|;", re.S)
HEAD = re.compile(r"^\s*(#\d+)\s*=\s*([A-Z][A-Z_0-9]*)?\s*\(", re.I)
TOKEN = re.compile(r"'(?:[^']|'')*'|#[0-9]+|\.[A-Z][A-Z_0-9]*\.|[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:E[+-]?[0-9]+)?|[A-Z][A-Z0-9_]*|[(),$*]|\S", re.I)
TYPES = set("ADVANCED_FACE CLOSED_SHELL MANIFOLD_SOLID_BREP BREP_WITH_VOIDS DATUM DATUM_FEATURE DIMENSIONAL_SIZE SHAPE_ASPECT SHAPE_ASPECT_RELATIONSHIP PROPERTY_DEFINITION SHAPE_DEFINITION_REPRESENTATION PROPERTY_DEFINITION_REPRESENTATION SHAPE_REPRESENTATION REPRESENTATION PLUS_MINUS_TOLERANCE TOLERANCE_VALUE DIMENSIONAL_CHARACTERISTIC_REPRESENTATION SHAPE_DIMENSION_REPRESENTATION CYLINDRICAL_SURFACE".split())
REF = re.compile(r'^#\d+$')
def _split(ts):
    depth=0; group=[]; result=[]
    for t in ts:
        if t==',' and not depth: result.append(group);group=[];continue
        group.append(t)
        if t=='(':depth+=1
        elif t==')':depth-=1
        if depth<0: return []
    return result+[group] if depth==0 else []
def _id(arg):return arg[0] if len(arg)==1 and REF.fullmatch(arg[0]) else None
def _ids(arg):
    if len(arg)<2 or arg[0]!='(' or arg[-1]!=')':return []
    refs=[_id(x) for x in _split(arg[1:-1])]
    return refs if all(refs) else []
def _single(xs):return xs[0] if len(xs)==1 else None
def _label(a):return a[0][1:-1].replace("''","'") if len(a)==1 and a[0].startswith("'") else None
def _num(t):
    try:
        v=float(t);return v if math.isfinite(v) else None
    except (TypeError,ValueError):return None
def _calls(tokens):
    """Top-level components inside a P21 complex entity."""
    i=0;out={}
    while i+1<len(tokens):
        tag=tokens[i]
        if tokens[i+1]!='(' or tag in out: return {}
        j=i+2;n=1
        while j<len(tokens) and n:
            if tokens[j]=='(':n+=1
            elif tokens[j]==')':n-=1
            j+=1
        if n:return {}
        out[tag]=_split(tokens[i+2:j-1]);i=j
    return out if i==len(tokens) else {}
def _records(data):
    text=data.decode('latin1');records={};last=0;pieces=[];in_data=False
    for m in BLOCK.finditer(text):
        pieces.append(text[last:m.start()]);token=m[0];last=m.end()
        if token.startswith('/*'): pieces.append(' ');continue
        if token!=';': pieces.append(token);continue
        st=''.join(pieces).strip();pieces=[]
        if st.upper()=='DATA':in_data=True;continue
        if st.upper()=='ENDSEC':in_data=False;continue
        if not in_data:continue
        h=HEAD.match(st)
        if not h:continue
        key,kind=h[1],(h[2] or '').upper()
        if kind and kind not in TYPES:continue
        if not kind and not re.search(r'\b(?:LENGTH_UNIT|LENGTH_MEASURE_WITH_UNIT)\s*\(',st,re.I):continue
        if key in records: raise ValueError('Duplicate STEP physical id in PMI data: '+key)
        tokens=[t if t.startswith("'") else t.upper() for t in TOKEN.findall(st[h.end():])]
        if not tokens or tokens[-1]!=')':continue
        records[key]=(kind,_split(tokens[:-1]) if kind else _calls(tokens[:-1]))
    return records
def extract_pmi(data):
    """Extract declared dimensions and datum face associations (SI linear units only).
    Unsupported associations or unit types stay unresolved; no automatic measurement."""
    out={'schema':1,'annotations':[],'warnings':[]}
    if not re.search(rb'\b(?:DIMENSIONAL_SIZE|DATUM)\s*\(',data,re.I):return out
    r=_records(data);rev=defaultdict(list);owners=defaultdict(set)
    for k,(typ,args) in r.items():
        if not typ:continue
        for i,arg in enumerate(args):
            ref=_id(arg)
            if ref:rev[(typ,i,ref)].append(k)
    def arg(k,i,t=None):
        if k not in r or (t and r[k][0]!=t) or not isinstance(r[k][1],list) or len(r[k][1])<=i:return []
        return r[k][1][i]
    def ref(k,i,t=None):return _id(arg(k,i,t))
    for k,(typ,args) in r.items():
        if typ in ('BREP_WITH_VOIDS','MANIFOLD_SOLID_BREP'):
            for f in _ids(arg(ref(k,1),1,'CLOSED_SHELL')):owners[f].add(k)
    def faces(feature):
        fs=set();paths=[]
        for prop in rev[('PROPERTY_DEFINITION',2,feature)]:
            for wrapper in ('SHAPE_DEFINITION_REPRESENTATION','PROPERTY_DEFINITION_REPRESENTATION'):
                for rk in rev[(wrapper,0,prop)]:
                    rep=ref(rk,1)
                    if r.get(rep,('?',))[0] not in ('SHAPE_REPRESENTATION','REPRESENTATION'):continue
                    for f in _ids(arg(rep,1)):
                        if r.get(f,('?',))[0]=='ADVANCED_FACE':fs.add(f);paths.append([feature,prop,rk,rep,f])
        return sorted(fs),paths
    def measure(k):
        comps=r.get(k,(None,None))[1]
        if not isinstance(comps,dict) or 'LENGTH_MEASURE_WITH_UNIT' not in comps:return None
        a=comps.get('MEASURE_WITH_UNIT',[])
        if len(a)!=2 or len(a[0])!=4 or a[0][0:2]!=['LENGTH_MEASURE','('] or a[0][-1]!=')':return None
        v=_num(a[0][2]);u=_id(a[1]);unit=r.get(u,(None,None))[1]
        if not isinstance(unit,dict) or 'LENGTH_UNIT' not in unit:return None
        si=unit.get('SI_UNIT',[])
        if len(si)!=2 or si[1]!=['.METRE.'] or len(si[0])!=1:return None
        scale={'$':1000,'.MILLI.':1,'.CENTI.':10,'.MICRO.':.001}.get(si[0][0])
        return v*scale if scale is not None and v is not None and math.isfinite(v*scale) else None
    for k,(typ,args) in r.items():
        if typ=='DATUM':
            lab=_label(arg(k,4));rels=rev[('SHAPE_ASPECT_RELATIONSHIP',3,k)]
            features=[ref(x,2) for x in rels if r.get(ref(x,2),('?',))[0]=='DATUM_FEATURE']
            if not lab:continue
            fs,paths=faces(features[0]) if len(features)==1 else ([],[])
            row={'kind':'datum','label':lab,'source_id':k,'feature_id':_single(features),'relationship_ids':rels}
        elif typ=='DIMENSIONAL_SIZE' and (_label(arg(k,1)) or '').lower()=='diameter':
            feature=ref(k,0);fs,paths=faces(feature)
            reps=rev[('DIMENSIONAL_CHARACTERISTIC_REPRESENTATION',0,k)]
            rep=ref(_single(reps),1);measure_id=_single(_ids(arg(rep,1,'SHAPE_DIMENSION_REPRESENTATION')))
            tol=_single(rev[('PLUS_MINUS_TOLERANCE',1,k)]);tv=ref(tol,0)
            lo=ref(tv,0,'TOLERANCE_VALUE');hi=ref(tv,1,'TOLERANCE_VALUE')
            row={'kind':'diameter','source_id':k,'feature_id':feature,'measure_id':measure_id,
                 'tolerance_ids':[tol,tv,lo,hi],'nominal_mm':measure(measure_id),'lower_deviation_mm':measure(lo),
                 'upper_deviation_mm':measure(hi),'geometry_diameter_mm':None,'diameter_mismatch':None}
            if row['nominal_mm'] is None:out['warnings'].append(k+': unsupported, missing or ambiguous dimension/unit')
        else:continue
        row.update(face_refs=fs,face_links=paths,solid_owners=sorted({s for f in fs for s in owners[f]}))
        if len(fs)!=1 or len(row['solid_owners'])!=1:out['warnings'].append(k+': face/solid association not unique')
        if typ=='DIMENSIONAL_SIZE' and len(fs)==1:
            surf=ref(fs[0],2,'ADVANCED_FACE')
            sr=arg(surf,2,'CYLINDRICAL_SURFACE')
            row['source_cylinder_radius_native']=_num(sr[0]) if len(sr)==1 else None
            row['cylinder_id']=surf if sr else None
            # Native cylinder units cannot be inferred from the dimension's units.
            # CAD length scale is supplied by the actual successful transfer.
        out['annotations'].append(row)
    return out
def supply_cad_units(pmi,mm_per_unit):
    for row in pmi['annotations']:
        if row['kind']!='diameter':continue
        r=row.get('source_cylinder_radius_native')
        if r is None or not isinstance(mm_per_unit,(float,int)) or not math.isfinite(mm_per_unit) or mm_per_unit<=0:continue
        measured=2*r*mm_per_unit
        if not math.isfinite(measured):continue
        row['geometry_diameter_mm']=measured
        nom,lo,hi=(row.get(k) for k in ('nominal_mm','lower_deviation_mm','upper_deviation_mm'))
        if None not in (nom,lo,hi) and lo<=hi:
            row['diameter_mismatch']=not nom+lo-1e-8<=measured<=nom+hi+1e-8
def make_face_resolver(pmi,model,records,process):
    wanted={a['face_refs'][0] for a in pmi['annotations'] if len(a['face_refs'])==len(a['solid_owners'])==1}
    if not wanted:return lambda face:{}
    from OCP.STEPConstruct import STEPConstruct
    from OCP.StepShape import StepShape_AdvancedFace
    shapes=[]
    for i,(num,typ) in enumerate(records,1):
        key='#'+str(num)
        if key not in wanted or typ!='ADVANCED_FACE':continue
        entity=model.Value(i)
        if not isinstance(entity,StepShape_AdvancedFace):continue
        shape=STEPConstruct.FindShape_s(process,entity)
        if not shape.IsNull():shapes.append((shape,key))
    def resolve(face):
        fs=[k for shape,k in shapes if face.IsPartner(shape)]
        return {'pmi_source_face':fs[0]} if len(fs)==1 else {}
    return resolve
def bind_scene_pmi(pmi,nodes,meshes):
    for node in nodes:
        source=(node.get('source_brep') or {}).get('step_entity');mesh=meshes.get(node.get('mesh_id'))
        if not source or not mesh:continue
        anns=[]
        for row in pmi['annotations']:
            if row['solid_owners']!=[source] or len(row['face_refs'])!=1:continue
            face=row['face_refs'][0]
            groups=[f for f in mesh['faces'] if f.get('pmi_source_face')==face]
            if len(groups)!=1:continue
            f=groups[0];g=f['start'];tr=mesh['triangles'][g:g+f['count']]
            if not tr:continue
            def points(ids):return [mesh['vertices_mm'][i] for i in ids]
            def squared_area(ids):
                a,b,c=points(ids);u=[v-w for v,w in zip(b,a)];v=[w-z for w,z in zip(c,a)]
                return sum((u[(i+1)%3]*v[(i+2)%3]-u[(i+2)%3]*v[(i+1)%3])**2 for i in range(3))
            ids=max(tr,key=squared_area)
            if not squared_area(ids)>0:continue
            local=[sum(c)/3 for c in zip(*points(ids))]
            if not all(math.isfinite(x) for x in local):continue
            anns.append(dict(row,owner_node_id=node['id'],mesh_face_index=f['face_index'],
                             local_anchor_mm=local,triangle_vertices_mm=points(ids),anchor_method='centroid on largest tessellated source-face triangle'))
        if anns:node['pmi_annotations']=anns
