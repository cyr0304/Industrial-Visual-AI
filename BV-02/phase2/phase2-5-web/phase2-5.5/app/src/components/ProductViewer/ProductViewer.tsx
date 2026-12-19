import { useLayoutEffect, useRef, useState } from 'react'
import { capabilityLabels, views, viewLabels, type Part, type ProductAdapter, type View } from '../../config/product'
import type { SectionPreset } from '../../config/interaction'
import { createViewer, type Selection, type ViewerRuntime } from './runtime'
import { Bom, matchesPart, PartDetails } from './Bom'
import { Controls, initialInteraction } from './Controls'

type Status = { kind: 'loading' } | { kind: 'ready' } | { kind: 'error'; message: string }

declare global {
  interface Window {
    bv02ViewerDiagnostics?: ViewerRuntime['diagnostics']
    bv02PartAt?: ViewerRuntime['partAt']
  }
}

export function ProductViewer({ product, onRetry }: { product: ProductAdapter; onRetry: () => void }) {
  const host = useRef<HTMLDivElement>(null)
  const runtime = useRef<ViewerRuntime | null>(null)
  const [status, setStatus] = useState<Status>({ kind: 'loading' })
  const [progress, setProgress] = useState<number | null>(null)
  const [view, setView] = useState<View | null>('hero')
  const [selection, setSelection] = useState<Selection | null>(null)
  const [hovered, setHovered] = useState<Selection | null>(null)
  const [parts, setParts] = useState<Part[]>([])
  const [sections, setSections] = useState<SectionPreset[]>([])
  const [query, setQuery] = useState('')
  const [assembly, setAssembly] = useState('')
  const [interaction, setInteraction] = useState(initialInteraction)

  useLayoutEffect(() => {
    let instance: ViewerRuntime
    const qa = new URLSearchParams(location.search).has('qa') && location.hostname === '127.0.0.1'
    function release() {
      if (runtime.current !== instance) return
      runtime.current = null
      delete window.bv02ViewerDiagnostics
      delete window.bv02PartAt
      instance.dispose()
    }

    try {
      instance = createViewer(host.current!, product, {
        onProgress: setProgress,
        onDisposed: qa ? result => window.dispatchEvent(new CustomEvent('bv02-release', { detail: result })) : undefined,
        onReady: (records, presets) => {
          setParts(records)
          setSections(presets)
          setStatus({ kind: 'ready' })
        },
        onError: message => {
          setStatus({ kind: 'error', message })
          setSelection(null)
          setHovered(null)
          queueMicrotask(release)
        },
        onSelection: part => {
          setSelection(part)
          if (part) {
            setQuery(current => matchesPart(part, current) ? current : '')
            setAssembly(current => current && current !== part.assembly ? '' : current)
          }
        },
        onHover: setHovered,
        onState: setInteraction,
        onViewChange: setView,
      })
    } catch {
      setStatus({ kind: 'error', message: '无法初始化 WebGL。请检查浏览器是否支持 WebGL 2，再重试。' })
      return
    }
    runtime.current = instance
    if (qa) {
      window.bv02ViewerDiagnostics = instance.diagnostics
      window.bv02PartAt = instance.partAt
    }
    void instance.start()
    return release
  }, [product])

  const ready = status.kind === 'ready'

  return <>
    <div className="product">
      <div><p className="product-id">{product.id}</p><p className="product-name">{product.name}</p></div>
      <p className="description">{product.description}</p>
      <p className="scope">概念可视化</p>
    </div>
    <div className="layout">
      {product.capabilities.bomInspector && <Bom bomCount={product.bomCount} parts={parts} ready={ready} query={query} assembly={assembly} selected={selection?.partId ?? null}
        onQuery={setQuery} onAssembly={setAssembly} onSelect={id => runtime.current?.select(id)} />}
      <section className="viewer" aria-label="产品三维查看器">
        <div className="viewer-bar">
          <div className="view-tabs" role="group" aria-label="预设视角">
            {views.map(item => <button key={item} disabled={!ready} aria-pressed={ready && view === item}
              onClick={() => runtime.current?.setView(item)}>{viewLabels[item]}</button>)}
          </div>
          <div className="view-actions" role="group" aria-label="摄影机控制">
            <button disabled={!ready} onClick={() => runtime.current?.setView('hero')}>重置视角</button>
            <button disabled={!ready} onClick={() => runtime.current?.fit()}>适配模型</button>
            <button disabled={!ready} onClick={() => runtime.current?.reset()}>重置交互</button>
          </div>
        </div>
        <div className="stage" data-status={status.kind}>
          <div className="canvas-host" ref={host} />
          {status.kind === 'loading' && <div className="stage-feedback" role="status">
            <span className="loader" aria-hidden="true" />正在加载三维模型…
            <span>{product.name}{progress === 100 ? ' · 正在校验并准备场景…' : ''}</span>
            <progress aria-label="三维模型下载进度" max={100} value={progress ?? undefined} />
            {progress !== null && <small>下载 {progress}%</small>}
          </div>}
          {status.kind === 'error' && <div className="stage-feedback" role="alert">
            <div className="message"><h2>无法加载三维模型</h2><p>{status.message}</p>
              <button onClick={onRetry}>重试</button></div>
          </div>}
        </div>
        <div className="viewer-footer">
          <span className="viewer-state"><i data-ready={ready} />{ready ? '模型已加载' : status.kind === 'error' ? '加载失败' : '加载中'}</span>
          {hovered && <span className="hovered" data-testid="hovered-part">{hovered.displayName}</span>}
          <span className="interaction interaction-mouse">拖动旋转 <b>·</b> 滚轮缩放 <b>·</b> 右键拖动平移</span>
          <span className="interaction interaction-touch">单指旋转 <b>·</b> 双指缩放或平移</span>
        </div>
        <Controls capabilities={product.capabilities} runtime={runtime.current} state={interaction} sections={sections} ready={ready} />
      </section>
      <div className="details-stack">
        <PartDetails part={selection} surface={interaction.selectionSurface} onClear={() => runtime.current?.select(null)} />
        <aside className="panel" aria-labelledby="parameters-title">
          <div className="panel-heading"><h2 id="parameters-title">产品参数</h2></div>
          <div className="part-content">
            <p>{product.partCount} 个实体零件 · {product.bomCount} 个料号</p>
            <dl>{Object.entries(product.parameters).map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
            <p>BU 为概念模型坐标单位。</p>
            <h3>支持的功能</h3>
            <ul className="capabilities">{Object.entries(capabilityLabels).filter(([key]) => product.capabilities[key as keyof typeof capabilityLabels])
              .map(([key, label]) => <li key={key}>{label}</li>)}</ul>
          </div>
        </aside>
      </div>
    </div>
  </>
}
