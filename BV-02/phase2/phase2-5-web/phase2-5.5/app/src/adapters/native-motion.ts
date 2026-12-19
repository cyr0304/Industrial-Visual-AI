import { Object3D, Quaternion, QuaternionKeyframeTrack, QuaternionLinearInterpolant, Vector3 } from 'three'
import type { GLTF } from 'three/addons/loaders/GLTFLoader.js'
import { ViewerError, type Part } from '../config/product'
import type { NativeMotion } from '../config/interaction'

export function bindNativeMotion(model: GLTF, parts: Map<Object3D, Part>, spec: NativeMotion) {
  const json = model.parser.json
  const source = json.animations?.find((a: { name: string }) => a.name === spec.clip)
  const channel = source?.channels?.[0]
  const node = json.nodes?.[spec.targetNode]
  let pivot: Object3D | undefined
  model.scene.traverse(object => {
    if (model.parser.associations.get(object)?.nodes === spec.targetNode) pivot = object
  })
  const clip = model.animations.find(item => item.name === spec.clip)
  const track = clip?.tracks[0]
  if (!pivot || source?.channels.length !== 1 || clip?.tracks.length !== 1 ||
      node?.name !== spec.targetName || node.children?.join() !== spec.children.join() ||
      pivot.children.length !== spec.children.length ||
      pivot.children.some(child => !spec.children.includes(parts.get(child)?.node ?? -1)) ||
      channel?.target.node !== spec.targetNode || channel.target.path !== 'rotation' ||
      !(track instanceof QuaternionKeyframeTrack) || track.name !== pivot.name + '.quaternion' ||
      track.times.length !== spec.samples ||
      track.times[0] !== spec.startSeconds || track.times[track.times.length - 1] !== spec.endSeconds) {
    throw new ViewerError('机械运动轨道与冻结模型不符。')
  }
  const pivotNode = pivot
  const originalRotation = pivotNode.quaternion.clone()
  const open = new Quaternion(...spec.startQuaternion).normalize()
  const closed = new Quaternion(...spec.endQuaternion).normalize()
  const first = new Quaternion().fromArray(track.values, 0).normalize()
  const last = new Quaternion().fromArray(track.values, (track.times.length - 1) * 4).normalize()
  const rotationAxis = new Vector3(...spec.axis).normalize()
  const axisEnd = new Quaternion().setFromAxisAngle(rotationAxis, spec.travelDegrees * Math.PI / 180).multiply(open)
  if (first.angleTo(open) > 1e-6 || last.angleTo(closed) > 1e-6 ||
      originalRotation.angleTo(open) > 1e-6 || axisEnd.angleTo(closed) > 1e-6) {
    throw new ViewerError('机械运动端点与冻结姿态不符。')
  }
  const sample = new QuaternionLinearInterpolant(track.times, track.values, 4, new Float32Array(4))

  return {
    seconds: spec.endSeconds - spec.startSeconds,
    degrees: spec.travelDegrees,
    pivot: pivotNode,
    apply(travel: number) {
      if (travel === 0) pivotNode.quaternion.copy(originalRotation)
      else pivotNode.quaternion.fromArray(sample.evaluate(spec.startSeconds + travel * (spec.endSeconds - spec.startSeconds))).normalize()
      pivotNode.updateWorldMatrix(true, false)
      return travel === 1 ? spec.travelDegrees : open.angleTo(pivotNode.quaternion) * 180 / Math.PI
    },
  }
}
