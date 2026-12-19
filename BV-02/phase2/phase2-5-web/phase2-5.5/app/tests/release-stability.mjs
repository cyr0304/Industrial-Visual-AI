import assert from 'node:assert/strict'
import {mkdir,writeFile} from 'node:fs/promises'
import {setTimeout as pause} from 'node:timers/promises'
import {chromium} from 'playwright'
import {baseURL,browserConfig} from './browser.mjs'

const name = process.argv[2] ?? 'candidate'
const minimumSeconds = Number(process.env.BV02_DURATION_SECONDS ?? 1200)
assert(Number.isFinite(minimumSeconds) && minimumSeconds >= 0)
const output = new URL('../../qa/memory/',import.meta.url)
await mkdir(output,{recursive:true})
const result = {name,baseURL,minimumSeconds,startedAt:new Date().toISOString(),status:'RUNNING',
  warmup:0, switches:[], rounds:0, playbacks:0, navigations:0, reattachments:0, recovery:[],
  errors:[], samples:[], releases:[], retired:{tested:0,remaining:0}, rawNativeRestore:[]}
const save = () => writeFile(new URL(name+'.json',output),JSON.stringify(result,null,2)+'\n')
const keys = ['a','b','b2']
const products = ['基础浮动球球阀','同系列尺寸变体球阀','三片式耳轴固定球球阀']
const counts = [21,21,66]
const browser = await chromium.launch(browserConfig)
result.browser = browser.version()
const context = await browser.newContext({viewport:{width:1440,height:900},locale:'zh-CN'})
const page = await context.newPage()
const cdp = await context.newCDPSession(page)
const stage = '.stage[data-status=ready]'
const nav = page.getByRole('navigation',{name:'主导航'})
const button = label => page.getByRole('button',{name:label,exact:true})
const click = locator => locator.evaluate(element => element.click())
const slider = (label,value) => page.getByRole('slider',{name:label,exact:true}).fill(String(value))
const diag = () => page.evaluate(() => {
  const d = window.bv02ViewerDiagnostics()
  return {product:d.productId,parts:d.parts,view:d.view,selected:d.selected?.partId ?? null,
    interaction:d.interaction,gpu:d.gpu,geometry:d.memory.geometries,textures:d.memory.textures}
})

