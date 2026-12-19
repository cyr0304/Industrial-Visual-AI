import { products } from './catalog'
import { exactDuration, films } from './film-library'
import { useRoute, withQuery } from './router'
import { Glyph, PageHead, VideoLink } from './ui'
const categories=[['showcase','综合产品展示'],['turntable','360° 产品旋转'],['operation','开启与关闭'],['exploded','零件爆炸与复原'],['cutaway','内部剖视']]
export default function Media() {
  const {route,navigate}=useRoute()
  const q=new URLSearchParams(route.search)
  const product=products.find(p=>p.key===q.get('product'))?.key??''
  const kind=categories.find(c=>c[0]===q.get('type'))?.[0]??''
  const filtered=films.filter(v=>(!product||v.product===product)&&(!kind||v.kind===kind))
  return <>
    <PageHead eyebrow="BV-02 / 影片档案" title="视频中心">15 条简体中文影片。从 360° 旋转到内部剖视，按产品和动画类型查找。</PageHead>
    <div className="shell content-section compact">
      <div className="media-filter">
        <label>产品<select value={product} onChange={e=>navigate(withQuery(route,'product',e.target.value))}><option value="">全部产品</option>{products.map(p=><option key={p.key} value={p.key}>{p.label} · {p.name}</option>)}</select></label>
        <label>动画类型<select value={kind} onChange={e=>navigate(withQuery(route,'type',e.target.value))}><option value="">全部类型</option>{categories.map(([key,title])=><option key={key} value={key}>{title}</option>)}</select></label>
        <span role="status">{filtered.length} 条影片</span>
      </div>
      <p className="media-note">影片采用中文画面字，无配音。可跳转章节或开关画面下方的导读。</p>
      <div className="media-grid">{filtered.map((f,i)=>{
        const p=products.find(product=>product.key===f.product)!
        return <article key={f.id} className="film-card">
          <VideoLink id={f.id} className="film-art" label={'播放 '+p.label+' '+f.title+' '+exactDuration(f.duration)}>
            <img src={f.poster} alt="" loading={i<3?'eager':'lazy'} decoding="async"/><span className="play-disk"><Glyph kind="play"/></span><span className="film-length">{exactDuration(f.duration)}</span>
          </VideoLink>
          <div><p className="eyebrow">{p.label} / {p.family}</p><h2><VideoLink id={f.id}>{f.title}</VideoLink></h2><p>{f.description}</p></div>
        </article>
      })}</div>
    </div>
  </>
}

