import type { ReactNode } from 'react'
import { picture, productHref, showcase, type Product } from './catalog'
import { Link, useRoute, withQuery } from './router'

export function Glyph({kind}: {kind:'arrow'|'play'|'cube'|'compare'|'close'|'expand'}) {
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    {kind==='arrow' ? <path d="M4 12h15m-6-6 6 6-6 6"/> : kind==='play' ? <path d="M8 5v14l12-7z"/> :
    kind==='cube' ? <path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3zm-8 4.5 8 4.5 8-4.5M12 12v9"/> :
    kind==='compare' ? <path d="M4 5h16v14H4zm8 0v14M7 9h2m6 0h2M7 13h2m6 0h2"/> :
    kind==='close' ? <path d="m6 6 12 12M18 6 6 18"/> : <path d="M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5"/>}
  </svg>
}
export function VideoLink({id, className, children, label}: {id:string;className?:string;children:ReactNode;label?:string}) {
  const {route}=useRoute()
  return <Link href={withQuery(route,'video',id)} className={className} aria-label={label}>{children}</Link>
}
export function ProductImage({product, eager=false, sizes='(max-width: 640px) 94vw, (max-width: 960px) 55vw, 52vw'}:
  {product: Product; eager?: boolean; sizes?: string}) {
  return <img className="product-photo" src={picture(product)} srcSet={picture(product,'hero-sm')+' 720w, '+picture(product)+(product.key==='b2'?' 1420w':' 1560w')}
    sizes={sizes} alt={product.name+'正式产品渲染'}
    loading={eager?'eager':'lazy'} fetchPriority={eager?'high':'auto'} decoding="async" />
}
export function ProductCard({product:p, eager=false}: {product:Product; eager?:boolean}) {
  return <article className={'item-card item-'+p.key}>
    <Link className="item-picture" href={productHref(p)} aria-label={p.label+' 查看'+p.name+'详情'}>
      <ProductImage product={p} eager={eager} sizes="(max-width: 600px) 94vw, (max-width: 1440px) 50vw, 720px"/>
      <span className="img-id">{p.label}</span>
    </Link>
    <div className="item-body">
      <span className="eyebrow">{p.family}</span><h3><Link href={productHref(p)}>{p.name}</Link></h3>
      <p>{p.pitch}</p>
      <dl className="item-facts"><div><dt>零件实例</dt><dd>{p.parts} 件</dd></div><div><dt>驱动</dt><dd>{p.drive}</dd></div></dl>
      <div className="card-links">
        <Link href={productHref(p)} className="inline-link" aria-label={'查看详情：'+p.name}>查看详情 <Glyph kind="arrow"/></Link>
        <Link href={productHref(p,true)} aria-label={'打开三维：'+p.name}>三维</Link>
        <VideoLink id={showcase(p)} label={'播放综合宣传片：'+p.name}>宣传片</VideoLink>
      </div>
    </div>
  </article>
}
export function SectionHead({eyebrow, title, children}: {eyebrow:string;title:string;children?:ReactNode}) {
  return <div className="section-head"><div><p className="eyebrow">{eyebrow}</p><h2>{title}</h2></div>{children}</div>
}
export function PageHead({eyebrow,title,children}: {eyebrow:string;title:string;children?:ReactNode}) {
  return <div className="page-head shell"><p className="eyebrow">{eyebrow}</p><h1>{title}</h1>{children && <p>{children}</p>}</div>
}

