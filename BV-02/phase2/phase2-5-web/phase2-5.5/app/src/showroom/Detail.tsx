import { Component, lazy, Suspense, useEffect, type ReactNode } from 'react'
import { missing, picture, scope, showcase, type Product } from './catalog'
import { Link, useRoute, withQuery } from './router'
import { Glyph, ProductImage, SectionHead, VideoLink } from './ui'

const ViewerMount = lazy(()=>import('./ViewerMount'))

class ViewerBoundary extends Component<{children:ReactNode},{failed:boolean}> {
  state={failed:false}
  static getDerivedStateFromError(){return {failed:true}}
  render(){return this.state.failed?<div className="viewer-loading" role="alert"><p>无法启动三维组件。请刷新页面重试。</p><button className="action dark-outline" onClick={()=>location.reload()}>刷新页面</button></div>:this.props.children}
}
const parameterRows = (p:Product) => [
  ['结构类型',p.structure], ['驱动方式',p.drive], ['通径半径',p.radius], ['端到端长度',p.length], ['每端法兰孔数',p.holes],
  ['零件实例',p.parts+' 件'],['BOM 料号',p.bom+' 个'],['传动与行程',p.ratio],
  ...(p.key==='b2' ? [['阀座弹簧','每侧 8 件'],['手轮输入','4 圈对应球芯 90°']] : []),
]

export default function Detail({product:p}: {product:Product}) {
  const {route,navigate}=useRoute()
  const query=new URLSearchParams(route.search)
  const open=query.get('view')==='3d'
  const watching=!!query.get('video')
  const viewerLink=withQuery({...route,hash:'#viewer'},'view','3d')
  const compare=p.key==='b2'?'ab2':'ab'
  useEffect(()=>{
    const id=route.hash.slice(1)
    if (!id || watching) return
    const anchor=document.getElementById(id)
    if (anchor) requestAnimationFrame(()=>anchor.scrollIntoView({block:'start'}))
  },[route.hash,open,watching,p.id])

  return <>
    <section className="detail-lead shell">
      <nav className="breadcrumb" aria-label="页面位置"><Link href="/products">产品中心</Link><span aria-hidden="true">/</span><span>{p.label}</span></nav>
      <div className="detail-top">
        <div>
          <p className="eyebrow">{p.label} / {p.family}</p>
          <h1>{p.name}</h1><p className="detail-intro">{p.intro}</p>
          <dl className="detail-facts"><div><dt>零件实例</dt><dd>{p.parts} 件</dd></div><div><dt>驱动方式</dt><dd>{p.drive}</dd></div></dl>
          <div className="action-row"><Link href={viewerLink} className="action primary"><Glyph kind="cube"/> 打开三维装配</Link><VideoLink id={showcase(p)} className="action outline"><Glyph kind="play"/> 观看宣传片</VideoLink></div>
        </div>
        <figure className="detail-image"><ProductImage product={p} eager/><figcaption>展品 {p.number} · {p.structure}</figcaption></figure>
      </div>
    </section>
    <div className="chapter-bar"><nav className="shell" aria-label="产品详情章节">
      {[['viewer','三维与 BOM'],['structure','结构解析'],['parameters','模型参数'],['visuals','视觉资料']].map(([id,name])=><Link key={id} href={route.pathname+route.search+'#'+id}>{name}</Link>)}
      <Link href={'/compare?pair='+compare}>查看对比 <Glyph kind="arrow"/></Link>
    </nav></div>
    <section id="viewer" className="interactive">
      <div className="shell interactive-head"><SectionHead eyebrow="01 / 交互工位" title="三维装配与零件清单">
        {open && <button className="action dark-outline" onClick={()=>navigate(withQuery({...route,hash:'#viewer'},'view'))}>收起三维</button>}
      </SectionHead></div>
      {open && !watching ? <div className="viewer-inline"><ViewerBoundary>
        <Suspense fallback={<div className="viewer-loading" role="status">正在打开三维交互…</div>}><ViewerMount key={p.id} product={p}/></Suspense>
      </ViewerBoundary></div> : <div className="shell viewer-gate"><div><h3>{p.parts} 件可逐一查看的零件</h3><p>拖动查看装配，按名称或料号检索，调节爆炸、开关行程和剖视。</p>
        <Link href={viewerLink} className="action primary"><Glyph kind="cube"/> 启动三维</Link></div>
        <img src={picture(p,'cutaway')} alt={p.name+'剖视预览'} loading="lazy" decoding="async"/>
      </div>}
      <div className="shell interactive-note">零件清单包含 {p.bom} 个料号、{p.parts} 个实例。{p.key==='b2'?'复原装配后可观察正式剖视中的蜗轮蜗杆联动。':'支持三处正式剖视，也可移动切位进行实时观察。'}爆炸位移用于展示装配关系。</div>
    </section>
    <section id="structure" className="shell content-section">
      <SectionHead eyebrow="02 / 结构解析" title={p.key==='b2'?'从手轮到固定球芯':'从手柄到流道'}/>
      <div className="structure-grid">
        <figure className="structure-visual"><img src={picture(p,'cutaway')} alt={p.name+'内部剖视'} loading="lazy" decoding="async"/><figcaption>正式剖视画面 · 外壳部分切去以便观察内部</figcaption></figure>
        <ol className="structure-list">{p.details.map(([title,desc],i)=><li key={title}><span className="eyebrow">0{i+1}</span><div><h3>{title}</h3><p>{desc}</p></div></li>)}</ol>
      </div>
    </section>
    <section id="parameters" className="shell content-section compact">
      <SectionHead eyebrow="03 / 参数依据" title="概念模型参数"/>
      <div className="params-grid">
        <div className="table-wrap"><table className="spec-table"><caption>{p.label} · 模型参数</caption><thead><tr><th scope="col">项目</th><th scope="col">保存版数据</th></tr></thead>
          <tbody>{parameterRows(p).map(([n,v])=><tr key={n}><th scope="row">{n}</th><td>{v}</td></tr>)}</tbody></table></div>
        <div className="parameter-notes"><h3>数据来源与边界</h3><p>{p.source}。BU 是 Blender 模型坐标单位，无毫米换算依据。</p>
          <dl>{missing.map(n=><div key={n}><dt>{n}</dt><dd>暂无可靠数据</dd></div>)}</dl><p>{scope}</p>
        </div>
      </div>
    </section>
    <section id="visuals" className="shell content-section">
      <SectionHead eyebrow="04 / 视觉资料" title="从四个角度看这套装配"><Link href={'/media?product='+p.key} className="inline-link">查看本产品全部影片 <Glyph kind="arrow"/></Link></SectionHead>
      <div className="detail-media">
        {[['showcase','综合产品展示','hero'],['turntable','360° 产品旋转','hero'],['operation','开启与关闭',p.key==='b2'?'drive':'hero'],['exploded','零件爆炸与复原','exploded'],['cutaway','内部剖视','cutaway']].map(([kind,title,image])=><VideoLink key={kind} id={p.key+'-'+kind} className="detail-film" label={'播放'+p.name+'：'+title}>
          <img src={image==='exploded'?'/posters/'+p.key+'-exploded.webp':picture(p,image)} alt="" loading="lazy" decoding="async"/><span><Glyph kind="play"/>{title}</span>
        </VideoLink>)}
      </div>
      <div className="next-links"><Link className="inline-link" href="/products">返回产品中心</Link><Link className="inline-link" href={'/compare?pair='+compare}>对比设计差异 <Glyph kind="arrow"/></Link></div>
    </section>
  </>
}

