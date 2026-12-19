import { products } from './catalog'
import { Link } from './router'
import { Glyph, PageHead, ProductCard } from './ui'
export default function Products() {
  return <>
    <PageHead eyebrow="BV-02 / 产品目录" title="选择一款球阀">两款浮动球概念验证同系列尺寸变化，另一款固定球概念展示不同的支承与传动路线。</PageHead>
    <div className="shell collection content-section compact">
      <section className="collection-row"><div className="collection-label"><p className="eyebrow">01—02</p><h2>浮动球系列</h2><p>一体阀体、独立顶盖，手动杠杆经阀杆直驱。</p><Link className="inline-link" href="/compare?pair=ab">对比 A / B <Glyph kind="arrow"/></Link></div>
        <div className="item-grid pair-grid">{products.slice(0,2).map(p=><ProductCard key={p.id} product={p} eager/>)}</div></section>
      <section className="collection-row"><div className="collection-label"><p className="eyebrow">03</p><h2>耳轴固定球系列</h2><p>上下耳轴支承球芯，双侧弹簧阀座与蜗轮蜗杆改变装配和驱动方式。</p><Link className="inline-link" href="/compare?pair=ab2">查看结构差异 <Glyph kind="arrow"/></Link></div>
        <div className="item-grid pair-grid"><ProductCard product={products[2]}/></div></section>
    </div>
  </>
}