await page.addInitScript(() => {
  window.retired = []
  window.released = []
  window.addEventListener('bv02-release',event => window.released.push(event.detail))
  const removed = new WeakSet()
  const record = element => {
    if (removed.has(element) || element.isConnected) return
    removed.add(element)
    window.retired.push(new WeakRef(element))
    if (element instanceof HTMLCanvasElement) {
      const gl = element.getContext('webgl2')
      if (gl) window.retired.push(new WeakRef(gl))
    }
  }
  new MutationObserver(records => {
    for (const mutation of records) for (const node of mutation.removedNodes) {
      if (!(node instanceof Element)) continue
      if (node.matches('canvas,video')) record(node)
      for (const element of node.querySelectorAll('canvas,video')) record(element)
    }
  }).observe(document,{childList:true,subtree:true})
  const push = history.pushState.bind(history)
  history.pushState = (state,title,href) => {
    const url = new URL(href,location.origin)
    url.searchParams.set('qa','1')
    return push(state,title,url)
  }
})
page.on('pageerror',error => result.errors.push(error.message))
page.on('request',request => {
  if (!request.url().startsWith(baseURL+'/')) result.errors.push(request.url())
})
let current = 0
async function ready(index) {
  await page.locator(stage).waitFor()
  const data = await diag()
  assert.equal(data.product,'BV02-'+keys[index].toUpperCase())
  assert.equal(data.parts,counts[index])
  assert.equal(await page.locator('canvas').count(),1)
  return data
}
function assertInitial(data) {
  assert.deepEqual([data.view,data.selected,data.interaction.explode,data.interaction.travel,data.interaction.section],
    ['hero',null,0,0,null])
}
async function switchTo(next, phase) {
  assert.notEqual(current,next)
  const from = keys[current], start = performance.now()
  await click(nav.getByRole('link',{name:'产品中心',exact:true}))
  await page.locator('.item-card').first().waitFor()
  assert.equal(await page.locator('canvas,video').count(),0)
  await click(page.getByRole('link',{name:'打开三维：'+products[next],exact:true}))
  const data = await ready(next)
  assertInitial(data)
  current = next
  if (phase) result.switches.push({from,to:keys[next],phase,ms:performance.now()-start})
}
async function formalSection() {
  await click(button('启用剖视'))
  await page.getByTestId('section-mode').filter({hasText:'已封口'}).waitFor()
}
async function sample(label) {
  await cdp.send('HeapProfiler.collectGarbage')
  await pause(50)
  await cdp.send('HeapProfiler.collectGarbage')
  const retired = await page.evaluate(() => {
    const refs = window.retired
    const alive = refs.filter(ref => ref.deref())
    window.retired = alive
    return {checked:refs.length,alive:alive.length,released:window.released.splice(0)}
  })
  result.retired.tested += retired.checked - retired.alive
  result.retired.remaining = retired.alive
  result.releases.push(...retired.released)
  const data = {...await cdp.send('Runtime.getHeapUsage'),...await cdp.send('Memory.getDOMCounters')}
  result.samples.push({label,...data})
  return data
}
const median = values => {
  const sorted = [...values].sort((a,b)=>a-b)
  const i = sorted.length >> 1
  return sorted.length%2 ? sorted[i] : (sorted[i-1]+sorted[i])/2
}
let seed = 5371
const random = max => ((seed=(Math.imul(seed,1664525)+1013904223)>>>0)%max)
async function combo(i) {
  await click(button('重置交互'))
  await formalSection()
  const search = page.getByRole('searchbox',{name:'搜索零件'})
  const id = await page.locator('.bom-row').nth(random(counts[current])).getAttribute('data-part-id')
  await search.fill(id)
  await click(page.locator(`[data-part-id="${id}"]`))
  await search.clear()
  if (current !== 2) {
    await slider('切位偏移',10+random(60))
    assert.equal((await diag()).interaction.sectionMode,'visual')
  }
  const travel = 1+random(99), explode = 1+random(99)
  await slider('开关行程',travel)
  await slider('爆炸程度',explode)
  const data = await diag()
  assert.equal(data.selected,id)
  assert.equal(data.interaction.travel,travel/100)
  assert.equal(data.interaction.explode,explode/100)
  assert.equal(data.interaction.sectionMode,current === 2 ? 'assembled-only' : 'visual')
  if (i%5===0) {
    await click(button('关闭阀门'))
    await click(button('暂停'))
  }
  await click(button('重置交互'))
  result.rounds++
}
async function playback() {
  await click(page.getByRole('link',{name:'观看宣传片',exact:true}))
  await page.waitForFunction(() => document.querySelector('video')?.currentTime > .15)
  assert.equal(await page.locator('canvas').count(),0)
  await click(button('暂停'))
  await click(button('关闭播放器'))
  await ready(current)
  assert.equal(await page.locator('video').count(),0)
  result.playbacks++
}
async function navigateAndReturn() {
  await click(nav.getByRole('link',{name:'产品对比',exact:true}))
  await page.locator('.comparison-table').waitFor()
  assert.equal(await page.locator('canvas,video').count(),0)
  await page.goBack({waitUntil:'domcontentloaded'})
  await ready(current)
  result.navigations++
}
async function restoreProbe() {
  // A separate canvas isolates the browser's real restoration event from the app's disposal policy.
  return page.evaluate(() => new Promise((resolve,reject) => {
    const canvas = document.createElement('canvas')
    const gl = canvas.getContext('webgl2')
    const ext = gl?.getExtension('WEBGL_lose_context')
    if (!ext) return reject(new Error('缺少 WEBGL_lose_context'))
    const timeout = setTimeout(() => reject(new Error('未收到原生恢复事件')),7000)
    canvas.addEventListener('webglcontextlost',event => {
      event.preventDefault()
      setTimeout(() => ext.restoreContext(),100)
    },{once:true})
    canvas.addEventListener('webglcontextrestored',() => {
      clearTimeout(timeout)
      const restored = !gl.isContextLost()
      ext.loseContext()
      resolve(restored)
    },{once:true})
    ext.loseContext()
  }))
}

