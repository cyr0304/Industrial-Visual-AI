import {
  ACESFilmicToneMapping, Box3, DirectionalLight, LoadingManager, Mesh, MeshStandardMaterial, Object3D,
  PerspectiveCamera, PMREMGenerator, Raycaster, Scene, SRGBColorSpace, Texture, Vector2,
  Vector3, WebGLRenderer, type BufferGeometry, type Material,
} from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js'
import { GLTFLoader, type GLTF } from 'three/addons/loaders/GLTFLoader.js'
import { assetDeadline, loadParts, requestAsset, ViewerError, type Part, type ProductAdapter, type View } from '../../config/product'
import { corners, frameCamera } from './camera'
import { loadInteraction, type InteractionConfig, type SectionAsset, type SectionPreset } from '../../config/interaction'
import { bindPose } from './pose'
import { bindAxisMotion } from '../../adapters/axis-motion'
import { createSectionClipping, mapSection, type PartObjects, type SectionMode, type SelectionSurface } from './section'

export type Selection = Part
export interface InteractionState {
  explode: number
  travel: number
  angle: number
  travelDegrees: number
  input: { label: string; maxTurns: number } | null
  playing: boolean
  section: SectionPreset | null
  sectionPosition: number
  sectionMode: SectionMode
  selectionSurface: SelectionSurface | null
}
type Slice = { root: Object3D; parts: PartObjects; pose?: ReturnType<typeof bindAxisMotion>; travel: number }
type Tween = { from: number; to: number; start: number; duration: number }
const clamp = (value: number, min = 0, max = 1) => Math.max(min, Math.min(max, value))

function tweenValue(tween: Tween, now: number) {
  const progress = clamp((now - tween.start) / tween.duration)
  return progress === 1 ? tween.to : tween.from + (tween.to - tween.from) * progress
}
type Callbacks = {
  onReady: (parts: Part[], sections: SectionPreset[]) => void
  onProgress: (value: number | null) => void
  onDisposed?: (result: { productId: string; ms: number; geometries: number; textures: number; lost: boolean }) => void
  onHover: (part: Selection | null) => void
  onState: (state: InteractionState) => void
  onError: (message: string) => void
  onSelection: (part: Selection | null) => void
  onViewChange: (view: View | null) => void
}

function destroySceneResources(root: Object3D) {
  const geometries = new Set<BufferGeometry>()
  const materials = new Set<Material>()
  const textures = new Set<Texture>()
  const bitmaps = new Set<ImageBitmap>()
  root.traverse(object => {
    if (!(object instanceof Mesh)) return
    geometries.add(object.geometry)
    const group = Array.isArray(object.material) ? object.material : [object.material]
    for (const material of group) materials.add(material)
  })
  for (const material of materials) {
    for (const value of Object.values(material)) {
      if (value instanceof Texture) textures.add(value)
    }
    material.dispose()
  }
  for (const texture of textures) {
    if (texture.image instanceof ImageBitmap) bitmaps.add(texture.image)
    texture.dispose()
  }
  for (const bitmap of bitmaps) bitmap.close()
  for (const geometry of geometries) geometry.dispose()
}

