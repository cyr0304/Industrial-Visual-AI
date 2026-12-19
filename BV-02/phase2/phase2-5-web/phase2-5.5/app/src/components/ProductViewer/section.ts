import { Mesh, Object3D, Plane, Vector3, type BufferGeometry, type Material } from 'three'
import type { GLTF } from 'three/addons/loaders/GLTFLoader.js'
import type { ContactEdit, InteractionConfig, SectionAsset, SectionPreset } from '../../config/interaction'
import { ViewerError, type Part } from '../../config/product'

export type SectionMode = 'none' | 'solid' | 'visual' | 'loading' | 'fallback' | 'unavailable' | 'assembled-only'
export type SelectionSurface = 'highlighted' | 'clipped' | 'omitted'
export type PartObjects = Map<Object3D, Part>

export function mapSection(model: GLTF, asset: SectionAsset, byId: Map<string, Part>): PartObjects {
  const result: PartObjects = new Map()
  const missing = new Set(asset.parts)
  model.scene.traverse(object => {
    const id = object.userData.partId as string | undefined
    if (!id) return
    const part = byId.get(id)
    if (!part || !missing.delete(id) || object.userData.sourceObject !== part.name) {
      throw new ViewerError('正式剖视网格与 BOM 映射不符。')
    }
    result.set(object, part)
  })
  if (missing.size) throw new ViewerError('正式剖视网格缺少已登记的零件。')
  return result
}

function separateContacts(source: BufferGeometry, edit: ContactEdit) {
  // These display-only edits belong to the product's live clipping configuration.
  if ('scale' in edit) return source.clone().scale(edit.scale, edit.scale, edit.scale)
  const geometry = source.clone()
  const position = geometry.getAttribute('position')
  for (let i = 0; i < position.count; i++) {
    const x = position.getX(i)
    if (Math.abs(x - edit.x) < 1e-4) position.setX(i, x + edit.shift)
  }
  geometry.computeBoundingBox()
  geometry.computeBoundingSphere()
  return geometry
}

export function createSectionClipping(parts: PartObjects, config: InteractionConfig) {
  const plane = new Plane()
  const planes = [plane]
  const originals = new Map<Mesh, Material | Material[]>()
  const variants = new Map<Material, Material>()
  const contactGeometries = new Map<Mesh, { original: BufferGeometry; clipped: BufferGeometry }>()
  let enabled = false

  function clipped(material: Material) {
    let variant = variants.get(material)
    if (!variant) {
      variant = material.clone()
      variant.clippingPlanes = planes
      variants.set(material, variant)
    }
    return variant
  }

  function setEnabled(next: boolean) {
    if (enabled === next) return
    enabled = next
    if (!enabled) {
      for (const [mesh, original] of originals) mesh.material = original
      originals.clear()
      for (const [mesh, { original, clipped }] of contactGeometries) {
        mesh.geometry = original
        // 退出裁剪时释放 GPU 缓冲区，保留 CPU 副本供下次裁剪复用。
        clipped.dispose()
      }
      return
    }
    for (const [object, part] of parts) {
      if (config.intact.has(part.partId)) continue
      object.traverse(mesh => {
        if (!(mesh instanceof Mesh)) return
        originals.set(mesh, mesh.material)
        mesh.material = Array.isArray(mesh.material) ? mesh.material.map(clipped) : clipped(mesh.material)
        const edit = config.contactEdits.get(part.partId)
        if (edit) {
          const variant = contactGeometries.get(mesh)
          const geometry = variant?.clipped ?? separateContacts(mesh.geometry, edit)
          if (geometry) {
            if (!variant) contactGeometries.set(mesh, { original: mesh.geometry, clipped: geometry })
            mesh.geometry = geometry
          }
        }
      })
    }
  }

  function setPlane(preset: SectionPreset, position: number) {
    if (!preset.plane) return
    plane.normal.set(0, 0, 0).setComponent(preset.plane.axis, preset.plane.normalSign)
    plane.constant = -position * preset.plane.normalSign
  }

  function accepts(part: Part, point: Vector3) {
    return !enabled || config.intact.has(part.partId) || plane.distanceToPoint(point) >= -1e-7
  }

  function retainsMesh(mesh: Mesh) {
    if (!enabled || !originals.has(mesh)) return true
    const geometry = mesh.geometry
    const positions = geometry.getAttribute('position')
    if (!positions?.count) return false
    // Express the world clipping plane in mesh coordinates. Use the bounds to
    // reject wholly clipped meshes without scanning vertices during a drag.
    const e = mesh.matrixWorld.elements
    const n = plane.normal
    const x = n.x * e[0] + n.y * e[1] + n.z * e[2]
    const y = n.x * e[4] + n.y * e[5] + n.z * e[6]
    const z = n.x * e[8] + n.y * e[9] + n.z * e[10]
    const constant = n.x * e[12] + n.y * e[13] + n.z * e[14] + plane.constant
    const distance = (a: number, b: number, c: number) => x * a + y * b + z * c + constant
    if (!geometry.boundingBox) geometry.computeBoundingBox()
    const { min, max } = geometry.boundingBox!
    const tolerance = -1e-7
    if (distance(x < 0 ? min.x : max.x, y < 0 ? min.y : max.y, z < 0 ? min.z : max.z) < tolerance)
      return false
    if (distance(x < 0 ? max.x : min.x, y < 0 ? max.y : min.y, z < 0 ? max.z : min.z) >= tolerance)
      return true
    // The bounds may intersect the plane even if the actual rotated geometry does not.
    const indices = geometry.getIndex()
    for (let i = 0, end = indices?.count ?? positions.count; i < end; i++) {
      const vertex = indices ? indices.getX(i) : i
      if (distance(positions.getX(vertex), positions.getY(vertex), positions.getZ(vertex)) >= tolerance) return true
    }
    return false
  }

  function dispose() {
    setEnabled(false)
    for (const material of variants.values()) material.dispose()
    variants.clear()
    contactGeometries.clear()
  }

  return { setEnabled, setPlane, accepts, retainsMesh, dispose }
}

