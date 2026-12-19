import type { Capabilities } from '../../config/product'
import type { SectionPreset } from '../../config/interaction'
import type { InteractionState, ViewerRuntime } from './runtime'

export const initialInteraction: InteractionState = {
  explode: 0, travel: 0, angle: 0, travelDegrees: 0, input: null, playing: false, section: null, sectionPosition: 0, sectionMode: 'none', selectionSurface: null,
}

const sectionLabels = {
  solid: '正式剖视网格 · 已封口',
  visual: '实时视觉裁剪 · 切面无封口',
  loading: '正在读取正式剖视网格…',
  fallback: '正式剖视加载失败，当前为无封口的视觉裁剪。',
  none: '观察球芯、阀座和阀体内部。',
  unavailable: '正式剖视加载失败，当前显示完整模型。请关闭剖视后重试。',
  'assembled-only': '正式剖视在复原装配后恢复。',
}

export function Controls({ capabilities, runtime, state, sections, ready }: {
  capabilities: Capabilities; runtime: ViewerRuntime | null; state: InteractionState; sections: SectionPreset[]; ready: boolean
}) {
  const preset = state.section
  const plane = preset?.plane
  const explodePercent = Math.round(state.explode * 100)
  const opening = state.travelDegrees > 0 ? Math.round(100 * (1 - state.angle / state.travelDegrees)) : 100
  const travelPercent = Math.round(state.travel * 100)
  const positionPercent = plane ? Math.round(100 * (state.sectionPosition - plane.position) /
    (state.sectionPosition < plane.position ? plane.position - plane.min : plane.max - plane.position)) : 0

  function moveSection(percent: number) {
    if (!plane) return
    const span = percent < 0 ? plane.position - plane.min : plane.max - plane.position
    runtime?.setSectionPosition(plane.position + span * percent / 100)
  }

  return <div className="tools" role="group" aria-label="结构交互控制">
    <section className="tool" aria-labelledby="explode-heading">
      <div className="tool-title"><h2 id="explode-heading">爆炸视图</h2><span>{explodePercent}%</span></div>
      {!capabilities.explodedView ? <p className="section-mode">爆炸位置尚未接入。</p> : <>
      <input type="range" aria-label="爆炸程度" aria-valuetext={explodePercent + '%'}
        min="0" max="100" value={explodePercent} disabled={!ready}
        onChange={event => runtime?.setExplosion(event.currentTarget.valueAsNumber / 100)} />
      <div className="tool-actions">
        <button disabled={!ready} onClick={() => runtime?.setExplosion(1, true)}>爆炸</button>
        <button disabled={!ready} onClick={() => runtime?.setExplosion(0, true)}>复原装配</button>
      </div></>}
    </section>
    <section className="tool" aria-labelledby="valve-heading">
      <div className="tool-title"><h2 id="valve-heading">阀门操作</h2><span data-testid="opening">当前开度 {opening}%</span></div>
      {!capabilities.mechanicalAnimation ? <p className="section-mode">实时机械运动尚未接入。</p> : <>
      <div className="valve-readout">
        <span>{state.travel === 0 ? '全开' : state.travel === 1 ? '全关' : '转动行程'}</span>
        <span>转角 {state.angle.toFixed(1)}°</span>
      </div>
      {state.input && <p className="section-mode">{state.input.label}行程 {(state.travel * state.input.maxTurns).toFixed(2)} / {state.input.maxTurns} 圈</p>}
      <input type="range" aria-label="开关行程" aria-valuetext={travelPercent + '%'}
        min="0" max="100" value={travelPercent} disabled={!ready}
        onChange={event => runtime?.setTravel(event.currentTarget.valueAsNumber / 100)} />
      <div className="tool-actions">
        <button disabled={!ready} onClick={() => runtime?.playValve(0)}>开启阀门</button>
        <button disabled={!ready} onClick={() => runtime?.playValve(1)}>关闭阀门</button>
        <button disabled={!ready || !state.playing} onClick={() => runtime?.pauseValve()}>暂停</button>
      </div></>}
    </section>
    <section className="tool" aria-labelledby="section-heading">
      <div className="tool-title"><h2 id="section-heading">内部剖视</h2></div>
      {!capabilities.sectionView ? <p className="section-mode">内部剖视尚未接入。</p> : <>
      <p data-testid="section-mode" className="section-mode" role={['fallback', 'unavailable'].includes(state.sectionMode) ? 'status' : undefined}>
        {sectionLabels[state.sectionMode]}
      </p>
      {preset && !plane && <p className="section-mode">{preset.label} · 固定切位</p>}
      {!capabilities.liveClipping && !preset && <p className="section-mode">复原装配后可查看正式剖视。</p>}
      {preset && plane && <div className="section-settings">
        <label>剖切方向
          <select value={preset.id} onChange={event => runtime?.setSection(event.currentTarget.value)}>
            {sections.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
          </select>
        </label>
        <label>切位偏移 <span>{positionPercent}%</span>
          <input type="range" min="-100" max="100" value={positionPercent} aria-label="切位偏移"
            aria-valuetext={positionPercent === 0 ? '预设切位' : positionPercent + '%'}
            onChange={event => moveSection(event.currentTarget.valueAsNumber)} />
        </label>
      </div>}
      <div className="tool-actions">
        <button disabled={!ready || !preset && (!sections.length || !capabilities.liveClipping && state.explode > 0)}
          onClick={() => runtime?.setSection(preset ? null : sections[0].id)}>
          {preset ? '恢复完整模型' : '启用剖视'}
        </button>
        {preset && plane && <button onClick={() => runtime?.setSection(preset.id)}>复位切位</button>}
      </div></>}
    </section>
  </div>
}
