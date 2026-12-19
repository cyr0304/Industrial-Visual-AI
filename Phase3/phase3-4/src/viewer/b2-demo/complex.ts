import { initialDisplay, type Runtime } from '../src/runtime'
import { mountShots, type Shot } from './shots'
import { sourceNodeName } from '../src/source-name'
import type { Definition, ManifestNode } from '../src/types'
import controls from './complex-controls.html?raw'
import { mountExpansion } from './expansion'

export function mountComplex(
  parent: HTMLElement, parts: ManifestNode[], definitions: ReadonlyMap<string, Definition>, grouped: boolean, shots: Shot[],
  getRuntime: () => Runtime | undefined, openShot: (time: number) => void, viewShot: (shot: Shot) => void,
) {
  parent.innerHTML = controls
  const get = <T extends HTMLElement>(id: string) => document.getElementById(id) as T
  const choice = get<HTMLSelectElement>('complex-item')
  const focus = get<HTMLButtonElement>('complex-focus')
  const isolate = get<HTMLButtonElement>('complex-isolate')
  const axis = get<HTMLSelectElement>('complex-axis')
  const slider = get<HTMLInputElement>('complex-cut')
  const steps = Array.from(parent.querySelectorAll<HTMLButtonElement>('[data-guide-step]'))
  const guideButton = get<HTMLButtonElement>('complex-guide-button')
  const openSplit = get<HTMLButtonElement>('complex-open-split')
  const sectionButton = get<HTMLButtonElement>('complex-section-button')
  const clear = get<HTMLButtonElement>('clear-result-selection')
  const partLabel = grouped ? '几何实体' : '零件'
  get('result-model-group').hidden = false
  let canExpand = false
  let section = false
  let isolated = false
  let film = false
  let step = 0
  let expansion = 0
  const paintExpansion = mountExpansion(get('complex-explosion'), grouped ? '几何实体展开' : '展开与复原',
    updateExpansion, () => {
      choice.value = ''
      isolated = false
      updateExpansion(0)
      getRuntime()?.setView('iso')
    })

  get('complex-guide-title').textContent = grouped ? '几何实体导览' : '装配导览'
  openSplit.textContent = grouped ? '几何展开' : '展开模型'
  get('complex-inspect-label').textContent = grouped ? '逐个查看实体' : '逐件查看'
  get('complex-third-label').textContent = grouped ? '几何实体展开' : '展开复原'
  get('complex-third-hint').textContent = grouped ? '调节实体间距' : '调节零件分离程度'
  const instances = new Map<string, number>()
  get('complex-item-label').textContent = '选择' + partLabel
  choice.append(new Option('选择' + partLabel, ''))
  for (const [index, part] of parts.entries()) {
    const fallback = part.display_name || `${partLabel} ${String(index + 1).padStart(2, '0')}`
    const name = sourceNodeName(part, definitions.get(part.definition_id ?? ''))
    if (!name) choice.append(new Option(fallback, part.id))
    else {
      const count = (instances.get(name) ?? 0) + 1
      instances.set(name, count)
      choice.append(new Option(count > 1 ? `${name} · 实例 ${count}` : name, part.id))
    }
  }
  const descriptions = [
    grouped ? `${parts.length} 个几何实体。旋转看整体结构。` : `${parts.length} 个零件实例。先观察整体，再检查单件和相对位置。`,
    grouped ? '从清单或模型选中实体，即可定位或单独观察。' : '从清单或模型选中零件，即可定位或单独观察。',
    grouped ? '源文件未提供装配树。拖动滑块查看几何实体间距。' : '拖动滑块查看零件的空间分离示意。',
  ]

  function applySelection() {
    const selected = choice.value || null
    focus.disabled = isolate.disabled = !selected
    clear.disabled = !selected
    isolate.setAttribute('aria-pressed', String(isolated && Boolean(selected)))
    getRuntime()?.apply({ ...initialDisplay(), selected, explosion: expansion,
      isolation: isolated && selected ? { id: selected, hidden: new Set() } : null,
    })
  }

  function applySection() {
    const direction = Number(axis.value) as 0 | 1 | 2
    get('complex-cut-value').textContent = `${slider.value}%`
    getRuntime()?.setGuideSection(direction, section && !film ? Number(slider.value) / 100 : null)
  }

  function paint() {
    get('complex-modes').hidden = film
    get('complex-guide').hidden = film || section
    get('complex-section').hidden = film || !section
    get('complex-film').hidden = !film || !shots.length
    get('complex-inspect').hidden = film || (!section && step === 0)
    get('complex-explosion').hidden = step !== 2 || !canExpand
    get('complex-expansion-note').hidden = canExpand
    openSplit.hidden = steps[2].hidden = !canExpand
    get('complex-guide-detail').textContent = descriptions[step]
    for (const [index, button] of steps.entries()) button.setAttribute('aria-pressed', String(index === step))
    guideButton.setAttribute('aria-pressed', String(!section && step !== 2))
    openSplit.setAttribute('aria-pressed', String(!section && step === 2))
    sectionButton.setAttribute('aria-pressed', String(section))
  }

  function setMode(next: boolean) {
    section = next
    step = 0
    expansion = 0
    paintExpansion(0)
    choice.value = ''
    isolated = false
    applySelection()
    applySection()
    paint()
  }

  function selectPart(id: string | null) {
    if (!film && parts.some(part => part.id === id)) {
      if (!section && step === 0) step = 1
      paint()
      choice.value = id ?? ''
      isolated = false
      applySelection()
    }
  }

  function updateExpansion(value: number) {
    expansion = value / 100
    paintExpansion(value)
    applySelection()
  }

  for (const [index, button] of steps.entries()) button.addEventListener('click', () => {
    step = index
    isolated = false
    if (step !== 1) choice.value = ''
    if (step === 0) getRuntime()?.setView('iso')
    updateExpansion(step === 2 ? 100 : 0)
    paint()
  })
  openSplit.addEventListener('click', () => {
    setMode(false)
    step = 2
    getRuntime()?.setView('iso')
    updateExpansion(100)
    paint()
  })
  get('complex-exit-section').addEventListener('click', () => setMode(false))
  guideButton.addEventListener('click', () => setMode(false))
  sectionButton.addEventListener('click', () => setMode(true))
  choice.addEventListener('change', () => { isolated = false; applySelection() })
  focus.addEventListener('click', () => { if (choice.value) getRuntime()?.focus(choice.value) })
  isolate.addEventListener('click', () => { isolated = !isolated; applySelection() })
  function clearSelection() { choice.value = ''; isolated = false; applySelection() }
  get('complex-show').addEventListener('click', () => { clearSelection(); getRuntime()?.setView('iso') })
  clear.addEventListener('click', clearSelection)
  axis.addEventListener('change', applySection)
  slider.addEventListener('input', applySection)

  const movie = mountShots(get('complex-film'), shots, openShot, shot => {
    film = false
    setMode(false)
    viewShot(shot)
  })

  paint()
  return {
    hasShots: shots.length > 0,
    setExpansionAvailable: (available: boolean) => { canExpand = available; paint() },
    syncFilm: (show: boolean) => {
      if (film === show) return
      film = show
      applySection()
      paint()
    },
    selectPart,
    seek: movie.seek,
  }
}
