import { BufferGeometry, Float32BufferAttribute, Vector3, type Mesh, type Plane } from 'three'

const TRIANGLES_PER_BATCH = 4096

export function* sectionOutline(meshes: Mesh[], plane: Plane, scale: number) {
  const vertices = [new Vector3(), new Vector3(), new Vector3()]
  const ends = [new Vector3(), new Vector3()]
  const distances = [0, 0, 0]
  const positions: number[] = []
  const offset = Math.max(scale * 2e-6, 1e-8)
  const offsetVector = plane.normal.clone().multiplyScalar(offset)
  let remaining = TRIANGLES_PER_BATCH
  for (const mesh of meshes) {
    const geometry = mesh.geometry
    const coords = geometry.getAttribute('position')
    const indices = geometry.index
    const count = indices?.count ?? coords.count
    for (let index = 0; index + 2 < count; index += 3) {
      if (--remaining === 0) { remaining = TRIANGLES_PER_BATCH; yield }
      for (let vertex = 0; vertex < 3; vertex++) {
        const id = indices?.getX(index + vertex) ?? index + vertex
        vertices[vertex].fromBufferAttribute(coords, id).applyMatrix4(mesh.matrixWorld)
        distances[vertex] = plane.distanceToPoint(vertices[vertex])
      }
      let crossed = 0
      for (let start = 0; start < 3; start++) {
        const end = (start + 1) % 3
        const a = distances[start]
        const b = distances[end]
        if ((a < 0) === (b < 0)) continue
        ends[crossed++].lerpVectors(vertices[start], vertices[end], a / (a - b))
      }
      if (crossed !== 2 || ends[0].distanceToSquared(ends[1]) < offset * offset) continue
      for (const end of ends) {
        end.add(offsetVector)
        positions.push(end.x, end.y, end.z)
      }
    }
  }
  return new BufferGeometry().setAttribute('position', new Float32BufferAttribute(positions, 3))
}
