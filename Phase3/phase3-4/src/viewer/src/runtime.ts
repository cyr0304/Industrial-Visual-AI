import { pmiLayer } from './pmiOverlay'
import {
  ACESFilmicToneMapping, AxesHelper, Box3, BufferGeometry, Color, DirectionalLight, GridHelper,
  HemisphereLight, LineBasicMaterial, LineSegments, Material, Mesh, PMREMGenerator,
  PerspectiveCamera, Plane, Raycaster, Scene, Sphere, Vector2, Vector3, WebGLRenderer,
  type MeshStandardMaterial, type WebGLRenderTarget,
} from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js'
import { sectionOutline } from './section-outline'
import { corners, frameCamera } from './camera'
import { bindModel, ISO, type BoundModel } from './model'
import { loadProduct } from './load'
import { releaseScene } from './resources'
import { ViewerError, type ModelInfo, type Product, type Timings } from './types'

export type View = 'iso' | 'front' | 'side' | 'top'
export type GuidePoint = [number, number, number]
export type GuideBounds = [GuidePoint, GuidePoint]
const directions = { iso: ISO, front: new Vector3(0, 0, 1), side: new Vector3(1, 0, 0), top: new Vector3(0, 1, 0) }
export type Display = {
  selected: string | null
  hidden: Set<string>
  isolation: { id: string; hidden: Set<string> } | null
  explosion: number
}
export const initialDisplay = (): Display => ({ selected: null, hidden: new Set(), isolation: null, explosion: 0 })
type Callbacks = {
  progress: (percentage: number | null) => void
  ready: (info: ModelInfo, timings: Timings) => void
  error: (message: string) => void
  context: (lost: boolean) => void
  select: (id: string | null) => void
  view: (view: View | null) => void
  frames: (fps: number | null) => void
  memory: (resources: { geometries: number; textures: number }) => void
}

