import { Component, lazy, Suspense, useEffect, useRef, useState, type ReactNode } from 'react'
import { bySlug } from './showroom/catalog'
import Home from './showroom/Home'
import { Link, readRoute, Router, withQuery } from './showroom/router'
import navigation from './showroom/navigation.json'

const Products=lazy(()=>import('./showroom/Products'))
const Detail=lazy(()=>import('./showroom/Detail'))
const Compare=lazy(()=>import('./showroom/Compare'))
const Media=lazy(()=>import('./showroom/Media'))
const About=lazy(()=>import('./showroom/About'))
const NotFound=lazy(()=>import('./showroom/NotFound'))
const VideoLayer=lazy(()=>import('./showroom/VideoLayer'))

class Boundary extends Component<{children:ReactNode},{failed:boolean}> {
  state={failed:false}
  static getDerivedStateFromError(){return {failed:true}}
  render(){
    return this.state.failed?<div className="shell route-feedback" role="alert"><h2>页面加载失败</h2><p>请刷新后重试。</p><button className="action outline" onClick={()=>location.reload()}>刷新页面</button></div>:this.props.children
  }
}

export function App() {
  const [route,setRoute]=useState(readRoute)
  const content=useRef<HTMLElement>(null)
  useEffect(()=>{
    const onPop=()=>setRoute(readRoute())
    window.addEventListener('popstate',onPop)
    return ()=>window.removeEventListener('popstate',onPop)
  },[])
  function navigate(href:string,replace=false) {
    const from=readRoute()
    const next=new URL(href,location.origin)
    if (next.href===location.href) {
      if(next.hash) document.getElementById(next.hash.slice(1))?.scrollIntoView({block:'start'})
      return
    }
    const opening=!new URLSearchParams(from.search).get('video') && !!next.searchParams.get('video')
    if(replace) history.replaceState(null,'',next)
    else history.pushState(opening?{bv02Video:true}:null,'',next)
    setRoute(readRoute())
    if (from.pathname!==next.pathname) {
      window.scrollTo(0,0)
      requestAnimationFrame(()=>content.current?.focus({preventScroll:true}))
    }
  }
  const path=route.pathname
  const nav=navigation.find(n=>n.href===path)
  const product=path.startsWith('/products/') ? bySlug(path.slice('/products/'.length)) : undefined
  const page=product?<Detail key={product.id} product={product}/>:path==='/'?<Home/>:path==='/products'?<Products/>:
    path==='/compare'?<Compare/>:path==='/media'?<Media/>:path==='/about'?<About/>:<NotFound/>
  const video=new URLSearchParams(route.search).get('video')
  function closeVideo(){
    if(history.state?.bv02Video) history.back()
    else navigate(withQuery(route,'video'),true)
  }
  useEffect(()=>{document.title=path==='/'?'工业产品数字展厅｜BV-02':(product?.name??nav?.title??'页面未找到')+'｜BV-02 工业产品数字展厅'},[path,product,nav])
  return <Router.Provider value={{route,navigate}}>
    <a className="skip-link" href="#content">跳到主要内容</a>
    <header className="site-header">
      <div className="shell header-row"><Link href="/" className="site-identity" aria-label="工业产品数字展厅 BV-02 · 球阀概念展首页">
        <span className="site-mark" aria-hidden="true"><i/><i/><i/></span><span><strong>工业产品数字展厅</strong><small>BV-02 · 球阀概念展</small></span></Link>
        <nav className="site-nav" aria-label="主导航">{navigation.map(n=><Link href={n.href} key={n.href} aria-current={n.href===path||n.href==='/products'&&!!product?'page':undefined}>{n.title}</Link>)}</nav>
        <span className="edition"><i/> 概念设计展</span>
      </div>
    </header>
    <main id="content" ref={content} tabIndex={-1}>
      <Boundary key={path}><Suspense fallback={<div className="shell route-feedback" role="status">正在加载页面…</div>}>{page}</Suspense></Boundary>
    </main>
    <footer className="site-footer"><div className="shell footer-row">
      <div><strong>BV-02 工业产品数字展厅</strong><p>概念可视化与自动化展示 · 仅供设计交流</p></div>
      <nav aria-label="页脚导航"><Link href="/products">浏览产品</Link><Link href="/media">观看影片</Link><Link href="/about">项目与数据边界</Link></nav>
    </div></footer>
    {video && <Boundary key={'video:'+video}><Suspense fallback={<div className="video-loading" role="status">正在打开播放器…</div>}>
      <VideoLayer id={video} close={closeVideo}/>
    </Suspense></Boundary>}
  </Router.Provider>
}

