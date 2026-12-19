import {chromium} from 'playwright'
import {mkdir,writeFile} from 'node:fs/promises'
import os from 'node:os'
import {baseURL,browserConfig} from './browser.mjs'

const browser=await chromium.launch(browserConfig)
const output=new URL('../../qa/performance/',import.meta.url)
const cases=[['home','/','h1'],['catalog','/products','.item-card'],...['a','b','b2'].map(key=>['detail-'+key,'/products/concept-'+key,'.detail-top h1'])]
const result={environment:{os:os.version(),cpu:os.cpus()[0]?.model,ramGiB:Math.round(os.totalmem()/2**30),browser:browser.version(),node:process.version,viewport:[1440,900],mode:'Chrome 无头，Vite 本机生产预览；冷缓存使用新页面与禁用浏览器缓存'},measurements:{},viewer:[],media:[],lifecycle:{}}
const viewport={width:1440,height:900}
async function withCold(run){
 const context=await browser.newContext({viewport,locale:'zh-CN'})
 try{
  const page=await context.newPage()
  const cdp=await context.newCDPSession(page)
  await cdp.send('Network.enable')
  await cdp.send('Network.setCacheDisabled',{cacheDisabled:true})
  await run(page,cdp)
 }finally{await context.close()}
}
async function timedNavigation(page,url,selector){
 await page.goto(baseURL+url,{waitUntil:'domcontentloaded'})
 await page.locator(selector).first().waitFor()
 return page.evaluate(()=>performance.now())
}
try{
 for(const [id,url,selector] of cases){
  const sample=[]
  for(let i=0;i<5;i++)await withCold(async page=>{
    const visible=await timedNavigation(page,url,selector)
    const next=await page.evaluate(async()=>{
      await Promise.all([...document.images].filter(img=>img.getBoundingClientRect().top<innerHeight).map(img=>img.decode().catch(()=>{})))
      return {firstViewportImagesMs:performance.now(),navigationMs:performance.getEntriesByType('navigation')[0].domContentLoadedEventEnd,
       firstContentfulPaintMs:performance.getEntriesByName('first-contentful-paint')[0]?.startTime??null,
       transferBytes:performance.getEntriesByType('resource').reduce((n,r)=>n+r.transferSize,0)}
    })
    sample.push({visibleMs:visible,...next})
  })
  result.measurements[id]=sample
 }
 for(const key of ['a','b','b2'])for(let i=0;i<5;i++)await withCold(async page=>{
  await timedNavigation(page,'/products/concept-'+key+'?qa=1','.detail-top h1')
  await page.evaluate(()=>{window.__measureClick=0;document.addEventListener('click',()=>window.__measureClick=performance.now(),{capture:true,once:true})})
  await page.getByRole('link',{name:'打开三维装配'}).click()
  await page.locator('.stage[data-status=ready]').waitFor({timeout:20000})
  const sample=await page.evaluate(()=>{
    const d=window.bv02ViewerDiagnostics()
    const glb=performance.getEntriesByType('resource').find(r=>new URL(r.name).pathname.endsWith('.glb'))
    return {clickToReadyMs:performance.now()-window.__measureClick,requestMs:glb?.duration,transferBytes:glb?.transferSize,
      firstDrawMs:d.firstDrawMs,modelMs:d.modelMs,initializationMs:d.initializationMs,parts:d.parts,renderer:d.gpu}
  })
  if(!sample.clickToReadyMs||sample.parts!==(key==='b2'?66:21)||!sample.requestMs)throw new Error('缺少模型加载时间或数据错配：'+key)
  result.viewer.push({product:key,...sample})
 })
 for(const key of ['a','b','b2'])for(let i=0;i<5;i++)await withCold(async page=>{
  await timedNavigation(page,'/products/concept-'+key,'.detail-top h1')
  await page.evaluate(()=>{
    window.__measureClick=0;window.__measurePlaying=0
    document.addEventListener('click',()=>window.__measureClick=performance.now(),{capture:true,once:true})
    document.addEventListener('playing',e=>{if(e.target instanceof HTMLVideoElement&&!window.__measurePlaying)window.__measurePlaying=performance.now()},{capture:true})
  })
  await page.getByRole('link',{name:'观看宣传片',exact:true}).click()
  await page.waitForFunction(()=>window.__measurePlaying>0 && document.querySelector('video')?.currentTime>.08)
  const sample=await page.evaluate(()=>{
    const v=document.querySelector('video')
    return {clickToPlayingMs:window.__measurePlaying-window.__measureClick,observedProgressMs:performance.now()-window.__measureClick,
      videoWidth:v.videoWidth,videoHeight:v.videoHeight}
  })
  result.media.push({product:key,...sample})
 })
 const context=await browser.newContext({viewport})
 try{
  const page=await context.newPage()
  const cdp=await context.newCDPSession(page)
  await cdp.send('HeapProfiler.enable')
  await page.addInitScript(()=>{
   window.__releaseLog=[];window.__retired=[]
   window.addEventListener('bv02-release',e=>window.__releaseLog.push(e.detail))
   const next=history.pushState.bind(history)
   history.pushState=(...args)=>{
    const canvas=document.querySelector('canvas')
    if(canvas)window.__retired.push(new WeakRef(canvas))
    return next(...args)
   }
  })
  await timedNavigation(page,'/products?qa=1','.item-card')
  const menu=page.getByRole('navigation',{name:'主导航'})
  async function cycle(i,records){
   const names=['基础浮动球球阀','同系列尺寸变体球阀','三片式耳轴固定球球阀']
   await page.getByRole('link',{name:'打开三维：'+names[i%3],exact:true}).click()
   await page.locator('.stage[data-status=ready]').waitFor()
   if(await page.locator('canvas').count()!==1)throw new Error('同时存在多画布')
   await page.getByRole('slider',{name:'爆炸程度'}).fill(String((i*17)%100))
   await page.getByRole('slider',{name:'开关行程'}).fill(String((i*31)%100))
   if(i%4===0){
    await page.getByRole('link',{name:'观看宣传片',exact:true}).click()
    await page.waitForFunction(()=>document.querySelector('video')?.currentTime>.07)
    if(await page.locator('canvas').count())throw new Error('播放器和 Viewer 同时挂载')
    await page.getByRole('button',{name:'关闭播放器',exact:true}).click()
    await page.locator('.stage[data-status=ready]').waitFor()
   }
   if(records){
    await cdp.send('HeapProfiler.collectGarbage')
    records.push(await cdp.send('Runtime.getHeapUsage'))
   }
   await menu.getByText('产品中心',{exact:true}).click()
   await page.locator('.item-card').first().waitFor()
   if(await page.locator('canvas,video').count())throw new Error('离页后仍存在媒体或三维画布')
  }
  // QA 参数需随路由切换，以便使用 R1 的释放事件。
  await page.evaluate(()=>{
   const next=history.pushState.bind(history)
   history.pushState=(state,title,href)=>{
    const url=new URL(href,location.origin)
    url.searchParams.set('qa','1')
    return next(state,title,url)
   }
  })
  const snapshot=async()=>{
    await cdp.send('HeapProfiler.collectGarbage')
    return {heap:await cdp.send('Runtime.getHeapUsage'),dom:await cdp.send('Memory.getDOMCounters')}
  }
  for(let i=0;i<6;i++)await cycle(i)
  const warmed=await snapshot()
  const mounted=[]
  for(let i=0;i<30;i++)await cycle(i,i%5===0?mounted:undefined)
  const final=await snapshot()
  const counts=await page.evaluate(()=>({releases:window.__releaseLog,retired:window.__retired.length,stillReachable:window.__retired.filter(r=>r.deref()).length,
    activeCanvases:document.querySelectorAll('canvas').length,activeVideo:document.querySelectorAll('video').length}))
  if(counts.releases.length!==46 || counts.releases.some(r=>r.geometries||r.textures||!r.lost)||counts.stillReachable)throw new Error('退役场景统计异常：'+JSON.stringify(counts))
  result.lifecycle={warmupCycles:6,routeCycles:30,warmed,final,heapUsedDeltaBytes:final.heap.usedSize-warmed.heap.usedSize,mounted,...counts}
 }finally{await context.close()}
 await mkdir(output,{recursive:true})
 await writeFile(new URL('raw.json',output),JSON.stringify(result,null,2)+'\n')
 console.log(JSON.stringify({environment:result.environment,measurements:Object.keys(result.measurements),viewer:result.viewer.length,media:result.media.length,
  lifecycle:{routeCycles:result.lifecycle.routeCycles,releases:result.lifecycle.releases.length,stillReachable:result.lifecycle.stillReachable,heapUsedDeltaBytes:result.lifecycle.heapUsedDeltaBytes}},null,2))
}finally{await browser.close()}

