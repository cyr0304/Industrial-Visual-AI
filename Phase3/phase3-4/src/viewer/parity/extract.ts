// Node adapter. bindModel is imported from the SAME source as the production WebGL viewer.
import {readFileSync,statSync} from 'node:fs'
import {createHash} from 'node:crypto'
import {GLTFLoader} from 'three/addons/loaders/GLTFLoader.js'
import {Vector3} from 'three'
import {bindModel} from '../src/model'
const sha=(b:Buffer)=>createHash('sha256').update(b).digest('hex')
async function main(){
 const [gp,mp]=process.argv.slice(2)
 if(!gp||!mp||statSync(gp).size>64*1024*1024||statSync(mp).size>8*1024*1024)throw Error('layout bounded input')
 const raw=readFileSync(gp),manBytes=readFileSync(mp);if(raw.length<20||raw.readUInt32LE(0)!==0x46546c67||raw.readUInt32LE(4)!==2||raw.readUInt32LE(8)!==raw.length||raw.readUInt32LE(16)!==0x4e4f534a||raw.readUInt32LE(12)>raw.length-20)throw Error('invalid native GLB')
 const man=JSON.parse(manBytes.toString('utf8').replace(/^\uFEFF/,'')); if(!Array.isArray(man.nodes)||man.nodes.length>2048||man.artifacts?.glb?.sha256!==sha(raw))throw Error('unverified source')
 const g=JSON.parse(raw.subarray(20,20+raw.readUInt32LE(12)).toString('utf8'))
 if(g.nodes?.length>2048||[...g.buffers??[],...g.images??[]].some(x=>x.uri!=null)||g.images?.length||g.extensionsRequired?.length)throw Error('unsupported external or encoded geometry')
 // CAD meshes only. No external decoder, external model, URL, texture or font resolution.
 globalThis.fetch=()=>Promise.reject(Error('external resource prohibited'))
 const gltf=await new GLTFLoader().parseAsync(raw.buffer.slice(raw.byteOffset,raw.byteOffset+raw.byteLength),'')
 const b=bindModel(gltf,man,raw.length), parts=[...b.map.values()].filter(i=>i.meshes.length)
 const positions=new Set(b.positions.map(i=>i.part.id))
 const t=(i:any)=>new Vector3().setFromMatrixPosition(i.object.matrixWorld)
 const orig=new Map(parts.map(i=>[i.part.id,i.object.matrixWorld.clone()]))
 for(const i of b.positions)i.object.position.copy(i.origin).addScaledVector(i.offset,1)
 b.root.updateMatrixWorld(true)
 const rows=parts.map(i=>{const before=orig.get(i.part.id)!,after=i.object.matrixWorld
  for(let p=0;p<16;p++)if(![12,13,14].includes(p)&&Math.abs(after.elements[p]-before.elements[p])>1e-10)throw Error('non-translational motion')
  const w=t(i).sub(new Vector3().setFromMatrixPosition(before)).toArray()
  return [i.part.id,positions.has(i.part.id),i.part.source!.glb_node_index,i.part.source!.solid_id,i.part.source!.source_brep?.step_entity??null,w.map(v=>Object.is(v,-0)?0:v)]})
 for(const i of b.positions)i.object.position.copy(i.origin).addScaledVector(i.offset,0)
 b.root.updateMatrixWorld(true)
 for(const i of parts)if(i.object.matrixWorld.elements.some((v,k)=>Math.abs(v-orig.get(i.part.id)!.elements[k])>1e-10))throw Error('did not restore exact source transform')
 process.stdout.write(JSON.stringify({schema:'iva.viewer.displacements/v2',glb:sha(raw),manifest:sha(manBytes),can_expand:b.info.canExpand,rows}))
}main().catch(e=>{process.stderr.write(String(e));process.exitCode=1})
