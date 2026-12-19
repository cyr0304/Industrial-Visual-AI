import { Matrix4, Object3D, Vector3 } from 'three'
import type { GLTF } from 'three/addons/loaders/GLTFLoader.js'
import type { Part } from '../../config/product'
import type { InteractionConfig } from '../../config/interaction'
import { bindNativeMotion } from '../../adapters/native-motion'
import { bindAxisMotion } from '../../adapters/axis-motion'

export function bindPose(model: GLTF, parts: Map<Object3D, Part>, config: InteractionConfig) {
  const spec = config.motion
  const motion = spec?.kind === 'native' ? bindNativeMotion(model, parts, spec)
    : spec?.kind === 'axes' ? bindAxisMotion(parts, spec) : null
  const entries = Array.from(parts, ([object, part]) => ({
    object, origin: object.position.clone(), rotation: object.quaternion.clone(), scale: object.scale.clone(),
    delta: new Vector3(...(config.offsets.get(part.partId) ?? [0, 0, 0])),
  }))
  const inverse = new Matrix4()
  const displacement = new Vector3()
  const originalPoint = new Vector3()
  let lastTravel = 0, lastExplode = 0, angle = 0

  function apply(explode: number, travel: number) {
    if (explode === lastExplode && travel === lastTravel) return angle
    for (const { object, origin, rotation, scale } of entries) {
      object.position.copy(origin)
      object.quaternion.copy(rotation)
      object.scale.copy(scale)
    }
    angle = motion?.apply(travel) ?? 0
    for (const { object, delta } of entries) {
      if (explode === 0 || delta.lengthSq() === 0) continue
      inverse.copy(object.parent!.matrixWorld).invert()
      originalPoint.set(0, 0, 0).applyMatrix4(inverse)
      displacement.copy(delta).multiplyScalar(explode).applyMatrix4(inverse).sub(originalPoint)
      object.position.add(displacement)
    }
    model.scene.updateMatrixWorld(true)
    lastExplode = explode
    lastTravel = travel
    return angle
  }

  model.scene.updateMatrixWorld(true)
  return { apply, pivot: motion?.pivot ?? null, motion }
}
