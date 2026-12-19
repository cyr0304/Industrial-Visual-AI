import { createRuntime, type GuideBounds, type GuidePoint, type Runtime, type View } from '../src/runtime'
import type { Manifest, Product } from '../src/types'
import { resultMedia } from './media'
import { mountComplex } from './complex'
import { sourceNodeName, sourceText } from '../src/source-name'
import type { Shot } from './shots'
import { mountVideoVariants, type DisplayMode, type FilmChoice } from './video-variants'
import tabs from './single-tabs.html?raw'
import controls from './single-controls.html?raw'

type Chapter = { label: string; detail: string; time?: number; view: View }
type Feature = { id: string; label: string; detail: string; view: View; anchor: GuidePoint; bounds: GuideBounds }
type Guide = {
  schemaVersion: number; modelSha256: string; chapters: Chapter[]; features: Feature[];
  videoMatches: boolean;
}

declare global {
  interface Window { resultDiagnostics?: Runtime['diagnostics'] }
}

type ResultState = {
  title: string; modelReady: boolean; modelLabel: string; videoUrl: string | null;
  videoLabel: string; diagnosticUrl: string | null; message: string | null; done: boolean;
  display_mode?: DisplayMode | null;
  cad?: { stages: Record<string, { state: string; label: string }>;
    checks: { label: string; state: string }[]; reason?: string | null };
}

const get = <T extends HTMLElement>(id: string) => document.getElementById(id) as T
const navigation = get('result-navigation')
navigation.innerHTML = tabs
const cameraTabs = navigation.querySelector<HTMLElement>('.tabs')!
get('result-controls').innerHTML = controls

const host = get('canvas-host')
const status = get('asset-status')
const switchButton = get<HTMLButtonElement>('switch-media')
const resetButton = get<HTMLButtonElement>('reset-view')
const sectionButton = get<HTMLButtonElement>('single-section-toggle')
const pins = get('result-pins')
const chapterButtons = Array.from(document.querySelectorAll<HTMLButtonElement>('[data-chapter]'))
const film = get<HTMLVideoElement>('film')
const media = resultMedia(film, host, get('model-tools'), get('film-footer'))
const standard: Chapter[] = [
  { label: '整体轮廓', view: 'iso', detail: '拖动模型旋转，或切换标准视角。' },
  { label: '俯视', view: 'top', detail: '从上方查看模型。' },
  { label: '正视', view: 'front', detail: '从正面查看模型。' },
]
let chapters = standard
let guide: Guide | undefined
let task: ResultState | undefined
let mode: DisplayMode | undefined
let preferredFilm: FilmChoice | null = null, openedFilm: FilmChoice | null = null
let videoRail: ReturnType<typeof mountVideoVariants> | undefined
let complex: ReturnType<typeof mountComplex> | undefined

let ready = false
let showingFilm = false
let singleSection = false
let current = 0
let selected: Feature | undefined
let actualView: View | null = null
let runtime: Runtime | undefined
let modelStatus = '正在加载三维模型…'
const markers = new Map<HTMLButtonElement, Feature>()

function paintPins() {
  const visible = !showingFilm && !singleSection && ready && !selected && actualView === chapters[current].view
  for (const [button, feature] of markers) {
    const position = visible && actualView === feature.view ? runtime?.projectGuide(feature.anchor) : undefined
    button.hidden = !position || position[0] < 8 || position[0] > 92 || position[1] < 7 || position[1] > 82 || Math.abs(position[2]) > 1
    if (position) {
      button.style.left = `${position[0]}%`
      button.style.top = `${position[1]}%`
    }
  }
}

function refreshVideoRail() {
  const side = get('result-side')
  if (videoRail) {
    const { panel } = videoRail
    videoRail.setVisible(showingFilm || !task?.modelReady)
    const previewHidden = get('result-layout').hidden
    const parent = previewHidden ? get('result-state') : side
    if (previewHidden) {
      if (panel.parentElement !== parent) parent.append(panel)
    } else if (panel !== parent.firstElementChild) parent.prepend(panel)
    videoRail.setActive(showingFilm ? openedFilm?.url ?? null : null)
  }
  const railVisible = videoRail?.panel.parentElement === side && !videoRail.panel.hidden
  side.hidden = get('result-controls').hidden && get('result-qa').hidden && !railVisible
  if (mode && showingFilm) side.dataset.filmOpen = 'true'
  else delete side.dataset.filmOpen
}

