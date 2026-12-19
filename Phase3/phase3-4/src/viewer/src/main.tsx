import { useEffect, useRef, useState, type ComponentProps } from 'react'
import { createRoot } from 'react-dom/client'
import { AssemblyTree } from './Tree'
import { Properties, number } from './Properties'
import { createRuntime, initialDisplay, type Display, type Runtime, type View } from './runtime'
import type { ModelInfo, Product, Timings } from './types'
import './style.css'
import './operation-controls.css'
import './iva-engineering.css'
import { assetUrl, uploadTask } from './load'
import { installExpansionRangeFocus } from './range-focus'

installExpansionRangeFocus()

const views: [View, string][] = [['iso', '等轴测'], ['front', '正视'], ['side', '侧视'], ['top', '俯视']]
type Mode = 'loading' | 'ready' | 'error' | 'empty'
const query = new URLSearchParams(location.search)
const workbench = uploadTask ? '/?task=' + uploadTask : null
const toolPaths = {
  iso: 'm8 1 6 3.5v7L8 15l-6-3.5v-7L8 1Zm0 7 6-3.5M8 8 2 4.5m6 3.5v7',
  front: 'M3 2h10v12H3zM3 11h10', side: 'M4 2h8v12H4zM9 2v12', top: 'M2 3h12v10H2zM2 6h12',
  axes: 'M4 11V2m0 9h10M4 11l-3 3', grid: 'M2 2h12v12H2zM6 2v12M10 2v12M2 6h12m-12 4h12',
  fit: 'M1 5V1h4m6 0h4v4m0 6v4h-4m-6 0H1v-4', reset: 'M4 5H1V2m.4 3A6 6 0 1 1 2 12',
  focus: 'M8 1v3m0 8v3M1 8h3m8 0h3M5 5h6v6H5z', isolate: 'M2 5V2h3m6 0h3v3m0 6v3h-3m-6 0H2v-3M6 6h4v4H6z',
}

function ToolButton({ icon, children, ...props }: ComponentProps<'button'> & { icon?: keyof typeof toolPaths }) {
  return <button type="button" className="tool-button" {...props}>
    {icon && <svg viewBox="0 0 16 16" aria-hidden="true"><path d={toolPaths[icon]}/></svg>}{children}
  </button>
}
declare global {
  interface Window { viewerQA?: Pick<Runtime, 'diagnostics' | 'pick' | 'changeContext'> }
}

