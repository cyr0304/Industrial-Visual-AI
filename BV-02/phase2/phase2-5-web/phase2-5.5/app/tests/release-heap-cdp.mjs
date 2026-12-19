import assert from 'node:assert/strict'
import {mkdir,writeFile} from 'node:fs/promises'
import {setTimeout as pause} from 'node:timers/promises'
import {chromium} from 'playwright'
import {baseURL,browserConfig} from './browser.mjs'
import {openMemoryBrowser} from './chromium-memory.mjs'

const label = process.argv[2] ?? 'candidate'
const warmup = Number(process.env.BV02_HEAP_WARMUP ?? 30)
const includeVideo = process.env.BV02_HEAP_VIDEO !== '0'
const raw = process.env.BV02_HEAP_TRANSPORT !== 'playwright'
const cacheMotionQuery = process.env.BV02_HEAP_REUSE_MOTION_QUERY === '1'
assert(Number.isInteger(warmup) && warmup>=30)
const folder = new URL('../../qa/memory/',import.meta.url)
await mkdir(folder,{recursive:true})
const viewport = {width:1440,height:900}
const listeners = new Map()
const native = raw ? await openMemoryBrowser(viewport,event=>{
  for (const callback of listeners.get(event.method) ?? []) callback(event.params)
}) : null
const browser = raw ? null : await chromium.launch(browserConfig)
const page = raw ? null : await browser.newPage({viewport,locale:'zh-CN'})
const cdp = raw ? {
  send:native.session.send,
  on(method,callback) {
    if (!listeners.has(method)) listeners.set(method,new Set())
    listeners.get(method).add(callback)
  },
  off(method,callback) { listeners.get(method)?.delete(callback) },
} : await page.context().newCDPSession(page)
const result = {label,browser:raw ? native.version : browser.version(),baseURL,warmup,startsAt:new Date().toISOString(),
  samples:[],snapshots:{},retired:[],operations:0,includeVideo,cacheMotionQuery,
  transport:raw?'原生 CDP，不启用 Network 域':'Playwright 会话'}
const snapshotNatives = {}
const evaluate = async expression => {
  const response = await cdp.send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true})
  if (response.exceptionDetails) throw new Error(response.exceptionDetails.exception?.description ?? response.exceptionDetails.text)
  return response.result.value
}
const median = values => {
  const list = [...values].sort((a,b)=>a-b), i = list.length>>1
  return list.length%2 ? list[i] : (list[i-1]+list[i])/2
}
async function sample(name) {
  await pause(150)
  await cdp.send('HeapProfiler.collectGarbage')
  await cdp.send('HeapProfiler.collectGarbage')
  const info = await evaluate('window.qaTake()')
  result.retired.push(info)
  assert.equal(info.live,0)
  assert.equal(info.bad,0)
  assert.equal(info.active,0)
  assert.equal(info.weak,info.canvasAndContext+info.videos)
  const metric = {...await cdp.send('Runtime.getHeapUsage'),...await cdp.send('Memory.getDOMCounters')}
  result.samples.push({name,...metric})
  return metric
}
async function snapshot(label) {
  const chunks = []
  const collect = ({chunk}) => chunks.push(chunk)
  cdp.on('HeapProfiler.addHeapSnapshotChunk',collect)
  try {
    await cdp.send('HeapProfiler.takeHeapSnapshot',{reportProgress:false})
  } finally {
    cdp.off('HeapProfiler.addHeapSnapshotChunk',collect)
  }
  const dump = JSON.parse(chunks.join(''))
  const meta = dump.snapshot.meta
  const fields = meta.node_fields
  const indexes = Object.fromEntries(fields.map((name,index)=>[name,index]))
  const types = meta.node_types[indexes.type]
  const totals = {}
  const resources = {}
  const nativeNames = {}
  for (let i=0;i<dump.nodes.length;i+=fields.length) {
    const type = types[dump.nodes[i+indexes.type]]
    const name = dump.strings[dump.nodes[i+indexes.name]]
    const bytes = dump.nodes[i+indexes.self_size]
    totals[type] ??= {count:0,bytes:0}
    totals[type].count++
    totals[type].bytes+=bytes
    if (type==='native') {
      const safeName = name.startsWith('<') ? name.split(/[ >]/)[0]+'>' : name
      nativeNames[safeName] ??= {count:0,bytes:0}
      nativeNames[safeName].count++
      nativeNames[safeName].bytes+=bytes
      if (/Canvas|WebGL|Video|Detached/i.test(safeName)) resources[safeName] = nativeNames[safeName]
    }
  }
  snapshotNatives[label] = nativeNames
  result.snapshots[label] = {totals,resources,nodeCount:dump.snapshot.node_count}
}