function paint() {
  const chapter = chapters[current]
  for (const [index, button] of chapterButtons.entries()) button.setAttribute('aria-pressed', String(index === current))
  cameraTabs.hidden = showingFilm
  host.dataset.feature = selected?.id ?? ''
  media.showFilm(showingFilm, ready)
  const emptyFilm = showingFilm && !openedFilm
  get('film-empty').hidden = !emptyFilm
  if (emptyFilm) film.hidden = true
  pins.hidden = showingFilm || singleSection
  sectionButton.hidden = Boolean(complex) || !ready || showingFilm
  sectionButton.setAttribute('aria-pressed', String(singleSection))
  const filmLabel = '全面展示'
  get('viewport-label').textContent = showingFilm ? filmLabel : singleSection ? '单体剖视' : (selected ? '局部放大' : '三维视图')
  if (mode && showingFilm) {
    film.setAttribute('aria-label', filmLabel)
    get('film-footer').firstElementChild!.textContent = filmLabel
  }
  if (complex) {
    complex.syncFilm(showingFilm)
    get('result-controls').hidden = showingFilm && !complex.hasShots
  } else {
    get('single-inspect').hidden = showingFilm || singleSection
    get('single-section').hidden = showingFilm || !singleSection
    get('single-film').hidden = true
    get('single-detail-title').textContent = selected?.label ?? chapter.label
    get('single-detail').textContent = (selected?.detail ?? chapter.detail) +
      (!showingFilm && !selected && [...markers.values()].some(item => item.view === chapter.view) ? '点模型标注可放大。' : '')
  }
  if (mode) get('result-controls').hidden = showingFilm || !task?.modelReady
  refreshVideoRail()
  resetButton.disabled = !ready
  resetButton.querySelector('span')!.textContent = selected ? '退出局部查看' : '回正'
  resetButton.title = selected ? '退出局部查看' : '恢复默认观察角度'
  const filmAvailable = Boolean(preferredFilm)
  const canOpenPlaylist = mode && videoRail?.available()
  const hasFilmEntry = filmAvailable || canOpenPlaylist || showingFilm
  get('no-film').hidden = !task || !task.modelReady || Boolean(hasFilmEntry)
  switchButton.hidden = !task?.modelReady || !hasFilmEntry
  switchButton.textContent = showingFilm ? '回到三维' : filmAvailable ? '看主影片' : '查看影片'
  if (mode && !showingFilm && preferredFilm) switchButton.title = preferredFilm.label
  else switchButton.removeAttribute('title')
  status.textContent = showingFilm ? (film.error ? '影片暂时无法播放。' : '') : modelStatus
  paintPins()
}

function showChapter() {
  if (showingFilm) {
    if (openedFilm) media.open(openedFilm.url)
  } else if (ready) runtime?.setGuidedView(chapters[current].view, selected?.bounds ?? null)
}

function openShot(time: number) {
  if (showingFilm && openedFilm) { film.pause(); media.open(openedFilm.url, { time }) }
}

function viewShot(shot: Shot) {
  showingFilm = false
  selected = undefined
  if (shot.view) {
    const index = chapters.findIndex(chapter => chapter.time === shot.time && chapter.view === shot.view)
    if (index >= 0) current = index
  }
  paint()
  if (shot.direction) runtime?.setGuideDirection(shot.direction)
  else if (shot.view) runtime?.setGuidedView(shot.view, null)
}

function applySingleSection() {
  const slider = get<HTMLInputElement>('single-cut')
  const axis = Number(get<HTMLSelectElement>('single-axis').value) as 0 | 1 | 2
  get('single-cut-value').textContent = `${slider.value}%`
  runtime?.setGuideSection(axis, singleSection ? Number(slider.value) / 100 : null)
}

function setSingleSection(active: boolean) {
  singleSection = active
  selected = undefined
  paint()
  showChapter()
  applySingleSection()
}

function chooseChapter(index: number) {
  current = index
  selected = undefined
  paint()
  showChapter()
}

async function read<T>(url: string): Promise<T> {
  const response = await fetch(url, { cache: 'no-store' })
  if (!response.ok) throw new Error('无法读取任务成果。')
  return response.json() as Promise<T>
}