function Viewer() {
  const host = useRef<HTMLDivElement>(null)
  const runtime = useRef<Runtime | null>(null)
  const [products, setProducts] = useState<Product[]>([])
  const [productId, setProductId] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [canvasAttempt, setCanvasAttempt] = useState(0)
  const [catalogAttempt, setCatalogAttempt] = useState(0)
  const [mode, setMode] = useState<Mode>('loading')
  const [message, setMessage] = useState('')
  const [progress, setProgress] = useState<number | null>(null)
  const [model, setModel] = useState<ModelInfo | null>(null)
  const [timings, setTimings] = useState<Timings | null>(null)
  const [fps, setFps] = useState<number | null>(null)
  const [gpuResources, setGpuResources] = useState({ geometries: 0, textures: 0 })
  const [lost, setLost] = useState(false)
  const [display, setDisplay] = useState<Display>(initialDisplay)
  const [axes, setAxes] = useState(true)
  const [grid, setGrid] = useState(true)
  const [reveal, setReveal] = useState(0)
  const [treeKey, setTreeKey] = useState(0)
  const [standardView, setStandardView] = useState<View | null>(null)
  const [mobilePane, setMobilePane] = useState<'structure' | 'properties'>('structure')
  const product = products.find(p => p.id === productId)
  const active = model?.nodes.find(n => n.id === display.selected) ?? null
  const ready = mode === 'ready' && !lost
  const nodes = model?.nodes ?? []
  const branchName = model?.derived ? '转换器派生结构 / 几何实体分组' :
    model?.mapped ? '产品装配结构' : 'GLB / glTF 场景层级'

  useEffect(() => {
    const abort = new AbortController()
    fetch(uploadTask ? './products.json' : '../products.json', { signal: abort.signal }).then(r => {
      if (!r.ok) throw new Error()
      return r.json() as Promise<Product[]>
    }).then(catalog => {
      if (!Array.isArray(catalog) || !catalog.length || !catalog.every(p => p.id && p.title && p.model)) throw new Error()
      setProducts(catalog)
      const match = uploadTask
        ? catalog.find(p => p.id === (query.get('product') ?? uploadTask))
        : catalog.find(p => p.id === query.get('product') && String(p.rev) === query.get('rev'))
      if (match) {
        setProductId(match.id)
      } else {
        setMode('error')
        setMessage(uploadTask ? '未找到此任务的模型，请从工作台重新打开。' : '此产品版本不可用，请从展示目录选择型号。')
      }
    }).catch(() => {
      if (!abort.signal.aborted) { setMode('error'); setMessage('无法读取产品目录，请检查本地服务后重试。') }
    })
    return () => abort.abort()
  }, [catalogAttempt])

  useEffect(() => {
    setLost(false)
    try {
      const instance = createRuntime(host.current!, {
        progress: setProgress,
        ready: (info, times) => { setModel(info); setTimings(times); setMode('ready') },
        error: reason => { setMode('error'); setMessage(reason) },
        context: setLost,
        view: setStandardView,
        select: id => {
          setDisplay(old => ({ ...old, selected: id }))
          if (id) setReveal(n => n + 1)
        },
        frames: setFps,
        memory: value => setGpuResources(old => old.geometries === value.geometries && old.textures === value.textures ? old : value),
      })
      runtime.current = instance
      if (query.has('qa')) window.viewerQA = instance
      return () => {
        delete window.viewerQA
        runtime.current = null
        instance.dispose()
      }
    } catch {
      setMode('error')
      setMessage('无法启用 WebGL 2。请检查浏览器图形设置，再重试。')
    }
  }, [canvasAttempt])

  useEffect(() => {
    if (!product || !runtime.current) return
    setModel(null)
    setTimings(null)
    setFps(null)
    setDisplay(initialDisplay())
    setAxes(true)
    setGrid(true)
    setReveal(0)
    setTreeKey(n => n + 1)
    setMessage('')
    setMode('loading')
    void runtime.current.open(product)
  }, [product, attempt, canvasAttempt])

  useEffect(() => { runtime.current?.apply(display) }, [display])
  useEffect(() => { runtime.current?.helpers(axes, grid) }, [axes, grid, canvasAttempt, product])

  const select = (id: string | null) => setDisplay(old => ({ ...old, selected: id }))
  const lineage = (id: string) => {
    const parents: string[] = []
    const map = new Map(nodes.map(n => [n.id, n]))
    for (let node = map.get(id); node?.parent; node = map.get(node.parent)) parents.push(node.parent)
    return parents
  }
  function visibility(id: string, show: boolean) {
    const ancestors = lineage(id)
    const descendants = show ? nodes.filter(node => lineage(node.id).includes(id)).map(node => node.id) : []
    const visibleNodes = new Set([id, ...ancestors, ...descendants])
    const change = (hidden: Set<string>) => show
      ? new Set([...hidden].filter(node => !visibleNodes.has(node)))
      : new Set([...hidden, id])
    setDisplay(old => {
      const isolation = old.isolation
      const insideIsolation = isolation && (isolation.id === id || ancestors.includes(isolation.id) ||
        lineage(isolation.id).includes(id))
      return {
        ...old, hidden: change(old.hidden),
        isolation: isolation && (insideIsolation || !show)
          ? { ...isolation, hidden: change(isolation.hidden) }
          : null,
      }
    })
  }
  function isolate() {
    if (!active) return
    const id = active.id
    setDisplay(old => ({ ...old, isolation: old.isolation?.id === id ? null : { id, hidden: new Set() } }))
  }
  function reset() {
    setDisplay(initialDisplay())
    setAxes(true)
    setGrid(true)
    runtime.current?.resetCamera()
  }
  function unload() {
    runtime.current?.unload()
    setModel(null)
    setTimings(null)
    setDisplay(initialDisplay())
    setMode('empty')
  }
  function retry() {
    if (!runtime.current || lost) setCanvasAttempt(n => n + 1)
    if (!product) {
      setCatalogAttempt(n => n + 1)
      setMode('loading')
    } else setAttempt(n => n + 1)
  }
  const explosion = Math.round(display.explosion * 100)
  const stats = model?.stats
  const tools = <>
    <div className="tool-group" role="group" aria-label="视图">
      <span className="tool-label" aria-hidden="true">视图</span>
      {views.map(([view, label]) => <ToolButton key={view} icon={view} title={label + '方向'} disabled={!ready}
        aria-pressed={ready && standardView === view} onClick={() => runtime.current?.setView(view)}>{label}</ToolButton>)}
      <ToolButton icon="axes" title="显示或隐藏坐标轴" disabled={!ready} aria-pressed={axes} onClick={() => setAxes(v => !v)}>坐标轴</ToolButton>
      <ToolButton icon="grid" title="显示或隐藏网格" disabled={!ready} aria-pressed={grid} onClick={() => setGrid(v => !v)}>网格</ToolButton>
      <ToolButton icon="fit" title="将完整模型适配视口" disabled={!ready} onClick={() => runtime.current?.fit()}>适配视图</ToolButton>
      <ToolButton icon="reset" title="复位视角与模型显示状态" disabled={!ready} onClick={reset}>复位</ToolButton>
    </div>
    <div className="tool-group" role="group" aria-label="模型操作">
      <span className="tool-label" aria-hidden="true">模型操作</span>
      <ToolButton icon="focus" title="定位所选部件" disabled={!ready || !active} onClick={() => active && runtime.current?.focus(active.id)}>定位</ToolButton>
      <ToolButton title="隐藏所选部件" disabled={!ready || !active} onClick={() => active && visibility(active.id, false)}>隐藏</ToolButton>
      <ToolButton title="显示所选部件" disabled={!ready || !active} onClick={() => active && visibility(active.id, true)}>显示</ToolButton>
      <ToolButton icon="isolate" title="隔离所选部件或退出隔离" disabled={!ready || !active}
        aria-pressed={display.isolation?.id === active?.id && Boolean(active)} onClick={isolate}>
        {display.isolation?.id === active?.id && active ? '退出隔离' : '隔离'}
      </ToolButton>
      <ToolButton title="显示全部部件" disabled={!ready} onClick={() => setDisplay(old => ({ ...old, hidden: new Set(), isolation: null }))}>显示全部</ToolButton>
    </div>
  </>

  return <div className="shell">
    <header className="top">
      <div className="brand"><span className="brand-mark" aria-hidden="true"><i/><i/><i/></span>
        <div><h1>产品三维查看器</h1></div>
      </div>
      <div className="header-actions">
        {workbench && <a className="back" href={workbench}><span aria-hidden="true">←</span> 返回工作台</a>}
        <button disabled={mode === 'empty' || !product || (mode === 'error' && !lost)} onClick={unload}>卸载模型</button>
      </div>
    </header>
    <div className="workspace" data-pane={mobilePane}>
      <main className="viewer" aria-label="产品三维展示">
        <div className="view-header">
          <div><h2>{product?.title ?? '三维视口'}</h2>
            <p>{model?.scope ?? product?.distribution ?? '在浏览器内渲染模型'}</p></div>
        </div>
        {model?.discrepancy && <p className="notice">{model.discrepancy}</p>}
        <div className="viewport" data-mode={lost ? 'error' : mode}>
          <div className="view-tools">
            <div className="toolbar-glass" role="group" aria-label="三维工具栏">{tools}</div>
          </div>
          <div className="canvas-host" ref={host}/>
          {axes && ready && <div className="axis-key" aria-label="X 红，Y 绿，Z 蓝">
            <span>X</span><span>Y</span><span>Z</span>
          </div>}
          {(lost || mode !== 'ready') && <div className="overlay">
            <div className="overlay-card" role={lost || mode === 'error' ? 'alert' : 'status'}>
              <strong>{lost ? 'WebGL 图形上下文已丢失' : mode === 'loading' ? '正在读取本地模型' :
                mode === 'empty' ? '模型已卸载' : '模型加载失败'}</strong>
              {lost ? <><p>等待浏览器恢复，也可重建三维视口。</p><button onClick={retry}>重建视口</button></> :
                mode === 'loading' ? <>
                  <span className="loading-orbit" aria-hidden="true"/>
                  <progress aria-label="模型读取进度" max={100} value={progress ?? undefined} />
                </> :
                  <><p>{mode === 'error' ? message : '可重新加载当前产品。'}</p>
                    {mode === 'error' && product?.poster && product.video && <p><a href={assetUrl(product.poster).href}>查看产品图片</a> · <a href={assetUrl(product.video).href}>观看产品视频</a></p>}
                    {mode === 'error' && !product && !workbench && <p><a href="../">返回展示目录</a></p>}
                    <button onClick={retry}>{mode === 'empty' ? '加载当前模型' : '重试'}</button></>}
            </div>
          </div>}
          <div className="view-hint"><span>左键旋转 · 右键平移 · 滚轮缩放</span><span>单指旋转 · 双指缩放或平移</span></div>
        </div>
        <div className="inspection">
          {ready && model?.canExpand && <div className="explode expansion-control">
            <label htmlFor="explode">{model.derived ? '几何实体展开' : '展开程度'} <output>{explosion}%</output></label>
            <div className="explode-controls">
              <input id="explode" type="range" min={0} max={100} step={1} value={explosion} aria-valuetext={`${explosion}%`}
                onChange={e => setDisplay(old => ({ ...old, explosion: Number(e.target.value) / 100 }))} />
              <button disabled={!ready} onClick={() => { runtime.current?.setView('iso'); setDisplay(old => ({ ...old, explosion: 1 })) }}>展开</button>
              <button disabled={!ready} onClick={() => setDisplay(old => ({ ...old, explosion: 0 }))}>复原</button>
            </div>
          </div>}
          {ready && !model?.canExpand && <p className="expansion-note">{stats?.solids === 1 ? '当前模型仅有一个实体，无法展开。' : '缺少可独立分离的部件数据，无法展开。'}</p>}
        </div>
      </main>
      <div className="mobile-panels segmented" role="group" aria-label="查看信息面板">
        <button aria-controls="model-structure" aria-pressed={mobilePane === 'structure'} onClick={() => setMobilePane('structure')}>部件</button>
        <button aria-controls="model-properties" aria-pressed={mobilePane === 'properties'} onClick={() => setMobilePane('properties')}>属性检查</button>
      </div>
      <aside id="model-structure" className="structure panel" aria-label="产品和结构">
        <section className="structure-content">
          <div className="panel-title"><h2>部件</h2><span>{nodes.length} 个节点</span></div>
          {model && <p className="structure-origin">{branchName}</p>}
          <AssemblyTree key={treeKey} nodes={nodes} display={display} onSelect={select}
            onVisibility={visibility} reveal={reveal} />
          {model && <div className="structure-metrics">
            <span>根节点 <b>{nodes.filter(n => !n.parent).length}</b></span>
            <span>层级 <b>{1 + Math.max(0, ...nodes.map(n => n.depth))}</b></span>
            {model.mapped && <>
              <span>组件实例 <b>{model.instanceCount}</b></span>
              <span>零件定义 <b>{model.definitionCount}</b></span>
              <span>展示实体 <b>{stats?.solids}</b></span>
            </>}
          </div>}
        </section>
      </aside>
      <aside id="model-properties" className="properties panel" aria-label="模型和零件属性">
        <div className="panel-title"><h2>属性检查</h2></div>
        <Properties model={model} selected={active} title={product?.title ?? '整体模型'} clear={() => select(null)} />
      </aside>
    </div>
    <footer className="status" aria-label="模型和性能状态">
      <span data-testid="status" role="status"><i className={ready ? 'good' : lost || mode === 'error' ? 'bad' : ''}/>
        {lost ? '等待 WebGL 恢复' : mode === 'ready' ? '模型就绪' : mode === 'loading' ? '正在加载' : mode === 'empty' ? '已卸载' : '需要重试'}
      </span>
      {stats && <><span>三角面 <b>{number(stats.triangles)}</b></span><span>顶点 <b>{number(stats.vertices)}</b></span>
        <span>节点 <b>{nodes.length}</b></span></>}
      {timings && <span title={'传输及校验 ' + number(timings.transfer, 1) + ' 毫秒，首帧 ' + number(timings.firstFrame, 1) + ' 毫秒'}>
        解析 <b>{number(timings.parse, 1)} 毫秒</b></span>}
      <span>渲染 <b>{fps && ready ? number(fps) + ' 帧/秒' : ready ? '按需' : '—'}</b></span>
      {ready && <span title="当前 WebGL 资源计数，含视口辅助几何">
        图形资源 <b>{gpuResources.geometries} 几何 · {gpuResources.textures} 纹理</b></span>}
    </footer>
  </div>
}

createRoot(document.getElementById('root')!).render(<Viewer />)
