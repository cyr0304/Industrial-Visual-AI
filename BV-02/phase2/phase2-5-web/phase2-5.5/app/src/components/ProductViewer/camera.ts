import { Box3, PerspectiveCamera, Vector3 } from 'three'

export function corners(box: Box3) {
  const points: Vector3[] = []
  for (const x of [box.min.x, box.max.x]) {
    for (const y of [box.min.y, box.max.y]) {
      for (const z of [box.min.z, box.max.z]) points.push(new Vector3(x, y, z))
    }
  }
  return points
}

export function frameCamera(camera: PerspectiveCamera, box: Box3, direction: Vector3) {
  const target = box.getCenter(new Vector3())
  const back = direction.clone().normalize()
  if (Math.abs(back.dot(camera.up)) > 0.999999) {
    // OrbitControls needs a defined heading at the pole.
    const horizontal = new Vector3(back.x, 0, back.z)
    if (horizontal.lengthSq() === 0) horizontal.z = 1
    back.addScaledVector(horizontal.normalize(), 0.00001).normalize()
  }
  const right = new Vector3().crossVectors(camera.up, back).normalize()
  const up = new Vector3().crossVectors(back, right)
  const ySlope = Math.tan(camera.fov * Math.PI / 360) * 0.80
  const xSlope = ySlope * camera.aspect
  const distance = Math.max(...corners(box).map(corner => {
    const offset = corner.sub(target)
    return offset.dot(back) + Math.max(Math.abs(offset.dot(right)) / xSlope, Math.abs(offset.dot(up)) / ySlope)
  }))
  camera.position.copy(target).addScaledVector(back, distance)
  camera.lookAt(target)
  camera.updateMatrixWorld()
  return target
}
