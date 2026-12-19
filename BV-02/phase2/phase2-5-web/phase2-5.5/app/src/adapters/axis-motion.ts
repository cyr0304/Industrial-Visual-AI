import { Matrix4, Quaternion, Vector3 } from 'three'
import { ViewerError } from '../config/product'
import type { AxisMotion } from '../config/interaction'
import type { PartObjects } from '../components/ProductViewer/section'

export function bindAxisMotion(parts: PartObjects, spec: AxisMotion) {
  const byId = new Map([...parts].map(([obj, part]) => [part.partId, obj]))
  const groups = spec.tracks.map(track => ({
    axis: new Vector3(...track.axis), pivot: new Vector3(...track.pivot), degrees: track.degrees,
    nodes: track.partIds.map(id => {
      const obj = byId.get(id)
      if (!obj?.parent) throw new ViewerError('机械转轴缺少已登记的零件。')
      obj.updateWorldMatrix(true, false)
      return { obj, world: obj.matrixWorld.clone() }
    }),
  }))
  const q = new Quaternion(), delta = new Matrix4(), local = new Matrix4(), position = new Vector3()
  return {
    seconds: spec.seconds,
    degrees: spec.travelDegrees,
    pivot: null,
    apply(travel: number) {
      for (const group of groups) {
        q.setFromAxisAngle(group.axis, group.degrees * Math.PI / 180 * travel)
        delta.makeRotationFromQuaternion(q)
        // T(p) R T(-p). Compute from the frozen world matrix on every sample.
        position.copy(group.pivot).applyQuaternion(q).negate().add(group.pivot)
        delta.setPosition(position)
        for (const { obj, world } of group.nodes) {
          local.copy(obj.parent!.matrixWorld).invert().multiply(delta).multiply(world)
          local.decompose(obj.position, obj.quaternion, obj.scale)
        }
      }
      return travel * spec.travelDegrees
    },
  }
}
