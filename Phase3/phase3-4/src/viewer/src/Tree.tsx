import { useEffect, useRef, useState } from 'react'
import type { PartInfo } from './types'
import type { Display } from './runtime'

export function AssemblyTree({ nodes, display, onSelect, onVisibility, reveal }:
  { nodes: PartInfo[]; display: Display; onSelect: (id: string) => void;
    onVisibility: (id: string, show: boolean) => void; reveal: number }) {
  const [query, setQuery] = useState('')
  const [closed, setClosed] = useState(new Set<string>())
  const rows = useRef(new Map<string, HTMLDivElement>())
  const map = new Map(nodes.map(node => [node.id, node]))
  const search = query.trim().toLocaleLowerCase()
  const matched = new Set(nodes.filter(node => [node.label, node.id, node.source?.solid_id,
    node.source?.source_occurrence?.step_entity, node.source?.source_brep?.step_entity,
    node.definition?.source_name].some(value => value?.toLocaleLowerCase().includes(search))).map(node => node.id))
  const matches = new Set(matched)
  for (const id of matched) {
    for (let node = map.get(id); node?.parent; node = map.get(node.parent)) matches.add(node.parent)
  }

  useEffect(() => {
    if (!reveal || !display.selected) return
    const lookup = new Map(nodes.map(node => [node.id, node]))
    setQuery('')
    setClosed(previous => {
      const next = new Set(previous)
      for (let node = lookup.get(display.selected!); node?.parent; node = lookup.get(node.parent)) next.delete(node.parent)
      return next
    })
    const frame = requestAnimationFrame(() => rows.current.get(display.selected!)?.scrollIntoView({ block: 'nearest' }))
    return () => cancelAnimationFrame(frame)
  }, [nodes, reveal]) // reveal 随视口选择变化，树内选择保留搜索与折叠。

  function render(id: string): React.ReactNode {
    const node = map.get(id)!
    if (search && !matches.has(id)) return null
    const branch = node.children.length > 0
    const isOpen = !closed.has(id) || Boolean(search)
    const selected = display.selected === id
    const hiddenNodes = display.isolation?.hidden ?? display.hidden
    const isolated = display.isolation?.id
    let hidden = hiddenNodes.has(id)
    let insideIsolation = isolated === id
    for (let ancestor = node.parent; ancestor; ancestor = map.get(ancestor)?.parent ?? null) {
      if (hiddenNodes.has(ancestor)) hidden = true
      if (isolated === ancestor) insideIsolation = true
    }
    for (let parent = isolated ? map.get(isolated)?.parent : null; parent; parent = map.get(parent)?.parent) {
      if (parent === id) insideIsolation = true
    }
    const outsideIsolation = Boolean(isolated && !insideIsolation)
    const show = hidden || outsideIsolation
    const action = outsideIsolation ? '退出隔离并显示' : hidden ? '显示' : '隐藏'
    return <li key={id} className="node">
      <div className={'tree-row' + (selected ? ' selected' : '')} data-node={id}
        ref={element => { if (element) rows.current.set(id, element); else rows.current.delete(id) }}>
        {branch ? <button type="button" className="disclosure" aria-expanded={isOpen}
          aria-label={(isOpen ? '折叠 ' : '展开 ') + node.label}
          onClick={() => setClosed(old => {
            const next = new Set(old)
            if (isOpen) next.add(id); else next.delete(id)
            return next
          })}>{isOpen ? '▾' : '▸'}</button> : <span className="branch-mark" aria-hidden="true">◇</span>}
        <button className="node-name" aria-pressed={selected} onClick={() => onSelect(id)} title={node.label}>
          <span>{node.label}</span>
          {branch && <small>{node.children.length}</small>}
        </button>
        <button className="visibility" aria-label={action + ' ' + node.label}
          title={action + '节点'} onClick={() => onVisibility(id, show)}>
          <span className={'eye' + (show ? ' crossed' : '')} aria-hidden="true" />
        </button>
      </div>
      {branch && isOpen && <ul className="tree-children">{node.children.map(render)}</ul>}
    </li>
  }

  return <>
    <div className="search"><span aria-hidden="true">⌕</span>
      <input type="search" aria-label="搜索零件或源编号" placeholder="搜索零件或源编号" value={query} onChange={e => setQuery(e.target.value)} />
    </div>
    {search && <p className="search-summary">匹配 {matched.size} 个节点</p>}
    {nodes.length === 0 ? <p className="empty">模型就绪后显示结构。</p> :
      !matches.size ? <p className="empty">没有匹配的节点。</p> :
        <ul className="tree">{nodes.filter(n => !n.parent).map(n => render(n.id))}</ul>}
  </>
}
