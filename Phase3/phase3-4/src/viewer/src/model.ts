import { sourceNodeName } from './source-name'
import { Box3, BufferAttribute, Matrix4, Mesh, Object3D, Vector3, type MeshStandardMaterial } from 'three'
import type { GLTF } from 'three/addons/loaders/GLTFLoader.js'
import { ViewerError, type Appearance, type Manifest, type ManifestNode, type ModelInfo, type PartInfo } from './types'

export const ISO = new Vector3(1, 0.72, 1.15).normalize()
const RIGHT = new Vector3().crossVectors(new Vector3(0, 1, 0), ISO).normalize()
const UP = new Vector3().crossVectors(ISO, RIGHT).normalize()
const roundTrip = (point: Vector3) => point.toArray().map(n => n * 1000)
const boundsInfo = (box: Box3) => box.isEmpty() ? null : {
  min: roundTrip(box.min), max: roundTrip(box.max), size: roundTrip(box.getSize(new Vector3())),
}

type Binding = {
  part: PartInfo
  object: Object3D
  meshes: Mesh[]
  box: Box3
  offset: Vector3
  origin: Vector3
  ancestors: string[]
}

function fail(message: string): never {
  throw new ViewerError('场景映射校验失败。' + message)
}

function planOffsets(items: Binding[], box: Box3) {
  if (items.length < 2) return
  const center = box.getCenter(new Vector3())
  const padding = box.getSize(new Vector3()).length() * 0.032
  const points = items.map(item => {
    const delta = item.box.getCenter(new Vector3()).sub(center)
    const size = item.box.getSize(new Vector3())
    const width = size.x * Math.abs(RIGHT.x) + size.y * Math.abs(RIGHT.y) + size.z * Math.abs(RIGHT.z)
    const height = size.x * Math.abs(UP.x) + size.y * Math.abs(UP.y) + size.z * Math.abs(UP.z)
    return { item, delta, x: delta.dot(RIGHT) * 2, y: delta.dot(UP) * 2, width, height }
  })
  // 用原始中心决定分离方向，并按投影包围盒补足间距。
  // 大型装配使用径向分离，避免对所有实体执行逐对投影检查。
  const passes = points.length <= 96 ? 80 : 0
  for (let pass = 0; pass < passes; pass++) {
    let moved = false
    for (let i = 0; i < points.length; i++) for (let j = i + 1; j < points.length; j++) {
      const a = points[i], b = points[j]
      const dx = b.x - a.x, dy = b.y - a.y
      const ox = (a.width + b.width) * 0.57 + padding - Math.abs(dx)
      const oy = (a.height + b.height) * 0.57 + padding - Math.abs(dy)
      if (ox <= padding * 0.001 || oy <= padding * 0.001) continue
      moved = true
      if (ox < oy) {
        const step = (Math.sign(dx) || 1) * ox * 0.52
        a.x -= step
        b.x += step
      } else {
        const step = (Math.sign(dy) || 1) * oy * 0.52
        a.y -= step
        b.y += step
      }
    }
    if (!moved) break
  }
  for (const { item, delta, x, y } of points) {
    item.offset.copy(RIGHT).multiplyScalar(x).addScaledVector(UP, y).sub(delta)
  }
}