try {
  const url = baseURL+'/products?qa=1'
  if (raw) {
    await cdp.send('Page.navigate',{url})
    let loaded = false
    for (let i=0;i<150&&!loaded;i++) {
      loaded = await evaluate('!!document.querySelector(".item-card")').catch(()=>false)
      if (!loaded) await pause(80)
    }
    assert(loaded,'目录加载超时')
  } else {
    await page.goto(url,{waitUntil:'domcontentloaded'})
  }
  await cdp.send('HeapProfiler.enable')
  if (cacheMotionQuery) await evaluate(`(()=>{
    const original=window.matchMedia.bind(window)
    const query='(prefers-reduced-motion: reduce)'
    const shared=original(query)
    window.matchMedia=condition=>condition===query ? shared:original(condition)
  })()`)
  await evaluate(`(()=>{
    const state={weak:[], canvasAndContext:0, videos:0, bad:0, releases:0}
    const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms))
    const wait=async check=>{
      for(let i=0;i<600;i++){
        const value=check()
        if(value) return value
        await sleep(16)
      }
      throw Error('展厅状态等待超时')
    }
    const push=history.pushState.bind(history)
    history.pushState=(data,title,href)=>{
      const url=new URL(href,location.origin)
      url.searchParams.set('qa','1')
      return push(data,title,url)
    }
    addEventListener('bv02-release',event=>{
      const e=event.detail
      state.releases++
      if(e.geometries||e.textures||!e.lost) state.bad++
    })
    const collectCanvas=canvas=>{
      state.weak.push(new WeakRef(canvas),new WeakRef(canvas.getContext('webgl2')))
      state.canvasAndContext+=2
    }
    const canvas=()=>document.querySelector('.stage[data-status=ready] canvas')
    window.qaRound=async ()=>{
      for(const key of ['a','b','b2']){
        const card=await wait(()=>document.querySelector('.card-links a[href^="/products/concept-'+key+'?"]'))
        card.click()
        collectCanvas(await wait(canvas))
        const toggle=await wait(()=>[...document.querySelectorAll('button')].find(button=>button.textContent.trim()==='启用剖视'&&!button.disabled))
        toggle.click()
        await wait(()=>document.querySelector('[data-testid=section-mode]')?.textContent.includes('已封口'))
        if(key==='b2'&&${includeVideo}){
          document.querySelector('.detail-top a[href*="video="]').click()
          const video=await wait(()=>{const el=document.querySelector('video');return el?.currentTime>.13 ? el:null})
          state.weak.push(new WeakRef(video))
          state.videos++
          document.querySelector('dialog button[aria-label="关闭播放器"]').click()
          await wait(()=>!document.querySelector('video'))
          collectCanvas(await wait(canvas))
        }
        document.querySelector('.site-nav a[href="/products"]').click()
        await wait(()=>document.querySelector('.item-card')&&!document.querySelector('canvas,video'))
      }
    }
    window.qaTake=()=>{
      const record={live:state.weak.filter(ref=>ref.deref()).length,weak:state.weak.length,
        bad:state.bad,releases:state.releases,canvasAndContext:state.canvasAndContext,videos:state.videos,
        active:document.querySelectorAll('canvas,video').length}
      state.weak.length=0
      state.bad=state.releases=state.canvasAndContext=state.videos=0
      return record
    }
  })()`)
  for (let i=0;i<warmup;i++) {
    await evaluate('window.qaRound()')
    if ((i+1)%10===0) await sample('预热 '+(i+1))
  }
  await snapshot('warm')
  for (let i=0;i<50;i++) {
    await evaluate('window.qaRound()')
    result.operations+=3
    if ((i+1)%5===0) await sample('测量 '+(i+1))
  }
  await pause(22000)
  const idle = []
  for (let i=0;i<3;i++) idle.push(await sample('空闲 '+(i+1)))
  await snapshot('idle')
  result.nativeGrowth = Object.entries(snapshotNatives.idle).map(([name,value]) => ({
    name,count:value.count-(snapshotNatives.warm[name]?.count ?? 0),
    bytes:value.bytes-(snapshotNatives.warm[name]?.bytes ?? 0),
  })).filter(row=>row.count>0 || row.bytes>0).sort((a,b)=>b.bytes-a.bytes).slice(0,20)
  const series = result.samples.filter(item=>item.name.startsWith('测量 '))
  const half = Math.floor(series.length/2)
  result.metrics = Object.fromEntries(['usedSize','backingStorageSize','embedderHeapUsedSize','nodes','jsEventListeners','documents'].map(key=>{
    const early = median(series.slice(0,half).map(row=>row[key]))
    const late = median(series.slice(-half).map(row=>row[key]))
    const end = median(idle.map(row=>row[key]))
    const tolerance = ['nodes','jsEventListeners','documents'].includes(key) ? 0 : Math.max(65536,Math.round(early*.01))
    return [key,{early,late,end,growth:late-early,idleGrowth:end-late,tolerance,passed:late-early<=tolerance&&end-late<=tolerance}]
  }))
  result.status = Object.values(result.metrics).every(metric=>metric.passed) ? 'PASS':'FAIL'
} catch (error) {
  result.status='FAIL'
  result.error=error.stack
} finally {
  result.endedAt=new Date().toISOString()
  const filename = label+'-cdp-'+warmup+(raw?'-raw':'')+(includeVideo ? '' : '-no-video')+
    (cacheMotionQuery ? '-shared-query' : '')+'.json'
  await writeFile(new URL(filename,folder),JSON.stringify(result,null,2)+'\n')
  console.log(result.status,result.metrics??result.error)
  if (result.status!=='PASS') process.exitCode=1
  if (native) await native.close()
  else await browser.close()
}
