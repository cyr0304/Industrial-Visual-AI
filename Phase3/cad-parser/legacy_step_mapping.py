"""Fail-closed proof of legacy mapped geometry, separate from NAUO identity."""
from collections import Counter, defaultdict
from functools import lru_cache
import math
import re

from OCP import collections
from OCP.gp import gp_Trsf
from OCP.STEPConstruct import STEPConstruct
from OCP.TDF import TDF_Label
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_ShapeTool as Shapes

from occurrence_provenance import audit_mapped_items, records
from occt_reader import bounds, entry, matrix, shape_items

POSE_TOLERANCE = 1e-8
BOUNDS_TOLERANCE_MM = 1e-5

def require(ok, message):
    if not ok:
        raise ValueError("Legacy STEP geometry: " + message)

def matrix_distance(a, b):
    return max(abs(x-y) for aa, bb in zip(matrix(a), matrix(b), strict=True)
               for x, y in zip(aa, bb, strict=True))

def box_distance(a, b):
    return max(abs(x-y) for key in ("min", "max") for x, y in zip(a[key], b[key], strict=True))

def prove(data, model, physical, process, roots, factor):
    diagnostic = audit_mapped_items(data)
    rows, mapped = diagnostic["rows"], diagnostic["mapped_items"]
    require(0 < len(rows) <= 256 and not diagnostic["cdsr_count"] and not diagnostic["unsupported"]
            and len(rows) == diagnostic["occurrence_count"] == len(mapped) == diagnostic["mapped_item_count"]
            and all(row["status"] in {"AMBIGUOUS","SINGLE_STRUCTURAL_CANDIDATE"} for row in rows),
            "unsupported or incomplete mapped-item encoding")
    require(roots.Size() == 1 and math.isfinite(factor) and factor > 0, "not a single valid local root")
    ents = {number: (typ, args) for number, typ, args in records(data)}
    indices = {number: i for i, (number, _) in enumerate(physical, 1)}
    key = lambda x: int(x[1:])
    def refs(number):
        return [int(x) for x in re.findall(rb"#\s*(\d+)", ents[number][1])]
    def unit(v):
        n=math.sqrt(sum(x*x for x in v))
        require(math.isfinite(n) and n>0, "invalid placement direction")
        return tuple(x/n for x in v)
    def cross(a,b):
        return (a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0])
    def vec(number, typ):
        require(ents[number][0] == typ, "wrong coordinate entity type")
        v=re.fullmatch(rb"\s*''\s*,\s*\(([^()]*)\)\s*",ents[number][1])
        require(v is not None,"unsupported coordinate syntax")
        xyz=tuple(float(x) for x in v[1].split(b","))
        require(len(xyz)==3 and all(math.isfinite(x) for x in xyz), "invalid coordinates")
        return xyz
    @lru_cache(maxsize=None)
    def axes(number):
        require(ents[number][0]=="AXIS2_PLACEMENT_3D" and len(refs(number))==3,
                "non-explicit placement is unproven")
        point, zref, xref=refs(number)
        z=unit(vec(zref,"DIRECTION")); y=unit(cross(z,unit(vec(xref,"DIRECTION")))); x=cross(y,z)
        p=tuple(c*factor for c in vec(point,"CARTESIAN_POINT"))
        t=gp_Trsf();t.SetValues(*(v for i in range(3) for v in (x[i],y[i],z[i],p[i])))
        return t
    by_rep=defaultdict(list)
    product_reps=defaultdict(set)
    for edge in mapped:
        parent,child=key(edge["representation"]),key(edge["child_representation"])
        product_reps[edge["parent"]].add(parent);product_reps[edge["child"]].add(child)
        by_rep[parent].append(edge)
    require(all(len(v)==1 for v in product_reps.values()),"ambiguous product representation")
    require(Counter((m["parent"],m["child"]) for m in mapped)==Counter((n["parent"],n["child"]) for n in rows),
            "source assembly and geometry graphs differ")
    parents={m["parent"] for m in mapped}; children={m["child"] for m in mapped}
    top=parents-children
    require(len(top)==1,"not a single source product root")
    top_rep=next(iter(product_reps[next(iter(top))]))
    groups=defaultdict(list)
    for row in rows:
        groups[(row["parent"],row["child"])].append(row["occurrence"])
    rep_solids={}
    breps={}
    for rep in {next(iter(v)) for v in product_reps.values()}:
        require(ents[rep][0] in {"ADVANCED_BREP_SHAPE_REPRESENTATION","SHAPE_REPRESENTATION"},
                "unsupported mapped representation")
        m=re.fullmatch(rb"\s*''\s*,\s*\(([^()]*)\)\s*,\s*#\s*\d+\s*",ents[rep][1])
        require(m is not None,"unsupported representation item list")
        items=[int(x) for x in re.findall(rb"#\s*(\d+)",m[1])]
        require(len(items)==len(set(items)) and all(ents[x][0] in {
            "AXIS2_PLACEMENT_3D","MAPPED_ITEM","MANIFOLD_SOLID_BREP"} for x in items),
            "extra unsupported geometry in mapped representation")
        require({i for i in items if ents[i][0]=="MAPPED_ITEM"}=={key(e["item"]) for e in by_rep[rep]},
                "mapped representation items do not match graph")
        ids=[i for i in items if ents[i][0]=="MANIFOLD_SOLID_BREP"]
        require(bool(ids)!=bool(by_rep[rep]), "mixed or empty representation")
        rep_solids[rep]=ids
        for number in ids:
            entity=model.Value(indices[number])
            shape=STEPConstruct.FindShape_s(process,entity)
            require(not shape.IsNull() and len(shape_items(shape,TopAbs_SOLID))==1,
                    "missing source manifold B-rep")
            require(shape.Location().IsIdentity(), "non-intrinsic B-rep placement")
            breps[number]=shape
    @lru_cache(maxsize=None)
    def signature(rep, ancestry=()):
        require(rep not in ancestry and len(ancestry)<64,"cycle or excessive graph depth")
        parts=Counter(rep_solids[rep])
        for edge in by_rep[rep]:
            parts.update(signature(key(edge["child_representation"]),(*ancestry,rep)))
            require(parts.total() <= 1000,"expanded solid limit")
        return parts
    def solid_ids(shape):
        ids=[]
        for solid in shape_items(shape,TopAbs_SOLID):
            hits=[j for j,source in breps.items() if solid.IsPartner(source)]
            require(len(hits)==1,"B-rep identity is ambiguous")
            ids.extend(hits)
        return Counter(ids)
    labels={}; world_solids=[]; paths=0; max_local=0
    def assign(rep, definition, world, ancestors=()):
        nonlocal paths, max_local
        require(rep not in ancestors and len(ancestors)<64 and paths<=5000,"expanded graph limit")
        children=collections.Sequence_TDF_Label()
        Shapes.GetComponents_s(definition,children)
        require(solid_ids(Shapes.GetShape_s(definition))==signature(rep),"definition solid identity mismatch")
        require(children.Size()==len(by_rep[rep]),"component count mismatch")
        if not by_rep[rep]:
            world_solids.extend(breps[j].Moved(world) for j in rep_solids[rep])
            return
        used=set()
        for edge in by_rep[rep]:
            rep_child=key(edge["child_representation"])
            local=TopLoc_Location(axes(key(edge["target"])).Multiplied(axes(key(edge["origin"])).Inverted()))
            choices=[]
            for label in children:
                referred=TDF_Label()
                require(Shapes.GetReferredShape_s(label,referred),"component without definition")
                loc=Shapes.GetShape_s(label).Location()
                dist=matrix_distance(local,loc)
                if dist<=POSE_TOLERANCE and solid_ids(Shapes.GetShape_s(referred))==signature(rep_child):
                    choices.append((label,referred,dist))
            require(len(choices)==1,"child pose and B-rep identity not uniquely matched")
            label,referred,dist=choices[0]; label_id=entry(label)
            require(label_id not in used,"shared correspondence in one definition");used.add(label_id)
            row={**edge,"nauo_candidates":sorted(groups[(edge["parent"],edge["child"])],key=key),
                 "local_matrix_max_error":dist}
            require(label_id not in labels or labels[label_id]==row,"inconsistent repeated definition")
            labels[label_id]=row;paths+=1;max_local=max(max_local,dist)
            assign(rep_child,referred,world.Multiplied(local),(*ancestors,rep))
    root=Shapes.GetShape_s(roots.First())
    require(root.Location().IsIdentity(),"unexpected root placement")
    assign(top_rep,roots.First(),TopLoc_Location())
    require(len(labels)==len(mapped)==len({row["item"] for row in labels.values()}),"not all source mappings matched")
    placed=shape_items(root,TopAbs_SOLID)
    require(len(placed)==len(world_solids)>0,"placed solid count mismatch")
    world_matches=set();max_world=0;max_bounds=0
    placed_evidence=[(s,bounds(s)) for s in placed]
    for shape in world_solids:
        box=bounds(shape);choices=[]
        for i,(ref,ref_box) in enumerate(placed_evidence):
            if shape.IsPartner(ref):
                pose=matrix_distance(shape.Location(),ref.Location());delta=box_distance(box,ref_box)
                if pose<=POSE_TOLERANCE and delta<=BOUNDS_TOLERANCE_MM:
                    choices.append((i,pose,delta))
        require(len(choices)==1 and choices[0][0] not in world_matches,"world solids do not match uniquely")
        i,pose,delta=choices[0];world_matches.add(i);max_world=max(max_world,pose);max_bounds=max(max_bounds,delta)
    ambiguous=sum(row["status"]=="AMBIGUOUS" for row in rows)
    return {"kind":"LEGACY_MAPPED_GEOMETRY_VERIFIED","native_nauo_identity_verified":False,
            "publish_authorized":False,"assembly_status":"PARTIAL","mapped_definitions":len(labels),
            "source_occurrence_count":len(rows),"ambiguous_nauo_count":ambiguous,"expanded_paths":paths,
            "world_solid_count":len(placed),"max_local_matrix_error":max_local,"max_world_matrix_error":max_world,
            "max_world_bounds_error_mm":max_bounds,"placements":labels}