try {
  await page.goto(baseURL+'/products/concept-a?view=3d&qa=1#viewer')
  result.gpu = (await ready(0)).gpu
  for (let i=0;i<30;i++) {
    for (const next of [1,2,0]) {
      await formalSection()
      await switchTo(next)
    }
    if (i%5===4) {
      await combo(i)
      result.rounds--
      await playback()
      result.playbacks--
      await navigateAndReturn()
      result.navigations--
      await sample('预热 '+(i+1))
    }
    result.warmup++
  }
  await save()
  const started = performance.now()
  // Fixed cross-product workload, then a time-based mixed route/media workload.
  for (let i=0;i<50;i++) {
    if (i%5===0) await sample('切换 '+i+' / A')
    for (const next of [1,2,0]) {
      await formalSection()
      await switchTo(next,'固定切换')
    }
    if ((i+1)%10===0) {
      console.log('固定切换',3*(i+1))
      await save()
    }
  }
  await sample('切换 50 / A')
  for (let i=0;i<100 || performance.now()-started < minimumSeconds*1000;i++) {
    if (i%4===0) await switchTo((current+1)%3,'组合操作')
    await combo(i)
    if (i%7===0) await playback()
    if (i%11===0) await navigateAndReturn()
    if (i%13===0) {
      await click(button('收起三维'))
      assert.equal(await page.locator('canvas').count(),0)
      await click(page.getByRole('link',{name:'启动三维',exact:true}))
      await ready(current)
      result.reattachments++
    }
    if ((i+1)%25===0) {
      await sample('组合 '+(i+1)+' / '+keys[current])
      result.activeSeconds = (performance.now()-started)/1000
      console.log('组合',result.rounds,'秒',Math.floor(result.activeSeconds))
      await save()
    }
    if (minimumSeconds && i>=99) await pause(400)
  }
  result.activeSeconds = (performance.now()-started)/1000
  for (const index of [0,1,2]) {
    if (index!==current) await switchTo(index,'恢复准备')
    for (let i=0;i<6;i++) {
      await formalSection()
      await page.locator('canvas').evaluate(canvas => {
        canvas.getContext('webgl2').getExtension('WEBGL_lose_context').loseContext()
      })
      await page.getByRole('alert').filter({hasText:'WebGL 图形上下文已丢失'}).waitFor()
      await page.locator('canvas').waitFor({state:'detached'})
      await click(button('重试'))
      assertInitial(await ready(index))
      result.recovery.push({product:keys[index],round:i+1})
    }
  }
  for (let i=0;i<3;i++) result.rawNativeRestore.push(await restoreProbe())
  if (current!==0) await switchTo(0,'空闲准备')
  const beforeIdle = await sample('末次空闲前 / A')
  await pause(22000)
  const idle = []
  for (let i=0;i<3;i++) idle.push(await sample('空闲 22 秒后 '+(i+1)+' / A'))
  const samples = result.samples.filter(item=>item.label.startsWith('切换 '))
  const half = Math.floor(samples.length/2)
  const metricKeys = ['usedSize','backingStorageSize','embedderHeapUsedSize','nodes','jsEventListeners','documents']
  result.heap = Object.fromEntries(metricKeys.map(key => {
    const early = median(samples.slice(0,half).map(row=>row[key]))
    const late = median(samples.slice(-half).map(row=>row[key]))
    const idleValue = median(idle.map(row=>row[key]))
    const tolerance = ['nodes','jsEventListeners','documents'].includes(key) ? 0 : Math.max(65536,Math.round(early*.01))
    const growth = late-early
    const idleGrowth = idleValue-late
    return [key,{early,late,idle:idleValue,growth,idleGrowth,lastIdleDelta:idleValue-beforeIdle[key],
      tolerance,passed:growth<=tolerance && idleGrowth<=tolerance}]
  }))
  result.resourceReleasePassed = result.retired.remaining===0 && result.releases.length>=150 &&
    result.releases.every(entry=>entry.lost && entry.geometries===0 && entry.textures===0)
  assert.equal(result.switches.filter(item=>item.phase==='固定切换').length,150)
  assert(result.rounds>=100 && result.activeSeconds>=minimumSeconds)
  assert.equal(result.recovery.length,18)
  assert(result.rawNativeRestore.every(Boolean))
  assert(result.resourceReleasePassed)
  assert.deepEqual(result.errors,[])
  result.status = Object.values(result.heap).every(metric=>metric.passed) ? 'PASS' : 'FAIL'
  if (result.status==='FAIL') process.exitCode=1
} catch (error) {
  result.status='FAIL'
  result.error=error.stack
  process.exitCode=1
} finally {
  result.endedAt=new Date().toISOString()
  await save()
  await browser.close()
}