export function bindModel(model: GLTF, manifest: Manifest | null, bytes: number) {
  const root = model.scene
  root.updateMatrixWorld(true)
  const byIndex = new Map<number, Object3D>()
  const meshOwner = new Map<Mesh, string>()
  const map = new Map<string, Binding>()
  const ids = new Map<Object3D, string>()
  const records = new Map<number, ManifestNode>()
  const definitions = new Map(manifest?.definitions.map(d => [d.xde_label, d]))
  for (const entry of manifest?.nodes ?? []) {
    if (!entry.id || !Number.isInteger(entry.glb_node_index) || records.has(entry.glb_node_index)) fail('节点标识或索引无效。')
    records.set(entry.glb_node_index, entry)
  }
  root.traverse(object => {
    const index = model.parser.associations.get(object)?.nodes
    if (index === undefined) return
    if (byIndex.has(index)) fail('场景中存在重复的节点索引。')
    byIndex.set(index, object)
    const entry = records.get(index)
    const metadata = object.userData
    if (manifest && (!entry || (metadata.cad_node_id !== undefined && metadata.cad_node_id !== entry.id) ||
      (metadata.cad_definition_id !== undefined && metadata.cad_definition_id !== entry.definition_id) ||
      (metadata.cad_solid_id !== undefined && metadata.cad_solid_id !== entry.solid_id) ||
      (metadata.cad_step_brep !== undefined && metadata.cad_step_brep !== entry.source_brep?.step_entity) ||
      (metadata.cad_step_occurrence !== undefined && metadata.cad_step_occurrence !== entry.source_occurrence?.step_entity) ||
      (entry.glb_node_name !== undefined && model.parser.json.nodes[index].name !== entry.glb_node_name) ||
      (entry.glb_mesh_index !== undefined && (model.parser.json.nodes[index].mesh ?? null) !== entry.glb_mesh_index))) {
      fail('清单索引、稳定 ID、原始名称或网格索引与活动场景不一致。')
    }
    const id = entry?.id ?? 'gltf:' + index
    if (map.has(id)) fail('稳定 ID 重复。')
    const kind = entry?.kind
    const definition = entry?.definition_id ? definitions.get(entry.definition_id) : undefined
    const label = sourceNodeName(entry, definition) || entry?.display_name ||
      (kind === 'assembly' ? '装配节点 ' : '场景节点 ') + (index + 1)
    ids.set(object, id)
    map.set(id, { part: {
      id, label, parent: null, children: [], depth: 0, source: entry ?? null,
      definition,
      info: { bounds: null, triangles: 0, vertices: 0, meshes: 0, solids: 0, materials: [] },
    }, object, meshes: [], box: new Box3(), origin: object.position.clone(), offset: new Vector3(), ancestors: [] })
  })
  if (manifest && byIndex.size !== records.size) fail('清单中有节点未绑定到活动场景。')
  const nearest = (object: Object3D | null): string | null => {
    for (let node = object; node; node = node.parent) {
      const id = ids.get(node)
      if (id) return id
    }
    return null
  }
  for (const { part, object, ancestors } of map.values()) {
    part.parent = nearest(object.parent)
    if (part.source && part.source.parent_id !== part.parent) fail('清单与 GLB 的父子层级不一致。')
    if (part.parent) map.get(part.parent)!.part.children.push(part.id)
    for (let parent = object.parent; parent; parent = parent.parent) {
      const id = ids.get(parent)
      if (id) ancestors.push(id)
    }
    part.depth = ancestors.length
  }
  root.traverse(object => {
    if (!(object instanceof Mesh)) return
    const id = nearest(object)
    if (!id) fail('存在未归属到场景节点的网格。')
    map.get(id)!.meshes.push(object)
    meshOwner.set(object, id)
  })
  const box = new Box3()
  const geometry = [...map.values()].filter(binding => binding.meshes.length > 0)
  const allSourceColors = new Map<string, number[]>()
  const meshAppearances = new Map<Mesh, Appearance[]>()
  const json = model.parser.json
  const appearance = new Map<number | string, Appearance>()
  for (const { part, meshes, box: partBox } of geometry) {
    const source = part.source
    const faces = (source?.mesh_id ? manifest?.mesh_inventory?.[source.mesh_id]?.face_styles : undefined) ?? []
    const colors = new Set<string>()
    for (const { style } of faces) if (style.origin !== '中性展示材质') {
      const key = style.rgba_linear.join(',')
      colors.add(key)
      allSourceColors.set(key, style.rgba_linear)
    }
    for (const mesh of meshes) {
      const p = mesh.geometry.getAttribute('position')
      const vertex = new Vector3()
      for (let i = 0; i < p.count; i++) {
        vertex.fromBufferAttribute(p as BufferAttribute, i).applyMatrix4(mesh.matrixWorld)
        if (!Number.isFinite(vertex.x + vertex.y + vertex.z)) fail('网格坐标包含无效数值。')
        partBox.expandByPoint(vertex)
      }
      const list = Array.isArray(mesh.material) ? mesh.material : [mesh.material]
      meshAppearances.set(mesh, list.map(material => {
        const index = model.parser.associations.get(material)?.materials
        const raw = index === undefined ? undefined : json.materials[index]
        const rgba = raw?.pbrMetallicRoughness?.baseColorFactor ?? [
          ...((material as MeshStandardMaterial).color?.toArray() ?? [1, 1, 1]), material.opacity,
        ]
        const key = index ?? material.uuid
        const item = { name: raw?.name || (index === undefined ? '默认显示材质' : '材质 ' + (index + 1)),
          rgba, source: colors.has(rgba.join(',')) || [...colors].some(c =>
            c.split(',').every((v, i) => Math.abs(Number(v) - rgba[i]) < 1e-6)) }
        const known = appearance.get(key)
        if (known) {
          known.source ||= item.source
          return known
        }
        appearance.set(key, item)
        return item
      }))
    }
    box.union(partBox)
  }
  if (box.isEmpty() || !(box.getSize(new Vector3()).length() > 0)) fail('模型没有有效的三维几何。')
  function describe(items: Binding[], uniqueMeshes = false) {
    const materials = new Set<Appearance>()
    const geometries = new Set()
    const meshIds = new Set<number | string>()
    const bounds = new Box3()
    let triangles = 0, vertices = 0, solids = 0
    for (const item of items) {
      bounds.union(item.box)
      if (item.part.source?.solid_id) solids++
      const index = json.nodes[model.parser.associations.get(item.object)!.nodes!].mesh
      if (item.meshes.length) meshIds.add(index ?? item.part.id)
      for (const mesh of item.meshes) {
        for (const material of meshAppearances.get(mesh)!) materials.add(material)
        if (uniqueMeshes && geometries.has(mesh.geometry)) continue
        geometries.add(mesh.geometry)
        const count = mesh.geometry.getAttribute('position').count
        vertices += count
        triangles += (mesh.geometry.index?.count ?? count) / 3
      }
    }
    return { bounds: boundsInfo(bounds), triangles, vertices, meshes: meshIds.size, solids, materials: [...materials] }
  }
  const byBranch = new Map<string, Binding[]>()
  for (const entry of geometry) for (const id of [entry.part.id, ...entry.ancestors]) {
    const branch = byBranch.get(id)
    if (branch) branch.push(entry)
    else byBranch.set(id, [entry])
  }
  for (const item of map.values()) item.part.info = describe(byBranch.get(item.part.id) ?? [])
  const positions = geometry.filter(item => !item.ancestors.some(id => map.get(id)!.meshes.length))
  planOffsets(positions, box)
  const inverse = new Matrix4()
  for (const item of positions) {
    inverse.copy(item.object.parent!.matrixWorld).invert()
    item.offset.applyMatrix4(inverse).sub(new Vector3().applyMatrix4(inverse))
  }
  const manifestOrder = manifest?.nodes.map(node => map.get(node.id)!.part) ?? [...map.values()].map(item => item.part)
  const rank = new Map(manifestOrder.map((node, i) => [node.id, i]))
  for (const part of manifestOrder) part.children.sort((a, b) => rank.get(a)! - rank.get(b)!)
  const info: ModelInfo = {
    nodes: manifestOrder, stats: describe(geometry, true), bytes,
    canExpand: positions.some(item => item.offset.lengthSq() > 0),
    definitionCount: [...definitions.values()].filter(d => d.kind === '零件定义').length,
    instanceCount: manifestOrder.filter(node => node.source?.is_reference).length,
    sourceColors: allSourceColors.size, derived: manifestOrder.some(node => node.source?.kind === 'derived_solid'),
    mapped: Boolean(manifest), sourceFile: manifest?.source_file_name, sourceFactor: manifest?.units?.source_length_to_mm,
    discrepancy: manifest?.source_discrepancy, scope: manifest?.distribution,
  }
  return { model, root, box, map, meshOwner, positions, info }
}

export type BoundModel = ReturnType<typeof bindModel>