async function loadModel(url: string, signal: AbortSignal, onProgress?: Callbacks['onProgress']) {
  const deadline = assetDeadline(signal, 20_000)
  const requestSignal = deadline.signal
  try {
    const response = await requestAsset(url, 'GLB 模型', 'model/gltf-binary, application/octet-stream', requestSignal)
    const total = Number(response.headers.get('content-length'))
    let data: ArrayBuffer
    if (onProgress && total > 0 && response.body && !response.headers.has('content-encoding')) {
      const reader = response.body.getReader()
      const bytes = new Uint8Array(total)
      let length = 0
      try {
        for (;;) {
          const { value, done } = await reader.read()
          if (done) break
          bytes.set(value, length)
          length += value.length
          onProgress(Math.min(100, Math.floor(length / total * 100)))
        }
      } finally { reader.releaseLock() }
      if (length !== total) throw new ViewerError('GLB 下载未完整结束。')
      data = bytes.buffer
    } else data = await response.arrayBuffer()
    onProgress?.(100)
    if (data.byteLength < 20 || new DataView(data).getUint32(0, true) !== 0x46546c67) {
      throw new ViewerError('GLB 文件头无效。')
    }
    const manager = new LoadingManager()
    manager.setURLModifier(url => {
      const resolved = new URL(url, location.href)
      if (resolved.origin !== location.origin && resolved.protocol !== 'data:') {
        throw new ViewerError('GLB 模型包含非本地资源。')
      }
      return url
    })
    const loader = new GLTFLoader(manager)
    requestSignal.throwIfAborted()
    let onAbort: () => void
    const cancelled = new Promise<never>((_, reject) => {
      onAbort = () => reject(requestSignal.reason)
      requestSignal.addEventListener('abort', onAbort, { once: true })
    })
    const parsing = loader.parseAsync(data, new URL('.', new URL(url, location.href)).href).catch(error => {
      if (error instanceof ViewerError) throw error
      throw new ViewerError('无法解析 GLB 模型，请检查文件是否损坏。', { cause: error })
    }).then(model => {
      if (!requestSignal.aborted) return model
      for (const root of model.scenes) destroySceneResources(root)
      throw requestSignal.reason
    })
    try {
      return { model: await Promise.race([parsing, cancelled]), data }
    } finally {
      requestSignal.removeEventListener('abort', onAbort!)
    }
  } catch (error) {
    if (signal.aborted) throw signal.reason
    if (requestSignal.aborted) throw new ViewerError('GLB 模型加载超时。')
    if (error instanceof ViewerError) throw error
    throw new ViewerError('无法读取 GLB 模型，请检查本地服务后重试。', { cause: error })
  } finally {
    deadline.dispose()
  }
}

async function checkHash(data: ArrayBuffer, expected: string, error: string) {
  const digest = await crypto.subtle.digest('SHA-256', data)
  const hex = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
  if (expected !== hex) throw new ViewerError(error)
}

async function attachParts(model: GLTF, data: ArrayBuffer, product: ProductAdapter, signal: AbortSignal) {
  if (!product.bom) throw new ViewerError('BOM 映射缺失。')
  const mapping = await loadParts(product.bom, signal, product.id)
  await checkHash(data, mapping.sha256, 'BOM 映射与当前 GLB 的 SHA-256 不符。')
  const byObject: PartObjects = new Map()
  const nodes = model.parser.json.nodes as { name?: string; mesh?: number }[]
  model.scene.traverse(object => {
    const index = model.parser.associations.get(object)?.nodes
    if (index === undefined || nodes[index].mesh === undefined) return
    const part = mapping.parts.get(index)
    if (!part || part.name !== nodes[index].name) throw new ViewerError('BOM 映射与 GLB 原始节点不符。')
    byObject.set(object, part)
  })
  if (byObject.size !== mapping.parts.size || byObject.size !== product.partCount)
    throw new ViewerError('BOM 映射零件数与 GLB 不符。')
  const instances = new Set<string>()
  const groups = new Map<string, { count: number; expected: number | null }>()
  for (const part of byObject.values()) {
    if (instances.has(part.partId)) throw new ViewerError('BOM 实例标识重复。')
    instances.add(part.partId)
    const group = groups.get(part.bomId) ?? { count: 0, expected: part.quantity }
    if (part.quantity !== group.expected) throw new ViewerError('BOM 料号的数量记录不一致。')
    group.count++
    groups.set(part.bomId, group)
  }
  if (groups.size !== product.bomCount || [...groups.values()].some(g => g.count !== g.expected))
    throw new ViewerError('BOM 料号与实体数量不符。')
  return { byObject, sha256: mapping.sha256 }
}