function showTaskState(info: ResultState) {
  get('result-subtitle').textContent = `原文件 · ${info.title}`
  get('result-layout').hidden = !info.modelReady && !preferredFilm
  get('result-state').hidden = info.modelReady || Boolean(preferredFilm)
  get('result-model-state').textContent = info.modelLabel
  get('result-video-state').textContent = preferredFilm ? '新版已就绪' : '尚无核验通过的新版影片'
  const message = get('result-state-message')
  const failed = Object.values(info.cad?.stages ?? {}).find(stage => stage.state === 'FAIL' || stage.state === 'BLOCKED')
  const reason = [info.cad?.reason, info.message].find(value => value && /\p{Script=Han}/u.test(value))
  const failure = failed ? `${failed.label}未通过。` : info.message ? '任务处理未完成。' : ''
  message.textContent = [failure, reason].filter(Boolean).join(' ')
  message.hidden = !message.textContent
  const action = get<HTMLAnchorElement>('result-diagnostic')
  action.hidden = !info.diagnosticUrl
  if (info.diagnosticUrl) action.href = info.diagnosticUrl
  get('result-refresh').hidden = info.done
  get('engineering').hidden = !info.modelReady
  for (const button of chapterButtons) button.hidden = !info.modelReady
  get('result-controls').hidden = !info.modelReady
  const checks = info.cad?.checks ?? []
  const qaStatus = info.cad?.stages?.qa?.state
  const qaPanel = get('result-qa')
  qaPanel.hidden = checks.length === 0
  if (!info.modelReady && checks.length) get('result-state').append(qaPanel)
  else if (info.modelReady && qaPanel.parentElement !== get('result-side')) get('result-side').append(qaPanel)
  get('qa-checks').replaceChildren()
  get('qa-state').textContent = qaStatus === 'PASS' ? '已通过' : '未通过'
  for (const check of checks) {
    const name = document.createElement('dt')
    const state = document.createElement('dd')
    name.textContent = check.label
    state.dataset.state = check.state
    state.textContent = check.state === 'PASS' ? '通过' : '未通过'
    get('qa-checks').append(name, state)
  }
}

export async function startUploadedResults(taskId: string) {
  try {
    task = await read<ResultState>('./result.json')
    mode = task.display_mode === 'unified' ? 'unified' : 'standard'
    const resultsView = get('results-view')
    if (mode) resultsView.dataset.displayMode = mode
    videoRail = mountVideoVariants(get('result-side'), taskId, {
      mode,
      onPrimary: choice => {
        preferredFilm = choice
        if (showingFilm && openedFilm?.url !== choice?.url) {
          openedFilm = choice
          if (choice) media.open(choice.url)
          else { film.pause(); film.removeAttribute('src'); film.load() }
        }
        if(task && !task.modelReady) {
          showingFilm = Boolean(choice); openedFilm = choice
          if(choice) media.open(choice.url)
          showTaskState(task)
        }
      },
      onPlay: choice => {
        if (!task) return
        if (singleSection) { singleSection = false; applySingleSection() }
        openedFilm = choice
        showingFilm = true
        paint()
        showChapter()
        void film.play().catch(() => {})
      },
    }, paint)
    await updateTask(task)
  } catch (error) {
    modelStatus = error instanceof Error ? error.message : '无法加载三维模型。'
    paint()
  }
}

async function followModel() {
  try { await updateTask(await read<ResultState>('./result.json')) }
  catch { window.setTimeout(followModel, 3000) }
}

