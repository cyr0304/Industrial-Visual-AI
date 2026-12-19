import { BufferGeometry, Material, Mesh, Object3D, Texture } from 'three'

export function releaseScene(roots: Object3D[], transient: Iterable<Material> = []) {
  const geometries = new Set<BufferGeometry>()
  const materials = new Set<Material>(transient)
  const textures = new Set<Texture>()
  const bitmaps = new Set<ImageBitmap>()
  for (const root of roots) root.traverse(object => {
    if (!(object instanceof Mesh)) return
    geometries.add(object.geometry)
    for (const material of Array.isArray(object.material) ? object.material : [object.material]) materials.add(material)
  })
  for (const material of materials) {
    for (const value of Object.values(material)) if (value instanceof Texture) textures.add(value)
  }
  const disposed = { geometries: 0, materials: 0, textures: 0, bitmaps: 0 }
  function dispose(resources: Set<BufferGeometry | Material | Texture>, key: 'geometries' | 'materials' | 'textures') {
    for (const resource of resources) {
      const observed = () => { disposed[key] += 1 }
      resource.addEventListener('dispose', observed)
      resource.dispose()
      resource.removeEventListener('dispose', observed)
    }
  }
  for (const texture of textures) {
    if (texture.image instanceof ImageBitmap) bitmaps.add(texture.image)
  }
  dispose(materials, 'materials')
  dispose(textures, 'textures')
  dispose(geometries, 'geometries')
  for (const bitmap of bitmaps) {
    bitmap.close()
    disposed.bitmaps += 1
  }
  return disposed
}
