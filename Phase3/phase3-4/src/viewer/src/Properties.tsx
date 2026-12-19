import { PMISection } from './PMISection'
import { sourceEntityName, sourceText } from './source-name'
import type { Appearance, ModelInfo, PartInfo } from './types'

export const number = (value: number, digits = 0) => value.toLocaleString('zh-CN', { maximumFractionDigits: digits })
const fromLinear = (value: number) => value <= 0.0031308 ? value * 12.92 : 1.055 * value ** (1 / 2.4) - 0.055
function color(item: Appearance) {
  const rgb = item.rgba.slice(0, 3).map(n => Math.round(Math.min(1, Math.max(0, fromLinear(n))) * 255))
  return '#' + rgb.map(n => n.toString(16).padStart(2, '0')).join('').toUpperCase()
}
const missing = '源数据未提供'
const nodeKind: Record<string, string> = {
  assembly: '装配', compound: '复合形体', derived_solid: '几何实体', source_solid: '源组件实例',
}
const pair = (label: string, value: React.ReactNode) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>

export function Properties({ model, selected, title, clear }: {
  model: ModelInfo | null; selected: PartInfo | null; title: string; clear: () => void
}) {
  if (!model) return <p className="empty">模型就绪后显示几何和来源信息。</p>
  const info = selected?.info ?? model.stats
  const source = selected?.source
  const definition = selected?.definition
  const definitionName = sourceText(definition?.source_name)
  const brepName = sourceEntityName(source)
  const parent = selected?.parent ? model.nodes.find(node => node.id === selected.parent)?.label : null
  const dimensions = info.bounds?.size ?? []
  return <>
    <div className="property-heading">
      <span className="scope">{selected ? nodeKind[source?.kind ?? ''] ?? '场景节点' : '整体模型'}</span>
      {selected && <button className="text-button" onClick={clear}>查看整体</button>}
      <h3 key={selected?.id ?? 'model'}>{selected?.label ?? title}</h3>
    </div>
    <PMISection model={model} selected={selected}/>
    <div className="property-section">
      <div className="section-title"><h3>包围盒</h3><span>毫米 · GLB 坐标轴</span></div>
      <div className="dimensions">
        {['X', 'Y', 'Z'].map((axis, i) => <div key={axis}><span>{axis}</span><strong>{dimensions[i] === undefined ? '—' : number(dimensions[i], 2)}</strong></div>)}
      </div>
      <details className="boundary">
        <summary>边界坐标</summary>
        <dl className="kv">{pair('最小值', info.bounds?.min.map(v => number(v, 3)).join(' / ') ?? '—')}
          {pair('最大值', info.bounds?.max.map(v => number(v, 3)).join(' / ') ?? '—')}</dl>
      </details>
      <dl className="kv">
        {!selected && pair('场景节点', number(model.nodes.length))}
        {pair('网格', number(info.meshes))}
        {pair('实体映射', model.mapped ? number(info.solids) : '未映射')}
        {pair('三角面', number(info.triangles))}
        {pair('顶点', number(info.vertices))}
        {pair('材质', number(info.materials.length))}
        {!selected && pair('模型文件大小', number(model.bytes) + ' 字节')}
      </dl>
    </div>
    <div className="property-section">
      <div className="section-title"><h3>材质与颜色</h3></div>
      {!info.materials.length && <p className="muted">该节点没有材质。</p>}
      {info.materials.map((item, i) => <div className="material" key={i}>
        <span className="swatch" style={{ backgroundColor: color(item) }} />
        <span><b>{item.name}</b><small>{item.source ? '原始颜色' : 'GLB 显示颜色'} · {color(item)}</small></span>
      </div>)}
      {!info.materials.some(m => m.source) && <p className="muted">原始颜色 · {missing}</p>}
    </div>
    <div className="property-section">
      <div className="section-title"><h3>源数据</h3></div>
      <dl className="kv source">
        {pair('源文件', model.sourceFile ?? missing)}
        {selected && pair(source ? '稳定 ID' : '派生节点 ID', selected.id)}
        {selected && pair('父级', parent ?? '根节点')}
        {selected && pair('定义标识', source?.definition_id ?? missing)}
        {selected && definitionName && pair(source?.kind === 'derived_solid' ? '所属形体原名' : '原始定义名称', definitionName)}
        {selected && definition?.source_product_exact_name_match?.step_entity &&
          pair('定义对象', definition.source_product_exact_name_match.step_entity)}
        {selected && pair('装配引用', source?.source_occurrence?.step_entity ?? missing)}
        {selected && pair('源实体对象', source?.source_brep?.step_entity ?? missing)}
        {selected && brepName && pair('原始实体标识', brepName)}
        {selected && source?.solid_id && pair('实体稳定 ID', source.solid_id)}
        {selected && source?.glb_node_name && pair('原始 GLB 节点', source.glb_node_name)}
        {!selected && pair('源长度换算', model.sourceFactor ? '1 源单位 = ' + model.sourceFactor + ' 毫米' : missing)}
      </dl>
    </div>
  </>
}
