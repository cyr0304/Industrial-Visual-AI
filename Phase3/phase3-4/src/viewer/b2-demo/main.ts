import { createViewer, type InteractionState, type ViewerRuntime } from '@bv02/src/components/ProductViewer/runtime'
import { parseProduct, type Part } from '@bv02/src/config/product'
import productConfig from '@bv02/public/products/bv02-b2.json'
import { resultMedia } from './media'
import { mountExpansion } from './expansion'

const node = <T extends HTMLElement>(id: string) => document.getElementById(id) as T
const all = (selector: string) => Array.from(document.querySelectorAll<HTMLButtonElement>(selector))
const canvas = node<HTMLDivElement>('canvas-host')
const film = node<HTMLVideoElement>('film')
const status = node('asset-status')
const media = resultMedia(film, canvas, node('model-tools'), node('film-footer'))
const viewportLabel = node('viewport-label')
const range = node<HTMLInputElement>('travel')
const guideNext = node<HTMLButtonElement>('guide-next')
const filmToggle = node<HTMLButtonElement>('film-toggle')
const play = node<HTMLButtonElement>('play-motion')

const guide = [
  '从手轮开始。手轮把旋转传给阀体上方的蜗轮箱。',
  '观察剖面里的球芯。球芯通孔与阀体流道对齐时，球阀处于开启位置。',
  '拖动滑块查看部件间距，也可在模型或下方清单点选部件。',
]
type Chapter = { label: string; clock: string; time: number; travel: number; detail: string }
let chapters: Chapter[] = []
const product = parseProduct(productConfig, 'BV02-B2')
let mode = 'guide'
let guideStep = 0
let chapter = 0
let showFilm = false
let runtime: ViewerRuntime | undefined
let ready = false
let movieMatches = false
let modelMatches = false
let selection: Part | null = null
let currentTravel = 0
let sectionStatus = 'none'
let modelError = ''
const canExpand = () => ready && product.capabilities.explodedView
const paintExpansion = mountExpansion(node('b2-expansion'), '展开与复原',
  value => runtime?.setExplosion(value / 100), () => runtime?.reset())

function buttonState(selector: string, prop: 'step' | 'chapter' | 'modeChoice', value: string) {
  for (const button of all(selector)) button.setAttribute('aria-pressed', String(button.dataset[prop] === value))
}

function showStatus() {
  if (!ready || showFilm) return
  status.textContent = sectionStatus === 'loading' ? '正在准备剖面' : sectionStatus === 'unavailable' ? '剖面加载失败' : ''
}

function updateState(state: InteractionState) {
  currentTravel = state.travel
  sectionStatus = state.sectionMode
  canvas.dataset.section = state.sectionMode
  canvas.dataset.explosion = String(state.explode)
  canvas.dataset.travel = String(state.travel)
  paintExpansion(Math.round(state.explode * 100))
  if (mode === 'film' && !showFilm) {
    viewportLabel.textContent = state.travel === chapters[chapter].travel ? '章节对应的三维姿态' : '传动与流道剖视'
  }
  range.value = String(Math.round(state.travel * 100))
  node('range-output').textContent = `${range.value}%`
  node('turns').textContent = `${(state.travel * (state.input?.maxTurns ?? 4)).toFixed(2)} 圈`
  node('degrees').textContent = `${Math.round(state.angle)}°`
  play.textContent = state.playing ? '暂停演示' : state.travel >= 1 ? '演示开启' : '演示关闭'
  showStatus()
}

function showSelection(part: Part | null) {
  selection = part
  node<HTMLButtonElement>('clear-result-selection').disabled = !part
  const detail = node('part-detail')
  detail.hidden = !part || mode !== 'guide' || guideStep !== 2
  detail.textContent = part ? `${part.bomId} ${part.displayName} · ${part.description ?? ''}` : ''
  for (const button of all('[data-part]')) button.setAttribute('aria-pressed', String(part?.partId === button.dataset.part))
}

function updateGuide() {
  buttonState('[data-step]', 'step', String(guideStep))
  node('guide-detail').textContent = guideStep === 2 && !canExpand() ? '' : guide[guideStep]
  node('guide-parts').hidden = guideStep !== 2
  guideNext.hidden = guideStep === 2
  node('b2-expansion').hidden = guideStep !== 2 || !canExpand()
  const unavailable = node('b2-expansion-unavailable')
  unavailable.hidden = guideStep !== 2 || canExpand()
  unavailable.textContent = modelError ? '模型或展开配置加载失败，当前无法展开。'
    : ready ? '当前模型没有已核实的展开配置。' : '正在准备展开配置…'
  showSelection(selection)
}

function updateChapter() {
  buttonState('[data-chapter]', 'chapter', String(chapter))
  node('chapters').hidden = !movieMatches
  node('film-detail').textContent = movieMatches ? '影片中，' + chapters[chapter].detail : '影片章节暂不可定位，可直接播放。'
}

function pose() {
  if (!ready || showFilm || !runtime) return
  runtime.reset()
  if (mode === 'guide') {
    if (guideStep === 0) runtime.select('B225')
    if (guideStep === 1) {
      runtime.setSection('cutaway')
      runtime.select('B206')
    }
    if (guideStep === 2 && canExpand()) runtime.setExplosion(1)
  } else {
    runtime.setSection('cutaway')
    if (mode === 'film' && modelMatches) runtime.setTravel(chapters[chapter].travel)
  }
}