export function createRuntime(host: HTMLElement, callbacks: Callbacks, options: { studio?: boolean; contour?: boolean } = {}) {
  const renderer = new WebGLRenderer({ antialias: true, alpha: true })
  let lossExtension = renderer.getContext().getExtension('WEBGL_lose_context')
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
  renderer.setClearColor(0x000000, 0)
  const canvas = renderer.domElement
  canvas.setAttribute('aria-label', '三维模型视口')
  canvas.setAttribute('role', 'img')
  host.append(canvas)
  const scene = new Scene()
  const camera = new PerspectiveCamera(36, 1, 0.0001, 100)
  const controls = new OrbitControls(camera, canvas)
  controls.enableDamping = false
  controls.enabled = false
  const sky = new HemisphereLight(0xf3f8ff, 0xc7d5e1, 2.5)
  const key = new DirectionalLight(0xfff8ef, 2.2)
  key.position.set(3, 5, 4)
  const fill = new DirectionalLight(0xe5efff, 1.1)
  fill.position.set(-3, 2, -5)
  scene.add(sky, key, fill)
  let environment: WebGLRenderTarget | null = null
  const outline = options.studio || options.contour ? new LineSegments(new BufferGeometry(),
    new LineBasicMaterial({ color: 0xffad62, depthWrite: false, toneMapped: false })) : null
  if (outline) {
    outline.visible = false
    outline.renderOrder = 2
    scene.add(outline)
  }
  if (options.studio) {
    renderer.toneMapping = ACESFilmicToneMapping
    renderer.toneMappingExposure = 1.08
    camera.zoom = 1.09
    sky.intensity = 0.6
    key.intensity = 2.3
    fill.intensity = 0.95
    const rim = new DirectionalLight(0xa9caff, 1.25)
    rim.position.set(-2, 3, -5)
    scene.add(rim)
    const room = new RoomEnvironment()
    const pmrem = new PMREMGenerator(renderer)
    try {
      environment = pmrem.fromScene(room, 0.04, 0.1, 100, { size: 128 })
      scene.environment = environment.texture
      scene.environmentIntensity = 0.9
    } finally {
      room.dispose()
      pmrem.dispose()
    }
  }
  const axes = new AxesHelper(1)
  const grid = new GridHelper(1, 20, 0x535353, 0x3b3b3b)
  scene.add(grid, axes)
  const raycaster = new Raycaster()
  const highlighted = new Map<Material, Material>()
  const originals = new Map<Mesh, Material | Material[]>()
  const shown = new Set<string>()
  let display = initialDisplay()
  let current: BoundModel | null = null
  let loadAbort: AbortController | null = null
  let loadingProduct: Product | null = null
  let pending: { started: number; transfer: number; parse: number } | null = null
  let readyFrame = 0
  let lost = false
  let dead = false
  let raf = 0
  let pointer: { id: number; x: number; y: number } | null = null
  let stage = new Box3()
  let view: View | null = 'iso'
  let guideBounds: Box3 | null = null
  const guidePlane = new Plane()
  let outlineDirty = false
  let outlineWork: ReturnType<typeof sectionOutline> | undefined
  let axesOn = true
  let gridOn = true
  let drawTimes: number[] = []
  let drawCount = 0
  let loadTimings: Timings | null = null
  let lastRelease: null | {
    events: ReturnType<typeof releaseScene>; before: typeof renderer.info.memory
    after: typeof renderer.info.memory; programs: number; durationMs: number
  } = null
  let lastFps = 0
  let fpsTimer = 0

  const annotationLayer = pmiLayer(host,camera,(point,normal)=>{
    const dist=Math.max(camera.position.distanceTo(controls.target),1e-6)
    controls.target.copy(point);camera.position.copy(point).addScaledVector(normal,dist)
    camera.lookAt(point);controls.update();view=null;callbacks.view(null)
  },invalidate)
  function draw() {
    raf = 0
    if (dead || lost) return
    if (outlineDirty && outline) {
      outlineDirty = false
      outline.geometry.dispose()
      outline.geometry = new BufferGeometry()
      outline.visible = false
      const meshes = current && renderer.clippingPlanes.length
        ? [...current.meshOwner].filter(([, owner]) => shown.has(owner)).map(([mesh]) => mesh) : []
      outlineWork = meshes.length
        ? sectionOutline(meshes, guidePlane.clone(), stage.getSize(new Vector3()).length()) : undefined
    }
    if (outline && outlineWork) {
      const start = performance.now()
      let part = outlineWork.next()
      while (!part.done && performance.now() - start < 6) part = outlineWork.next()
      if (part.done) {
        outline.geometry.dispose()
        outline.geometry = part.value
        outline.visible = part.value.getAttribute('position').count > 0
        outlineWork = undefined
      } else invalidate()
    }
    renderer.render(scene, camera)
    annotationLayer.update(shown,renderer.clippingPlanes)
    const now = performance.now()
    drawCount++
    drawTimes.push(now)
    if (drawTimes.length > 240) drawTimes.shift()
    if (now - lastFps > 400 && drawTimes.length >= 2) {
      const recent = drawTimes.filter(t => now - t < 1000)
      if (recent.length >= 3) callbacks.frames((recent.length - 1) * 1000 / (now - recent[0]))
      lastFps = now
    }
    clearTimeout(fpsTimer)
    fpsTimer = window.setTimeout(() => callbacks.frames(null), 1100)
    if (pending && current) {
      const sample = pending
      const firstFrame = now - sample.started
      pending = null
      readyFrame = requestAnimationFrame(() => {
        readyFrame = 0
        if (!current || lost || dead) {
          if (current && lost) pending = sample
          return
        }
        controls.enabled = true
        loadTimings = { transfer: sample.transfer, parse: sample.parse, firstFrame,
          ready: performance.now() - sample.started }
        callbacks.ready(current.info, loadTimings)
      })
    }
    callbacks.memory({ ...renderer.info.memory })
  }

  function invalidate() {
    if (!raf && !dead && !lost) raf = requestAnimationFrame(draw)
  }

  function resize() {
    const { width, height } = host.getBoundingClientRect()
    if (!width || !height) return
    camera.aspect = width / height
    renderer.setSize(width, height)
    camera.updateProjectionMatrix()
    if (current) fit()
    invalidate()
  }

  function frame(box: Box3, direction: Vector3) {
    if (box.isEmpty()) return
    const extent = Math.max(stage.getSize(new Vector3()).length(), 1e-9)
    const target = frameCamera(camera, box, direction)
    const distance = camera.position.distanceTo(target)
    camera.near = Math.max(extent * 0.0001, 1e-10)
    camera.far = Math.max(distance * 55, extent * 65)
    camera.updateProjectionMatrix()
    const radius = box.getBoundingSphere(new Sphere()).radius
    controls.minDistance = Math.max(radius * 1.12, extent * 0.02)
    controls.maxDistance = Math.max(distance * 12, extent * 6)
    controls.target.copy(target)
    controls.update()
    invalidate()
  }

  function fit(direction = view ? directions[view] : camera.position.clone().sub(controls.target)) {
    if (!current) return
    frame(guideBounds ?? stage, direction)
  }

  function setView(next: View) {
    view = next
    fit(directions[next])
    callbacks.view(view)
  }

  function setGuidedView(next: View, bounds: GuideBounds | null) {
    guideBounds = bounds ? new Box3(new Vector3(...bounds[0]), new Vector3(...bounds[1])) : null
    setView(next)
  }

  function setGuideDirection(direction: GuidePoint) {
    view = null
    guideBounds = null
    fit(new Vector3(...direction))
    callbacks.view(null)
  }

  function setGuideSection(axis: 0 | 1 | 2, position: number | null) {
    if (!current || position === null) {
      renderer.clippingPlanes = []
    } else {
      const min = current.box.min.getComponent(axis)
      const cut = min + (current.box.max.getComponent(axis) - min) * position
      guidePlane.normal.set(0, 0, 0).setComponent(axis, -1)
      guidePlane.constant = cut
      renderer.clippingPlanes = [guidePlane]
    }
    outlineDirty = Boolean(outline)
    invalidate()
  }

  function projectGuide(point: GuidePoint): GuidePoint {
    camera.updateMatrixWorld()
    const projected = new Vector3(...point).project(camera)
    return [(projected.x + 1) * 50, (1 - projected.y) * 50, projected.z]
  }

  function currentBox(owner?: string) {
    const result = new Box3()
    if (!current) return result
    current.root.updateMatrixWorld(true)
    for (const [id, entry] of current.map) {
      if (!entry.meshes.length || (owner && id !== owner && !entry.ancestors.includes(owner))) continue
      for (const mesh of entry.meshes) result.expandByObject(mesh)
    }
    return result
  }

  function focus(id: string) {
    frame(currentBox(id), camera.position.clone().sub(controls.target))
  }

  function restoreHighlight() {
    for (const [mesh, material] of originals) mesh.material = material
    originals.clear()
  }

  function highlight(material: Material) {
    const known = highlighted.get(material)
    if (known) return known
    const copy = material.clone() as MeshStandardMaterial
    if (copy.emissive) {
      copy.emissive.setHex(0x17a8e2)
      copy.emissiveIntensity = 0.58
    } else if (copy.color) copy.color.lerp(new Color(0x17a8e2), 0.62)
    highlighted.set(material, copy)
    return copy
  }

  function apply(next: Display) {
    if (!current) return
    const explosionChanged = next.explosion !== display.explosion
    display = next
    shown.clear()
    restoreHighlight()
    for (const item of current.positions) item.object.position.copy(item.origin).addScaledVector(item.offset, next.explosion)
    current.root.updateMatrixWorld(true)
    const hidden = next.isolation?.hidden ?? next.hidden
    for (const [id, entry] of current.map) {
      if (!entry.meshes.length) continue
      const within = (owner: string | null) => owner === id || (owner !== null && entry.ancestors.includes(owner))
      const visible = (!next.isolation || within(next.isolation.id)) &&
        !hidden.has(id) && !entry.ancestors.some(parent => hidden.has(parent))
      if (visible) shown.add(id)
      for (const mesh of entry.meshes) {
        if (visible) mesh.layers.enable(0)
        else mesh.layers.disable(0)
        if (visible && within(next.selected)) {
          originals.set(mesh, mesh.material)
          mesh.material = Array.isArray(mesh.material) ? mesh.material.map(highlight) : highlight(mesh.material)
        }
      }
    }
    if (outline && renderer.clippingPlanes.length) outlineDirty = true
    if (explosionChanged) {
      stage = next.explosion ? currentBox() : current.box.clone()
      helpers()
      fit()
    }
    invalidate()
  }

  function helpers() {
    axes.visible = axesOn && Boolean(current)
    grid.visible = gridOn && Boolean(current)
    if (current) {
      const bounds = stage
      const span = bounds.getSize(new Vector3()).length()
      grid.position.copy(bounds.getCenter(new Vector3()))
      grid.position.y = bounds.min.y - span * 0.065
      grid.scale.setScalar(span * 2.7)
      axes.position.copy(grid.position)
      axes.position.x -= span * 0.62
      axes.position.z += span * 0.33
      axes.scale.setScalar(span * 0.24)
    }
    invalidate()
  }

  function unload() {
    annotationLayer.unbind()
    guideBounds = null
    renderer.clippingPlanes = []
    if (outline) outline.visible = false
    outlineWork = undefined
    loadAbort?.abort()
    loadAbort = null
    loadingProduct = null
    pending = null
    cancelAnimationFrame(readyFrame)
    readyFrame = 0
    loadTimings = null
    controls.enabled = false
    if (!current) return
    const started = performance.now()
    restoreHighlight()
    current.root.removeFromParent()
    const before = { ...renderer.info.memory }
    const events = releaseScene(current.model.scenes, highlighted.values())
    highlighted.clear()
    current = null
    stage.makeEmpty()
    shown.clear()
    display = initialDisplay()
    renderer.renderLists.dispose()
    lastRelease = { events, before, after: { ...renderer.info.memory }, programs: renderer.info.programs?.length ?? 0,
      durationMs: performance.now() - started }
    helpers()
  }

  async function open(product: Product) {
    unload()
    drawTimes = []
    lastFps = 0
    if (lost) {
      loadingProduct = product
      return
    }
    const abort = new AbortController()
    loadAbort = abort
    loadingProduct = product
    callbacks.progress(null)
    try {
      const progress = (value: number | null) => {
        if (!abort.signal.aborted) callbacks.progress(value)
      }
      const { model, manifest, bytes, transfer, parse, started } = await loadProduct(product, abort.signal, progress)
      if (abort.signal.aborted) {
        releaseScene(model.scenes)
        return
      }
      let binding: BoundModel
      try {
        binding = bindModel(model, manifest, bytes)
      } catch (error) {
        releaseScene(model.scenes)
        throw error
      }
      loadingProduct = null
      current = binding
      annotationLayer.bind(binding)
      scene.add(current.root)
      stage = current.box.clone()
      pending = { transfer, parse, started }
      helpers()
      apply(initialDisplay())
      setView('iso')
      invalidate()
    } catch (error) {
      if (abort.signal.aborted) return
      unload()
      callbacks.error(error instanceof ViewerError ? error.message : '三维场景初始化失败，请重试。')
    }
  }

  function pick(x: number, y: number) {
    if (!current) return null
    const rect = canvas.getBoundingClientRect()
    raycaster.setFromCamera(new Vector2((x - rect.left) * 2 / rect.width - 1, 1 - (y - rect.top) * 2 / rect.height), camera)
    const hits = raycaster.intersectObjects([...current.meshOwner.keys()].filter(mesh =>
      shown.has(current!.meshOwner.get(mesh)!)), false)
    const visible = hits.find(hit => renderer.clippingPlanes.every(plane => plane.distanceToPoint(hit.point) >= 0))
    return visible ? current.meshOwner.get(visible.object as Mesh) ?? null : null
  }

  const events = new AbortController()
  const eventOptions = { signal: events.signal }
  canvas.addEventListener('pointerdown', event => {
    pointer = event.isPrimary && event.button === 0 ? { id: event.pointerId, x: event.clientX, y: event.clientY } : null
  }, eventOptions)
  canvas.addEventListener('pointerup', event => {
    if (!lost && pointer?.id === event.pointerId && Math.hypot(pointer.x - event.clientX, pointer.y - event.clientY) < 4) {
      callbacks.select(pick(event.clientX, event.clientY))
    }
    pointer = null
  }, eventOptions)
  canvas.addEventListener('pointercancel', () => { pointer = null }, eventOptions)
  canvas.addEventListener('webglcontextlost', event => {
    event.preventDefault()
    lost = true
    controls.enabled = false
    cancelAnimationFrame(raf)
    raf = 0
    if (loadingProduct) loadAbort?.abort()
    callbacks.context(true)
  }, eventOptions)
  canvas.addEventListener('webglcontextrestored', () => {
    if (dead) return
    lost = false
    lossExtension = renderer.getContext().getExtension('WEBGL_lose_context')
    controls.enabled = Boolean(current)
    callbacks.context(false)
    if (loadingProduct) void open(loadingProduct)
    invalidate()
  }, eventOptions)
  controls.addEventListener('change', invalidate)
  const freeView = () => {
    if (view === null) return
    view = null
    callbacks.view(null)
  }
  controls.addEventListener('start', freeView)
  const observer = new ResizeObserver(resize)
  observer.observe(host)
  resize()

  function dispose() {
    if (dead) return
    dead = true
    unload()
    events.abort()
    controls.removeEventListener('change', invalidate)
    controls.removeEventListener('start', freeView)
    controls.dispose()
    observer.disconnect()
    cancelAnimationFrame(raf)
    clearTimeout(fpsTimer)
    axes.dispose()
    grid.dispose()
    if (outline) { outline.geometry.dispose(); outline.material.dispose() }
    environment?.dispose()
    scene.environment = null
    renderer.dispose()
    if (!renderer.getContext().isContextLost()) renderer.forceContextLoss()
    scene.clear()
    canvas.remove()
  }

  function diagnostics() {
    const gl = renderer.getContext()
    const gpu = gl.getExtension('WEBGL_debug_renderer_info')
    return {
      lost, contextAvailable: Boolean(lossExtension), drawCount, drawTimes: [...drawTimes], loadTimings,
      gpu: gpu ? gl.getParameter(gpu.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      memory: { ...renderer.info.memory }, programs: renderer.info.programs?.length ?? 0,
      render: { ...renderer.info.render }, glError: gl.getError(),
      modelRoots: scene.children.filter(o => o === current?.root).length,
      sceneChildren: scene.children.length,
      rootChildren: current?.root.children.length ?? 0,
      meshCount: current?.meshOwner.size ?? 0, shown: [...shown],
      selected: display.selected, hidden: [...display.hidden], isolated: display.isolation?.id ?? null,
      guideSection: renderer.clippingPlanes.length ? guidePlane.constant : null,
      guideContourSegments: outline?.visible ? outline.geometry.getAttribute('position').count / 2 : 0,
      explosion: display.explosion, highlights: [...originals.keys()].map(mesh => current?.meshOwner.get(mesh)),
      highlightCache: highlighted.size, lastRelease,
      camera: camera.position.toArray(), target: controls.target.toArray(),
      axes: axes.visible, grid: grid.visible,
      matrices: Object.fromEntries([...(current?.map ?? [])].map(([id, b]) => [id, b.object.matrixWorld.toArray()])),
      projected: stage.isEmpty() ? [] : corners(stage).map(p => p.project(camera).toArray()),
      info: current?.info ?? null,
    }
  }
  const changeContext = (restore: boolean) => {
    if (restore) lossExtension?.restoreContext()
    else lossExtension?.loseContext()
  }
  return { open, unload, dispose, setView, focus, apply, fit, diagnostics, pick, changeContext, setGuidedView, projectGuide, setGuideSection, setGuideDirection,
    resetCamera: () => setView('iso'),
    helpers: (axes: boolean, grid: boolean) => { axesOn = axes; gridOn = grid; helpers() } }
}

export type Runtime = ReturnType<typeof createRuntime>

