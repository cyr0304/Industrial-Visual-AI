import { chromium } from 'playwright'
import { writeFile } from 'node:fs/promises'
import { baseURL,browserConfig } from './browser.mjs'
const browser=await chromium.launch(browserConfig)
try {
 const page=await browser.newPage({viewport:{width:1440,height:900}})
 const session=await page.context().newCDPSession(page)
 const evaluate=async expression=>{
  const result=await session.send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true})
  if(result.exceptionDetails)throw new Error(result.exceptionDetails.exception?.description??result.exceptionDetails.text)
  return result.result.value
 }
 await page.goto(baseURL+'/products?qa=1')
 await evaluate(`(async()=>{
  window.bv02Mem={retired:[],releases:[]}
  window.addEventListener('bv02-release',e=>window.bv02Mem.releases.push(e.detail))
  const original=history.pushState.bind(history)
  history.pushState=(state,title,href)=>{
   const u=new URL(href,location.origin)
   u.searchParams.set('qa','1')
   return original(state,title,u)
  }
  window.bv02Wait=async fn=>{
   for(let i=0;i<320;i++){
    const value=fn()
    if(value)return value
    await new Promise(r=>setTimeout(r,25))
   }
   throw Error('浏览器状态超时')
  }
  window.bv02Cycle=async index=>{
   const mem=window.bv02Mem, wait=window.bv02Wait
   const key=['a','b','b2'][index%3]
   const getCanvas=()=>document.querySelector('.stage[data-status=ready] canvas')
   const pick=await wait(()=>document.querySelector('.card-links a[href^="/products/concept-'+key+'?"]'))
   pick.click()
   let canvas=await wait(getCanvas)
   if(index%4===0){
    mem.retired.push(new WeakRef(canvas))
    canvas=null
    document.querySelector('.detail-top a[href*="video="]').click()
    const clip=await wait(()=>{
     const v=document.querySelector('video')
     return v?.currentTime>.08?v:null
    })
    mem.retired.push(new WeakRef(clip))
    document.querySelector('dialog button[aria-label="关闭播放器"]').click()
    await wait(()=>!document.querySelector('video'))
    canvas=await wait(getCanvas)
   }
   mem.retired.push(new WeakRef(canvas))
   document.querySelector('.site-nav a[href="/products"]').click()
   await wait(()=>document.querySelector('.item-card')&&!document.querySelector('canvas,video'))
  }
 })()`)
 await session.send('HeapProfiler.enable')
 const result=[]
 for(let count=0;count<(process.env.BV02_MEMORY_QUICK ? 2 : 4);count++){
  const size=count===0?6:12
  for(let i=0;i<size;i++)await evaluate(`window.bv02Cycle(${i})`)
  await evaluate('new Promise(resolve=>setTimeout(resolve,350))')
  await session.send('HeapProfiler.collectGarbage')
  await evaluate('new Promise(resolve=>setTimeout(resolve,200))')
  await session.send('HeapProfiler.collectGarbage')
  result.push({
   afterCycles:6+count*12,
   heap:await session.send('Runtime.getHeapUsage'),
   dom:await session.send('Memory.getDOMCounters'),
   media:await evaluate(`({old:bv02Mem.retired.length,live:bv02Mem.retired.filter(r=>r.deref()).length,releases:bv02Mem.releases.length,
    invalid:bv02Mem.releases.filter(x=>x.textures||x.geometries||!x.lost).length,active:document.querySelectorAll('canvas,video').length})`)
  })
 }
 if(result.some(x=>x.media.invalid||x.media.active||x.media.live))throw new Error(JSON.stringify(result))
 await writeFile(new URL('../../qa/performance/native-dom-lifecycle.json',import.meta.url),JSON.stringify(result,null,2)+'\n')
 console.log(JSON.stringify(result,null,2))
}finally{await browser.close()}