function setMedia() {
  media.showFilm(showFilm, ready)
  node('motion-controls').hidden = mode !== 'section' && (mode !== 'film' || showFilm)
  filmToggle.textContent = showFilm ? (modelMatches ? '在三维中查看' : '回到三维') : '回到影片'
  viewportLabel.textContent = showFilm ? '开启与关闭 · 影片' : mode === 'film' ? '章节对应的三维姿态' :
    mode === 'section' || guideStep === 1 ? '传动与流道剖视' : guideStep === 2 ? '爆炸装配' : '整机视角'
  status.textContent = showFilm ? '' : modelError || (ready ? '' : '正在准备 B2 模型')
  showStatus()
}

function openFilm() {
  media.open('/videos/b2-operation.mp4', {
    captions: '/captions/b2-operation.vtt', time: movieMatches ? chapters[chapter].time : undefined,
  })
}

function setMode(value: string) {
  runtime?.pauseValve()
  mode = value
  showFilm = mode === 'film'
  buttonState('[data-mode-choice]', 'modeChoice', mode)
  for (const panel of document.querySelectorAll<HTMLElement>('[data-panel]')) panel.hidden = panel.dataset.panel !== mode
  updateGuide()
  updateChapter()
  setMedia()
  if (showFilm) openFilm()
  else pose()
}

function setGuideStep(value: number) {
  guideStep = value
  updateGuide()
  setMedia()
  pose()
}

for (const button of all('[data-mode-choice]')) button.addEventListener('click', () => setMode(button.dataset.modeChoice!))
for (const button of all('[data-step]')) button.addEventListener('click', () => setGuideStep(Number(button.dataset.step)))
for (const button of all('[data-part]')) button.addEventListener('click', () => runtime?.select(button.dataset.part!))
for (const button of all('[data-travel]')) button.addEventListener('click', () => runtime?.setTravel(Number(button.dataset.travel)))
function mountChapters() {
  const group = node('chapters')
  for (const [index, item] of chapters.entries()) {
    const button = document.createElement('button')
    button.type = 'button'
    button.dataset.chapter = String(index)
    const label = document.createElement('span')
    label.textContent = item.label
    const time = document.createElement('time')
    time.textContent = item.clock
    button.append(label, time)
    button.addEventListener('click', () => {
      chapter = index
      updateChapter()
      if (showFilm) { film.pause(); openFilm() }
      else pose()
    })
    group.append(button)
  }
}
guideNext.addEventListener('click', () => setGuideStep((guideStep + 1) % guide.length))
range.addEventListener('input', () => runtime?.setTravel(Number(range.value) / 100))
play.addEventListener('click', () => {
  if (play.textContent === '暂停演示') runtime?.pauseValve()
  else runtime?.playValve(currentTravel >= 1 ? 0 : 1)
})
filmToggle.addEventListener('click', () => {
  if (showFilm && !modelMatches) { setMode('guide'); return }
  showFilm = !showFilm
  setMedia()
  if (showFilm) openFilm()
  else pose()
})
film.addEventListener('timeupdate', () => {
  if (!showFilm || !movieMatches || film.paused) return
  let next = 0
  for (const [index, item] of chapters.entries()) if (item.time <= film.currentTime) next = index
  if (next === chapter) return
  chapter = next
  updateChapter()
})
film.addEventListener('error', () => { if (showFilm) status.textContent = '此浏览器无法播放影片' })
node('reset-view').addEventListener('click', () => { runtime?.setView('hero'); runtime?.fit() })
node('result-model-group').hidden = false
node('clear-result-selection').addEventListener('click', () => runtime?.select(null))

setMode('guide')
void fetch('./guide.json').then(response => response.ok ? response.json() : null).then(config => {
  movieMatches = config?.videoMatches === true && Array.isArray(config.chapters) && config.chapters.length > 0
  modelMatches = movieMatches && config.modelMatches === true
  if (config?.videoAvailable === false) {
    all('[data-mode-choice="film"]')[0].hidden = true
    node('b2-no-film').hidden = false
    if (mode === 'film') setMode('guide')
  }
  if (movieMatches) { chapters = config.chapters; mountChapters() }
  updateChapter()
  setMedia()
  if (showFilm && movieMatches) openFilm()
}).catch(() => {})
try {
  runtime = createViewer(canvas, product, {
    onReady() {
      ready = true
      canvas.dataset.ready = 'true'
      for (const button of all('[data-model-control]')) button.disabled = false
      range.disabled = false
      updateGuide()
      setMedia()
      pose()
    },
    onProgress() {}, onHover() {}, onViewChange() {},
    onState: updateState,
    onSelection: showSelection,
    onError(message) {
      ready = false
      modelError = /\p{Script=Han}/u.test(message) ? message : 'B2 模型或配置加载失败。'
      delete canvas.dataset.ready
      updateGuide()
      setMedia()
    },
  })
  if (location.hostname === '127.0.0.1' && new URLSearchParams(location.search).get('qa') === '1') {
    Object.assign(window, { b2ResultDiagnostics: runtime.diagnostics })
  }
  void runtime.start()
} catch {
  modelError = '三维画布初始化失败，请在支持 WebGL 2 的浏览器中打开。'
  updateGuide()
  setMedia()
}