export function createViewer(host: HTMLDivElement, product: ProductAdapter, callbacks: Callbacks) {
  const abort = new AbortController()
  const scene = new Scene()
  const camera = new PerspectiveCamera(35, 1, 0.01, 100)
  const renderer = new WebGLRenderer({ alpha: true, antialias: true, powerPreference: 'high-performance' })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
  renderer.outputColorSpace = SRGBColorSpace
  renderer.toneMapping = ACESFilmicToneMapping
  renderer.toneMappingExposure = 0.91
  renderer.localClippingEnabled = true
  const canvas = renderer.domElement
  canvas.className = 'viewer-canvas'
  canvas.tabIndex = 0
  canvas.setAttribute('aria-label', '三维模型。可旋转、缩放和平移。')
  // OrbitControls registers a listener on the root of the canvas.
  host.append(canvas)
  const controls = new OrbitControls(camera, canvas)
  controls.enableDamping = false
  controls.rotateSpeed = 0.75
  controls.enabled = false
  const raycaster = new Raycaster()
  const box = new Box3()
  const assembledBox = new Box3()
  const viewportPoint = new Vector2()
  const hits: ReturnType<Raycaster['intersectObject']> = []
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)')
  const state: InteractionState = { explode: 0, travel: 0, angle: 0, travelDegrees: 0, input: null, playing: false,
    section: null, sectionPosition: 0, sectionMode: 'none', selectionSurface: null }
  let travelTween: Tween | null = null
  let explodeTween: Tween | null = null
  let config: InteractionConfig | undefined
  let pose: ReturnType<typeof bindPose> | undefined
  let clipping: ReturnType<typeof createSectionClipping> | undefined
  let visualClip = false
  const slices = new Map<string, Slice | null>()
  const pending = new Set<string>()
  let activeSlice: Slice | null = null
  let byId = new Map<string, Part>()
  let appliedExplode = 0
  let hovered: Part | null = null
  let root: Object3D | undefined
  let frame = 0
  let drawCount = 0
  let firstDrawMs = 0
  let loadingStarted = performance.now()
  let view: View | null = 'hero'
  let parts: PartObjects = new Map()
  let selected: string | null = null
  const originalMaterials = new Map<Mesh, Material | Material[]>()
  const highlightMaterials = new Map<Material, Material>()
  let pointer: { id: number; x: number; y: number } | null = null
  let contextLost = false
  let disposed = false
  let environment: ReturnType<PMREMGenerator['fromScene']> | undefined
  let lightingMs = 0
  let modelMs = 0
  let initializationMs = 0
  const key = new DirectionalLight(0xe4efff, 1.35)
  key.position.set(4, 8, 5)
  const fill = new DirectionalLight(0xffe8cf, 0.65)
  fill.position.set(-5, 3, -4)
  scene.add(key, fill)

  function setupEnvironment() {
    const started = performance.now()
    const room = new RoomEnvironment()
    const pmrem = new PMREMGenerator(renderer)
    try {
      environment = pmrem.fromScene(room, 0.04, 0.1, 100, { size: 128 })
      scene.environment = environment.texture
      scene.environmentIntensity = 1.08
    } finally {
      room.dispose()
      pmrem.dispose()
    }
    lightingMs = performance.now() - started
  }

  function render() {
    if (contextLost) return
    renderer.render(scene, camera)
    drawCount += 1
  }

  function invalidate() {
    if (!root || frame || abort.signal.aborted || contextLost) return
    frame = requestAnimationFrame(now => {
      if (travelTween || explodeTween) tick(now)
      render()
      frame = 0
      if (travelTween || explodeTween) invalidate()
    })
  }

  function frameDirection(direction: Vector3) {
    if (!root) return
    controls.target.copy(frameCamera(camera, box, direction))
    controls.update()
    invalidate()
  }

  function setView(next: View) {
    view = next
    callbacks.onViewChange(view)
    frameDirection(new Vector3(...product.camera[next]))
  }

  function fit() {
    frameDirection(camera.position.clone().sub(controls.target))
  }

  function resize() {
    const width = Math.max(1, host.clientWidth)
    const height = Math.max(1, host.clientHeight)
    renderer.setSize(width, height, false)
    camera.aspect = width / height
    camera.updateProjectionMatrix()
    if (root) fit()
  }

  function publish() {
    let surface: SelectionSurface | null = null
    if (selected) {
      if (activeSlice && !originalMaterials.size) surface = 'omitted'
      else if (visualClip && clipping) {
        surface = 'clipped'
        for (const mesh of originalMaterials.keys()) {
          if (clipping.retainsMesh(mesh)) { surface = 'highlighted'; break }
        }
      } else surface = 'highlighted'
    }
    state.selectionSurface = surface
    callbacks.onState({ ...state })
  }

  function clearHighlight() {
    for (const [mesh, material] of originalMaterials) mesh.material = material
    originalMaterials.clear()
  }

  function applyHighlight() {
    if (!selected) return
    function highlighted(material: Material) {
      let copy = highlightMaterials.get(material)
      if (!copy) {
        copy = material.clone()
        copy.clippingPlanes = material.clippingPlanes
        if (copy instanceof MeshStandardMaterial) {
          copy.emissive.set(0xffaa48)
          copy.emissiveIntensity = 0.52
          copy.color.lerp(copy.emissive, 0.22)
        }
        highlightMaterials.set(material, copy)
      }
      return copy
    }
    for (const [object, part] of activeSlice?.parts ?? parts) {
      if (part.partId !== selected) continue
      object.traverse(child => {
        if (!(child instanceof Mesh)) return
        originalMaterials.set(child, child.material)
        child.material = Array.isArray(child.material) ? child.material.map(highlighted) : highlighted(child.material)
      })
    }
  }

  function select(id: string | null) {
    const part = id ? byId.get(id) ?? null : null
    const next = part?.partId ?? null
    if (next === selected) return
    clearHighlight()
    selected = next
    applyHighlight()
    callbacks.onSelection(part)
    publish()
    invalidate()
  }

  function hover(part: Part | null) {
    if (hovered === part) return
    hovered = part
    canvas.classList.toggle('has-hover', Boolean(part))
    callbacks.onHover(part)
  }

  function pick(clientX: number, clientY: number) {
    const target = activeSlice?.root ?? root
    if (!target || !product.capabilities.partSelection) return null
    const rect = canvas.getBoundingClientRect()
    const x = (clientX - rect.left) / rect.width
    const y = (clientY - rect.top) / rect.height
    if (x < 0 || x > 1 || y < 0 || y > 1) return null
    camera.updateMatrixWorld()
    raycaster.setFromCamera(viewportPoint.set(x * 2 - 1, 1 - y * 2), camera)
    hits.length = 0
    raycaster.intersectObject(target, true, hits)
    const mapping = activeSlice?.parts ?? parts
    for (const hit of hits) {
      let candidate: Object3D | null = hit.object
      while (candidate && !mapping.has(candidate)) candidate = candidate.parent
      const part = candidate && mapping.get(candidate)
      if (part && (!visualClip || clipping!.accepts(part, hit.point))) {
        hits.length = 0
        return part
      }
    }
    hits.length = 0
    return null
  }

  function onPointerDown(event: PointerEvent) {
    if (!event.isPrimary) pointer = null
    if (event.button !== 0 || !event.isPrimary || event.ctrlKey || event.shiftKey || event.metaKey) return
    pointer = { id: event.pointerId, x: event.clientX, y: event.clientY }
  }

  function onPointerMove(event: PointerEvent) {
    if (pointer?.id === event.pointerId &&
        Math.hypot(event.clientX - pointer.x, event.clientY - pointer.y) > 4) pointer = null
    if (event.pointerType === 'mouse') hover(event.buttons === 0 ? pick(event.clientX, event.clientY) : null)
  }

  function onPointerCancel() { pointer = null; hover(null) }
  function onPointerLeave() { hover(null) }

  function onPointerUp(event: PointerEvent) {
    const start = pointer
    pointer = null
    if (!root || !start || event.pointerId !== start.id || event.button !== 0 ||
        Math.hypot(event.clientX - start.x, event.clientY - start.y) > 4) return
    const id = pick(event.clientX, event.clientY)?.partId ?? null
    select(id === selected ? null : id)
  }

  async function loadSlice(asset: SectionAsset, dynamic: boolean) {
    pending.add(asset.url)
    const signal = abort.signal
    let candidate: Object3D | undefined
    try {
      const { model, data } = await loadModel(asset.url, signal)
      candidate = model.scene
      await checkHash(data, asset.sha256, '正式剖视网格的 SHA-256 不符。')
      signal.throwIfAborted()
      const mapping = mapSection(model, asset, byId)
      candidate.visible = false
      scene.add(candidate)
      const motion = config?.motion
      const pose = dynamic && motion?.kind === 'axes' ? bindAxisMotion(mapping, motion) : undefined
      slices.set(asset.url, { root: candidate, parts: mapping, pose, travel: 0 })
      candidate = undefined
    } catch {
      if (!signal.aborted) slices.set(asset.url, null)
    } finally {
      if (candidate) destroySceneResources(candidate)
      pending.delete(asset.url)
    }
    if (!signal.aborted) {
      syncSection()
      publish()
      invalidate()
    }
  }

  function syncSection() {
    if (!root || !clipping) return
    const preset = state.section
    const usePreset = preset && state.explode === 0 && (!preset.plane || state.sectionPosition === preset.plane.position)
    const asset = usePreset ? (preset.dynamic || state.travel === 0 ? preset.open : state.travel === 1 ? preset.closed : null) : null
    const slice = asset ? slices.get(asset.url) ?? null : null
    if (asset && !slices.has(asset.url) && !pending.has(asset.url)) void loadSlice(asset, Boolean(preset?.dynamic))
    const clip = Boolean(preset?.plane && !slice)
    state.sectionMode = !preset ? 'none' : slice ? 'solid' : asset ?
      pending.has(asset.url) ? 'loading' : clip ? 'fallback' : 'unavailable' :
      clip ? 'visual' : 'assembled-only'
    if (preset) clipping.setPlane(preset, state.sectionPosition)
    if (slice?.pose && slice.travel !== state.travel) {
      slice.pose.apply(state.travel)
      slice.root.updateMatrixWorld(true)
      slice.travel = state.travel
    }
    if (activeSlice === slice && visualClip === clip) return
    clearHighlight()
    if (activeSlice) activeSlice.root.visible = false
    activeSlice = slice
    if (slice) slice.root.visible = true
    root.visible = !slice
    visualClip = clip
    clipping.setEnabled(clip)
    applyHighlight()
    hover(null)
  }

  function applyState() {
    if (!pose || !root) return
    state.angle = pose.apply(state.explode, state.travel)
    if (appliedExplode !== state.explode) {
      if (state.explode === 0) box.copy(assembledBox)
      else box.setFromObject(root)
      appliedExplode = state.explode
      fit()
    } else if (state.explode !== 0) {
      box.setFromObject(root)
    }
    hover(null)
    syncSection()
    publish()
    invalidate()
  }

  function tick(now: number) {
    if (travelTween) {
      state.travel = tweenValue(travelTween, now)
      if (state.travel === travelTween.to) travelTween = null
    }
    if (explodeTween) {
      state.explode = tweenValue(explodeTween, now)
      if (state.explode === explodeTween.to) explodeTween = null
    }
    state.playing = Boolean(travelTween)
    applyState()
  }

  function setExplosion(value: number, animated = false) {
    const to = clamp(value)
    explodeTween = null
    if (animated && !reducedMotion.matches && state.explode !== to) {
      explodeTween = { from: state.explode, to, start: performance.now(), duration: 550 }
      invalidate()
      return
    }
    state.explode = to
    applyState()
  }

  function playValve(to: 0 | 1) {
    if (!pose?.motion || travelTween?.to === to) return
    if (state.travel === to) {
      pauseValve()
      return
    }
    if (reducedMotion.matches) { setTravel(to); return }
    const motion = pose.motion
    travelTween = { from: state.travel, to, start: performance.now(),
      duration: motion.seconds * Math.abs(to - state.travel) * 1000 }
    state.playing = true
    publish()
    invalidate()
  }

  function setTravel(value: number) {
    if (!pose?.motion) return
    travelTween = null
    state.playing = false
    state.travel = clamp(value)
    applyState()
  }

  function reset() {
    travelTween = explodeTween = null
    state.explode = state.travel = 0
    state.playing = false
    state.section = null
    state.sectionPosition = 0
    select(null)
    applyState()
    setView('hero')
  }

  function pauseValve() {
    travelTween = null
    state.playing = false
    publish()
  }

  function setSection(id: string | null) {
    const preset = config?.sections.find(item => item.id === id) ?? null
    state.section = preset
    state.sectionPosition = preset?.plane?.position ?? 0
    for (const asset of [preset?.open, preset?.closed])
      if (asset && slices.get(asset.url) === null) slices.delete(asset.url)
    applyState()
  }

  function setSectionPosition(value: number) {
    if (!state.section?.plane) return
    state.sectionPosition = clamp(value, state.section.plane.min, state.section.plane.max)
    applyState()
  }

  function onInteraction() {
    // Change events also fire when fitting or resizing, so only mark a custom view during input.
    interacting = true
  }

  let interacting = false
  function onChange() {
    if (interacting && view !== null) {
      view = null
      callbacks.onViewChange(null)
    }
    invalidate()
  }
  function onInteractionEnd() { interacting = false }

  function onContextLost(event: Event) {
    event.preventDefault()
    contextLost = true
    controls.enabled = false
    abort.abort()
    callbacks.onError('WebGL 图形上下文已丢失。可重试初始化。')
  }

  controls.listenToKeyEvents(canvas)
  controls.addEventListener('change', onChange)
  controls.addEventListener('start', onInteraction)
  controls.addEventListener('end', onInteractionEnd)
  canvas.addEventListener('pointerdown', onPointerDown)
  canvas.addEventListener('pointermove', onPointerMove)
  canvas.addEventListener('pointerup', onPointerUp)
  canvas.addEventListener('pointercancel', onPointerCancel)
  canvas.addEventListener('pointerleave', onPointerLeave)
  canvas.addEventListener('webglcontextlost', onContextLost)
  const observer = new ResizeObserver(resize)
  observer.observe(host)
  resize()

  async function start() {
    const signal = abort.signal
    loadingStarted = performance.now()
    try {
      const { model, data } = await loadModel(product.model, signal, callbacks.onProgress)
      modelMs = performance.now() - loadingStarted
      if (signal.aborted) {
        destroySceneResources(model.scene)
        return
      }
      root = model.scene
      const mapping = product.capabilities.bomInspector
        ? await attachParts(model, data, product, signal)
        : { byObject: new Map<Object3D, Part>(), sha256: '' }
      const records = [...new Map([...mapping.byObject.values()].map(part => [part.partId, part])).values()]
        .sort((a, b) => a.partId.localeCompare(b.partId))
      config = await loadInteraction(product, mapping.sha256, records, signal)
      if (signal.aborted) return
      parts = mapping.byObject
      byId = new Map(records.map(part => [part.partId, part]))
      pose = bindPose(model, parts, config)
      clipping = createSectionClipping(parts, config)
      state.travelDegrees = config.motion?.travelDegrees ?? 0
      const spec = config.motion
      if (spec?.kind === 'axes' && spec.inputReadout) {
        const { label, track } = spec.inputReadout
        state.input = { label, maxTurns: Math.abs(spec.tracks[track].degrees) / 360 }
      }
      publish()
      setupEnvironment()
      scene.add(root)
      box.setFromObject(root, true)
      if (box.isEmpty() || !Number.isFinite(box.min.lengthSq() + box.max.lengthSq())) {
        throw new ViewerError('GLB 未包含可显示的几何。')
      }
      assembledBox.copy(box)
      const extent = box.getSize(new Vector3()).length()
      if (extent <= 0) throw new ViewerError('GLB 模型尺寸无效。')
      camera.near = extent / 1000
      camera.far = extent * 100
      camera.updateProjectionMatrix()
      controls.minDistance = extent * 0.22
      controls.maxDistance = extent * 40
      controls.enabled = true
      setView('hero')
      cancelAnimationFrame(frame)
      frame = 0
      render()
      firstDrawMs = performance.now() - loadingStarted
      initializationMs = firstDrawMs - modelMs
      callbacks.onReady(records, config.sections)
    } catch (error) {
      if (!signal.aborted) {
        callbacks.onError(error instanceof ViewerError ? error.message : '三维场景初始化失败。请重试。')
      }
    }
  }

  function dispose() {
    if (disposed) return
    disposed = true
    const releaseStarted = performance.now()
    abort.abort()
    cancelAnimationFrame(frame)
    frame = 0
    observer.disconnect()
    controls.dispose()
    canvas.removeEventListener('pointerdown', onPointerDown)
    canvas.removeEventListener('pointermove', onPointerMove)
    canvas.removeEventListener('pointerup', onPointerUp)
    canvas.removeEventListener('pointercancel', onPointerCancel)
    canvas.removeEventListener('pointerleave', onPointerLeave)
    canvas.removeEventListener('webglcontextlost', onContextLost)
    clearHighlight()
    for (const material of highlightMaterials.values()) material.dispose()
    highlightMaterials.clear()
    clipping?.dispose()
    clipping = undefined
    for (const slice of slices.values()) if (slice) destroySceneResources(slice.root)
    slices.clear()
    activeSlice = null
    pose = undefined
    config = undefined
    explodeTween = travelTween = null
    if (root) destroySceneResources(root)
    root = undefined
    parts.clear()
    byId.clear()
    pointer = null
    scene.environment = null
    environment?.dispose()
    environment = undefined
    scene.clear()
    renderer.dispose()
    if (!renderer.getContext().isContextLost()) renderer.forceContextLoss()
    canvas.remove()
    callbacks.onDisposed?.({ productId: product.id, ms: performance.now() - releaseStarted,
      ...renderer.info.memory, lost: renderer.getContext().isContextLost() })
  }

  function diagnostics() {
    const gpu = renderer.getContext()
    const debug = gpu.getExtension('WEBGL_debug_renderer_info')
    return {
      camera: camera.position.toArray(),
      target: controls.target.toArray(),
      bounds: root ? corners(box).map(v => v.project(camera).toArray()) : [],
      viewport: [canvas.clientWidth, canvas.clientHeight],
      productId: product.id, view, drawCount, firstDrawMs, lightingMs, modelMs, initializationMs,
      parts: parts.size,
      selected: selected ? byId.get(selected) ?? null : null,
      hovered: hovered?.partId ?? null,
      highlightMaterials: [...originalMaterials.values()].reduce((total, item) => total + (Array.isArray(item) ? item.length : 1), 0),
      interaction: { ...state, section: state.section?.id ?? null },
      pivot: pose?.pivot?.quaternion.toArray() ?? [],
      sliceParts: activeSlice ? [...activeSlice.parts.values()].map(part => part.partId) : [],
      sectionMatrices: Object.fromEntries(Array.from(activeSlice?.parts ?? [], ([object, part]) =>
        [part.partId, object.matrixWorld.toArray()])),
      matrices: Object.fromEntries(Array.from(parts, ([object, part]) => [part.partId, object.matrixWorld.toArray()])),
      materialRefs: Object.fromEntries(Array.from(parts, ([object, part]) => {
        const refs: string[] = []
        object.traverse(mesh => {
          if (!(mesh instanceof Mesh)) return
          for (const material of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) refs.push(material.uuid)
        })
        return [part.partId, refs]
      })),
      gpu: debug ? gpu.getParameter(debug.UNMASKED_RENDERER_WEBGL) : gpu.getParameter(gpu.RENDERER),
      memory: { ...renderer.info.memory },
      render: { ...renderer.info.render },
    }
  }

  return { start, dispose, setView, fit, diagnostics, select, setExplosion, playValve, pauseValve,
    setSection, setSectionPosition, setTravel, reset, partAt: (x: number, y: number) => pick(x, y)?.partId ?? null }
}

export type ViewerRuntime = ReturnType<typeof createViewer>

