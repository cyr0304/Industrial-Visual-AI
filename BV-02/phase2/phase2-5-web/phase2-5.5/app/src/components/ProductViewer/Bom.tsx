import { useLayoutEffect, useRef } from 'react'
import type { Part } from '../../config/product'
import type { SelectionSurface } from './section'

export function matchesPart(part: Part, query: string) {
  const search = query.trim().toLocaleLowerCase('zh-CN')
  return part.displayName.toLocaleLowerCase('zh-CN').includes(search) || part.bomId.toLowerCase().includes(search) || part.partId.toLowerCase().includes(search)
}

type BomProps = {
  bomCount: number
  parts: Part[]
  query: string
  assembly: string
  selected: string | null
  ready: boolean
  onQuery: (value: string) => void
  onAssembly: (value: string) => void
  onSelect: (id: string) => void
}

export function Bom({ bomCount, parts, query, assembly, selected, ready, onQuery, onAssembly, onSelect }: BomProps) {
  const list = useRef<HTMLUListElement>(null)
  const active = useRef<HTMLButtonElement>(null)
  const groups = [...new Set(parts.flatMap(part => part.assembly ? [part.assembly] : []))]
  const filtered = parts.filter(part => (!assembly || part.assembly === assembly) && matchesPart(part, query))

  useLayoutEffect(() => {
    const parent = list.current
    const item = active.current
    if (!parent || !item) return
    const container = parent.getBoundingClientRect()
    const button = item.getBoundingClientRect()
    if (button.top < container.top) parent.scrollTop += button.top - container.top
    else if (button.bottom > container.bottom) parent.scrollTop += button.bottom - container.bottom
  }, [selected, query, assembly])

  return <aside className="bom panel" aria-labelledby="bom-title">
    <div className="panel-heading">
      <h2 id="bom-title">零件清单</h2>
      {ready && <span className="mapping-count">已映射 {parts.length} / {parts.length} 个零件{bomCount !== parts.length && ` · ${bomCount} 个料号`}</span>}
    </div>
    <div className="bom-filters">
      <label>搜索零件
        <input type="search" placeholder="名称或零件编号" value={query} disabled={!ready}
          onChange={event => onQuery(event.currentTarget.value)} />
      </label>
      <label>装配分类
        <select value={assembly} disabled={!ready} onChange={event => onAssembly(event.currentTarget.value)}>
          <option value="">全部装配</option>
          {groups.map(group => <option key={group}>{group}</option>)}
        </select>
      </label>
    </div>
    <ul ref={list} className="bom-list" aria-label="BOM 零件">
      {filtered.map(part => <li key={part.partId}>
        <button className="bom-row" type="button" ref={selected === part.partId ? active : null}
          data-part-id={part.partId} aria-pressed={selected === part.partId} onClick={() => onSelect(part.partId)}>
          <span>{part.displayName}</span><small>{part.bomId}</small>
        </button>
      </li>)}
    </ul>
    {ready && !filtered.length && <p className="empty">没有符合条件的零件。</p>}
  </aside>
}

const selectionLabels: Record<SelectionSurface, string> = {
  highlighted: '已应用高亮',
  clipped: '当前切位未保留此件',
  omitted: '当前剖视未保留此件',
}

export function PartDetails({ part, surface, onClear }: { part: Part | null; surface: SelectionSurface | null; onClear: () => void }) {
  return <aside className="parts panel" aria-labelledby="part-title">
    <div className="panel-heading">
      <h2 id="part-title">零件信息</h2>
      <button className="clear-part" disabled={!part} onClick={onClear}>清除选择</button>
    </div>
    <div className="part-content" aria-live="polite" aria-atomic="true">
      {part ? <div className="selection" data-testid="part-selection">
        <p className="part-name">{part.displayName}</p>
        <p className="part-id">零件编号 {part.bomId}</p>
        <p className="selected-status">已选中{surface && ' · ' + selectionLabels[surface]}</p>
        <dl>
          <div><dt>{part.bomId === part.partId ? '数量' : '料号总数量'}</dt><dd>{part.quantity ?? '未提供'}</dd></div>
          <div><dt>所属装配</dt><dd>{part.assembly ?? '未提供'}</dd></div>
        </dl>
        <h3>功能说明</h3>
        <p>{part.description ?? '未提供'}</p>
        <details key={part.node} className="source-name">
          <summary>原始对象标识</summary>
          <p>{part.name}</p>
        </details>
      </div> : <p className="empty">点选模型或清单中的零件，查看装配信息和用途。</p>}
    </div>
  </aside>
}
