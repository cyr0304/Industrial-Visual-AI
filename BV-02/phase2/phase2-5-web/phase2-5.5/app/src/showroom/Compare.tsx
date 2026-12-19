import { picture, productHref, products, type Product } from './catalog'
import { Link, useRoute, withQuery } from './router'
import { Glyph, PageHead } from './ui'
const pairs = [
  {key:'ab',label:'A / B · 参数对比',a:products[0],b:products[1]},
  {key:'ab2',label:'A / B2 · 结构对比',a:products[0],b:products[2]},
  {key:'bb2',label:'B / B2 · 结构对比',a:products[1],b:products[2]},
] as const
const support=(p:Product)=>p.key==='b2'?'上下耳轴及独立支承套':'浮动球概念，无独立耳轴'
const seats=(p:Product)=>p.key==='b2'?'双侧弹簧阀座，每侧 8 件弹簧':'两侧球面贴合阀座'
export default function Compare() {
  const {route}=useRoute()
  const pair=pairs.find(x=>x.key===new URLSearchParams(route.search).get('pair'))??pairs[0]
  const {a,b}=pair
  const scale=pair.key==='ab'
  const rows=scale?[
    ['通径半径',a.radius,b.radius],['端到端长度',a.length,b.length],['每端法兰孔数',a.holes,b.holes],
    ['孔位角节距','45°','60°'],['阀体结构',a.structure,b.structure],['驱动方式',a.drive,b.drive],['零件实例','21 件','21 件'],
  ]:[
    ['阀体', '一体阀体、独立顶盖','中央阀体与两个独立端体'],
    ['球芯支承',support(a),support(b)],['驱动方式',a.drive,b.drive],['阀座',seats(a),seats(b)],
    ['运动关系',a.ratio,'手轮 4 圈 · 球芯 90°'],['零件实例',a.parts+' 件',b.parts+' 件'],
  ]
  return <>
    <PageHead eyebrow="BV-02 / 设计对照" title="比较三套设计">先看同系列的尺寸和孔阵列，再看浮动球与耳轴固定球的支承和传动差异。</PageHead>
    <div className="shell content-section compact">
      <nav className="pair-nav" aria-label="选择产品组合">{pairs.map(x=><Link key={x.key} href={withQuery(route,'pair',x.key)} aria-current={pair.key===x.key?'true':undefined}>{x.label}</Link>)}</nav>
      {scale?<>
        <figure className="scale-figure"><img src="/images/ab-scale.webp" alt="Concept A 与 Concept B 在同一正交机位下的同尺度外形，A 在左，B 在右"/>
          <figcaption><strong>共用正交机位 · 共用地面基准</strong><span>同一图像裁切，源图为 133.5294 像素／BU。</span></figcaption></figure>
        <div className="comparison-facts">
          <figure className="flange-figure"><img src="/images/ab-flanges.webp" alt="同尺度法兰轴向正视：左侧 A 八孔，右侧 B 六孔" loading="lazy"/>
            <figcaption><span>Concept A · 8 孔 / 45°</span><span>Concept B · 6 孔 / 60°</span></figcaption></figure>
          <div><p className="eyebrow">差异读数</p><h2>同一构型，不同端面与孔阵列</h2><p>B 的概念模型通径半径比 A 大约 18.5%，端到端长度大约 25.4%。两者仍是一体阀体与手动杠杆直驱。</p></div>
        </div>
      </>:<>
        <div className="structure-pair">{[a,b].map(p=><figure className="compare-visual" key={p.id}><img src={picture(p,'cutaway')} alt={p.name+'正式剖视'} /><figcaption><span className="eyebrow">{p.label}</span><h2>{p.name}</h2><p>{support(p)} · {p.drive}</p></figcaption></figure>)}</div>
        <p className="media-note">两张独立剖视图用于辨认零件和装配关系，图示比例不用于尺寸比较。</p>
      </>}
      <div className="table-wrap"><table className="spec-table comparison-table"><caption>{scale?'同尺度参数表':'结构与驱动对照'}</caption><thead><tr><th scope="col">比较项</th><th scope="col">{a.label}</th><th scope="col">{b.label}</th></tr></thead>
        <tbody>{rows.map(([label,left,right])=><tr key={label}><th scope="row">{label}</th><td>{left}</td><td>{right}</td></tr>)}</tbody></table></div>
      <p className="media-note">{scale?'依据冻结 A/B 同尺度测量报告；BU 为 Blender 模型坐标单位。':'依据 A/B 实建规范、B2 设计规范及冻结 BOM。概念结构和动画不证明承压、密封或传动性能。'}</p>
      <div className="action-row">{[a,b].map(p=><Link key={p.id} href={productHref(p,true)} className="action outline"><Glyph kind="cube"/> 打开 {p.label} 三维</Link>)}</div>
    </div>
  </>
}

