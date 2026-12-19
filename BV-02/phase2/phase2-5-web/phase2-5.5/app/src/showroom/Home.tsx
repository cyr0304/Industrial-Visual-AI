import { products, productHref, scope, showcase } from './catalog'
import { Link } from './router'
import { Glyph, ProductCard, ProductImage, SectionHead, VideoLink } from './ui'

const b2=products[2]
const capabilities=[
  ['三维建模与视觉生产','从装配模型生成正式渲染、动态成片和网页交互数据。'],
  ['交互装配与零件清单','旋转缩放，逐件选择、高亮和检索零件。'],
  ['爆炸与剖视','观察零件的相对位置，切入阀体内部查看流道。'],
  ['机械运动与统一展示','从杠杆直驱到蜗轮蜗杆，一套交互界面展示三种设计。'],
]
export default function Home() {
  return <>
    <section className="hero">
      <div className="shell hero-grid">
        <div className="hero-copy">
          <p className="eyebrow"><i/> BV-02 球阀概念展</p>
          <h1>工业产品<br/>数字展厅</h1>
          <p className="hero-lead">从产品外观进入机械内部。看结构、拆装配、操作传动，探索三款球阀的设计差异。</p>
          <div className="action-row"><Link className="action primary" href="/products">探索产品 <Glyph kind="arrow"/></Link><Link className="action dark-outline" href={productHref(b2,true)}><Glyph kind="cube"/> 进入三维展厅</Link></div>
        </div>
        <figure className="hero-object">
          <div className="hero-stage"><ProductImage product={b2} eager/><span className="hero-plate">展品 03 / 03</span><span className="reticle" aria-hidden="true">＋</span></div>
          <figcaption><span><strong>Concept B2</strong> 三片式耳轴固定球球阀</span><span>66 件 · 蜗轮蜗杆传动</span></figcaption>
        </figure>
      </div>
      <nav className="shell hero-index" aria-label="展品快捷入口">
        {products.map(p=><Link key={p.id} href={productHref(p)}><small>{p.number}</small><span>{p.label}<strong>{p.name}</strong></span><Glyph kind="arrow"/></Link>)}
      </nav>
    </section>
    <section className="shell content-section">
      <SectionHead eyebrow="01 / 展品目录" title="三款球阀，两种设计路线"><Link className="inline-link" href="/products">产品中心 <Glyph kind="arrow"/></Link></SectionHead>
      <div className="item-grid">{products.map(p=><ProductCard key={p.id} product={p}/>)}</div>
    </section>
    <section className="screening content-section">
      <div className="shell">
        <SectionHead eyebrow="02 / 影片放映" title="从外观到内部"><Link className="inline-link" href="/media">浏览全部 15 条影片 <Glyph kind="arrow"/></Link></SectionHead>
        <div className="featured-grid">{[b2,products[0],products[1]].map((p,index)=><VideoLink key={p.id} id={showcase(p)} className={'featured feature-'+index}>
          <ProductImage product={p} sizes={index===0?'(max-width: 600px) 94vw, 58vw':'(max-width: 600px) 94vw, (max-width: 1540px) 30vw, 460px'}/><span className="play-disk"><Glyph kind="play"/></span>
          <span className="feature-label"><small>{p.label} · 综合产品展示</small><strong>{p.name}</strong><span>{p.key==='a'?'54.20':p.key==='b'?'57.93':'56.27'} 秒 · 简体中文版</span></span>
        </VideoLink>)}</div>
      </div>
    </section>
    <section className="shell content-section capability-section">
      <SectionHead eyebrow="03 / 展示能力" title="把机械设计讲清楚"/>
      <div className="capability-list">{capabilities.map(([t,desc],i)=><article key={t}><span className="eyebrow">0{i+1}</span><h3>{t}</h3><p>{desc}</p></article>)}</div>
      <div className="scope-note"><strong>关于这些展品</strong><p>{scope} 这里是项目展厅，不是制造商官网。</p><Link className="inline-link" href="/about">了解项目 <Glyph kind="arrow"/></Link></div>
    </section>
  </>
}