async function updateTask(info: ResultState) {
  task = info
  showTaskState(task)
  if (!task.modelReady) {
    showingFilm = Boolean(preferredFilm); openedFilm = preferredFilm
    paint()
    showChapter()
    if (mode && !task.done) window.setTimeout(followModel, 2500)
    return
  }
  try {
    paint()
    const [products, configuration] = await Promise.all([
      read<Product[]>('./products.json'), read<Guide>('./guide.json').catch(() => undefined),
    ])
    const product = products[0]
    if (!product?.model || !product.manifest) throw new Error('当前任务没有可打开的三维模型。')
    guide = configuration?.schemaVersion === 1 ? configuration : undefined
    const manifest = await read<Manifest>('./cad/scene-manifest.json')
    const definitions = new Map(manifest.definitions.map(item => [item.xde_label, item]))
    const single = manifest.nodes.length === 1 && manifest.nodes[0].kind === 'source_solid'
    const manifestTitle = manifest.display_title?.trim()
    const modelTitle = manifestTitle && !manifestTitle.startsWith('本地 CAD 模型')
      ? manifestTitle : task.title.replace(/\.(?:step|stp)$/i, '')
    get('results-view').dataset.resultsMode = single ? 'single' : 'task'
    get('result-title').textContent = modelTitle
    if (single) {
      const node = manifest.nodes[0]
      get('result-title').textContent = sourceNodeName(node, definitions.get(node.definition_id ?? '')) || modelTitle
      get('result-subtitle').textContent = `单体零件 · 1 个实体 · 原文件 ${task.title}`
    }
    const grouped = manifest.nodes.some(item => item.kind === 'derived_solid')
    const assembled = manifest.nodes.some(item => item.kind === 'assembly')
    const parts = manifest.nodes.filter(item => item.solid_id && item.kind === (grouped ? 'derived_solid' : 'source_solid'))
    const hasComplex = parts.length > 1 && (grouped || assembled)
    get('single-expansion-note').textContent = single || parts.length === 1
      ? '当前模型仅有一个实体，无法展开。' : '缺少可独立分离的部件数据，无法展开。'
    if (hasComplex) {
      const assemblyTitle = sourceText(manifest.definitions.find(item => item.kind === '装配定义')?.source_name)
      get('result-title').textContent = assemblyTitle || modelTitle
      get('result-subtitle').textContent = `${grouped ? '几何分组' : '源装配'} · ${parts.length} 个${grouped ? '几何实体' : '零件实例'} · 原文件 ${task.title}`
      get('results-view').dataset.resultsMode = 'complex'
    }
    if (guide && guide.modelSha256 === manifest.artifacts?.glb?.sha256) {
      chapters = guide.chapters
      chapterButtons[1].textContent = '俯视孔槽'
      chapterButtons[2].textContent = '正视侧面'
      for (const feature of guide.features) {
        const button = document.createElement('button')
        button.type = 'button'
        button.textContent = feature.label
        button.hidden = true
        button.addEventListener('click', () => {
          selected = feature
          paint()
          showChapter()
          resetButton.focus({ preventScroll: true })
        })
        markers.set(button, feature)
        pins.append(button)
      }
    }
    if (hasComplex) {
      complex = mountComplex(get('result-controls'), parts, definitions, grouped, [], () => runtime, openShot, viewShot)
    }
    paint()
    runtime = createRuntime(host, {
      progress: () => {},
      ready: info => {
        ready = true
        modelStatus = ''
        host.dataset.ready = 'true'
        complex?.setExpansionAvailable(info.canExpand)
        runtime?.helpers(false, false)
        paint()
        showChapter()
      },
      error: message => { ready = false; delete host.dataset.ready; modelStatus = message; paint() },
      context: lost => { modelStatus = lost ? '图形上下文中断，正在等待恢复。' : ''; paint() },
      select: id => complex?.selectPart(id), frames: () => {}, memory: paintPins,
      view: view => { actualView = view; host.dataset.view = view ?? 'custom'; paintPins() },
    }, { studio: Boolean(complex), contour: !complex })
    if (location.hostname === '127.0.0.1' && new URLSearchParams(location.search).get('qa') === '1') {
      window.resultDiagnostics = runtime.diagnostics
    }
    await runtime.open(product)
  } catch (error) {
    modelStatus = error instanceof Error ? error.message : '无法加载三维模型。'
    paint()
  }
}

for (const [index, button] of chapterButtons.entries()) button.addEventListener('click', () => chooseChapter(index))
resetButton.addEventListener('click', () => chooseChapter(selected ? current : 0))
get('result-refresh').addEventListener('click', () => location.reload())
sectionButton.addEventListener('click', () => setSingleSection(!singleSection))
get('single-section-exit').addEventListener('click', () => setSingleSection(false))
get('single-axis').addEventListener('change', applySingleSection)
get('single-cut').addEventListener('input', applySingleSection)
switchButton.addEventListener('click', () => {
  if (singleSection) { singleSection = false; applySingleSection() }
  if (!showingFilm && mode) {
    if (!preferredFilm && !videoRail?.available()) return
    openedFilm = preferredFilm
  }
  showingFilm = !showingFilm
  if (!showingFilm) openedFilm = null
  paint()
  showChapter()
})
film.addEventListener('error', paint)
paint()
