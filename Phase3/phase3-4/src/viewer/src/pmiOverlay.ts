import { Matrix4, Vector3, type Mesh, type PerspectiveCamera, type Plane } from 'three'
import type { BoundModel } from './model'
import type { ModelInfo } from './types'

type Triple = [number, number, number]
export type Annotation = { kind: 'diameter'|'datum'; label?: string; source_id: string; owner_node_id: string;
  face_refs: string[]; solid_owners: string[]; triangle_vertices_mm: Triple[]; mesh_face_index: number;
  nominal_mm?: number|null; lower_deviation_mm?: number|null; upper_deviation_mm?: number|null;
  geometry_diameter_mm?: number|null; diameter_mismatch?: boolean|null }
const finite = (x: unknown): x is number => typeof x==='number' && Number.isFinite(x)
const actions=new WeakMap<ModelInfo,(row:Annotation|null)=>boolean>()
export function rowsFor(source: unknown): Annotation[] {
  if (!source || typeof source!=='object' || !('pmi_annotations' in source) || !('id' in source) || !Array.isArray(source.pmi_annotations)) return []
  return source.pmi_annotations.filter((r:Annotation)=>r && (r.kind==='datum'||r.kind==='diameter') && r.owner_node_id===source.id &&
    Array.isArray(r.face_refs) && r.face_refs.length===1 && Array.isArray(r.triangle_vertices_mm) && r.triangle_vertices_mm.length===3 &&
    r.triangle_vertices_mm.every(p=>Array.isArray(p)&&p.length===3&&p.every(finite)))
}
export function fmt(r:Annotation) {
  if(r.kind==='datum') return '基准 '+(r.label??'？')
  if(!finite(r.nominal_mm)) return '直径标注（单位或数值未确认）'
  let s='Ø'+r.nominal_mm
  if(finite(r.upper_deviation_mm)&&finite(r.lower_deviation_mm))
    s+= r.lower_deviation_mm===-r.upper_deviation_mm ? ' ±'+r.upper_deviation_mm :
    ' ('+(r.upper_deviation_mm>=0?'+':'')+r.upper_deviation_mm+'/'+r.lower_deviation_mm+')'
  return s+' mm'
}
export const choose=(m:ModelInfo,r:Annotation|null)=>actions.get(m)?.(r)??false

// Require an actual decoded GLB triangle with precisely these three CAD vertices,
// under the expected owner. Ambiguous overlap is not a binding.
function anchor(binding:BoundModel,row:Annotation) {
  const owner=binding.map.get(row.owner_node_id)
  if(!owner || !rowsFor(owner.part.source).includes(row))return null
  binding.root.updateMatrixWorld(true)
  const inv=new Matrix4().copy(owner.object.matrixWorld).invert()
  const wanted=row.triangle_vertices_mm.map(([x,y,z])=>new Vector3(x/1000,z/1000,-y/1000))
  let hit: {mesh:Mesh;v:Vector3[]} | null=null
  const tol=1e-7 // m; no looser than the STEP->GLB matrix test precision
  for(const mesh of owner.meshes){
    const g=mesh.geometry, att=g.getAttribute('position'),index=g.index
    const transform=new Matrix4().multiplyMatrices(inv,mesh.matrixWorld)
    // Match using decoded vertices in owner coordinates. A matching vertex must
    // be within tolerance of only ONE desired vertex.
    const tags=new Int8Array(att.count).fill(-1)
    const v=new Vector3()
    for(let i=0;i<att.count;i++){
      v.fromBufferAttribute(att,i).applyMatrix4(transform)
      let tag=-1
      for(let j=0;j<3;j++) if(v.distanceToSquared(wanted[j])<=tol*tol){if(tag!==-1){tag=-2;break}tag=j}
      tags[i]=tag
    }
    const count=index?.count??att.count
    for(let i=0;i+2<count;i+=3){
      const ids=[0,1,2].map(j=>index?index.getX(i+j):i+j)
      const marks=ids.map(id=>tags[id])
      if(marks.some(x=>x<0)||new Set(marks).size!==3)continue
      if(hit)return null
      hit={mesh,v:ids.map(id=>new Vector3().fromBufferAttribute(att,id))}
    }
  }
  return hit
}
export function pmiLayer(host:HTMLElement,camera:PerspectiveCamera,frame:(point:Vector3,normal:Vector3)=>void,refresh:()=>void) {
 let active: {row:Annotation;mesh:Mesh;center:Vector3;el:HTMLElement}|null=null, model:ModelInfo|null=null
 function clear(){active?.el.remove();active=null}
 function unbind(){if(model)actions.delete(model);model=null;clear()}
 function bind(b:BoundModel){
   unbind();model=b.info
   actions.set(b.info,row=>{
     clear();if(!row){refresh();return true}
     const hit=anchor(b,row);if(!hit||!hit.mesh.visible)return false
     const [a,c,d]=hit.v, center=a.clone().add(c).add(d).multiplyScalar(1/3)
     const world=[a,c,d].map(x=>hit.mesh.localToWorld(x.clone()))
     const norm=world[1].clone().sub(world[0]).cross(world[2].clone().sub(world[0])).normalize()
     const el=document.createElement('div');el.className='pmi-pin';el.dataset.source=row.source_id;el.dataset.face=row.face_refs[0]
     el.textContent=fmt(row)+' · '+row.face_refs[0];el.setAttribute('role','note')
     host.append(el);active={row,mesh:hit.mesh,center,el};frame(hit.mesh.localToWorld(center.clone()),norm);refresh();return true
   })
 }
 function update(shown:Set<string>,planes:Plane[]){
   if(!active)return
   const {row,mesh,center,el}=active;const pos=mesh.localToWorld(center.clone())
   const cut=planes.some(p=>p.distanceToPoint(pos)<0)
   const ndc=pos.project(camera)
   el.hidden=!shown.has(row.owner_node_id)||!mesh.visible||cut||Math.abs(ndc.x)>1||Math.abs(ndc.y)>1||ndc.z< -1||ndc.z>1
   if(!el.hidden){el.style.left=((1+ndc.x)*50)+'%';el.style.top=((1-ndc.y)*50)+'%'}
 }
 return {bind,unbind,update}
}
