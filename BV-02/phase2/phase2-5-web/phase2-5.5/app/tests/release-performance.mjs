import assert from 'node:assert/strict'
import {mkdir, stat, writeFile} from 'node:fs/promises'
import os from 'node:os'
import {chromium} from 'playwright'
import {baseURL, browserConfig} from './browser.mjs'

const label = process.argv[2] ?? 'candidate'
const browser = await chromium.launch(browserConfig)
const viewport = {width:1440, height:900}
const output = new URL('../../qa/performance/', import.meta.url)
const report = {
  environment: {date:new Date().toISOString(), os:os.version(), cpu:os.cpus()[0].model,
    ramBytes:os.totalmem(), browser:browser.version(), device:'Windows 笔记本，桌面视口',
    viewport, network:'127.0.0.1，Vite 生产预览，无节流；冷缓存为全新浏览器上下文'},
  pages:[], viewers:[], switches:[], videos:[], responsiveImages:[],
}
const pages = [
  ['首页','/'], ['产品中心','/products'], ['A 详情','/products/concept-a'],
  ['B 详情','/products/concept-b'], ['B2 详情','/products/concept-b2'],
  ['产品对比','/compare'], ['视频中心','/media'], ['关于项目','/about'],
]
const keys = ['a', 'b', 'b2']
const products = ['基础浮动球球阀', '同系列尺寸变体球阀', '三片式耳轴固定球球阀']
const stage = '.stage[data-status=ready]'

async function withContext(action, options = {}) {
  const context = await browser.newContext({viewport, locale:'zh-CN', ...options})
  try {
    await context.addInitScript(() => {
      window.vitals = {shift:0,longTasks:0,longTaskMs:0}
      if (PerformanceObserver.supportedEntryTypes.includes('layout-shift')) {
        new PerformanceObserver(list => {
          for (const entry of list.getEntries()) if (!entry.hadRecentInput) window.vitals.shift += entry.value
        }).observe({type:'layout-shift',buffered:true})
      }
      if (PerformanceObserver.supportedEntryTypes.includes('longtask')) {
        new PerformanceObserver(list => {
          for (const entry of list.getEntries()) {
            window.vitals.longTasks++
            window.vitals.longTaskMs += entry.duration
          }
        }).observe({type:'longtask',buffered:true})
      }
    })
    await action(await context.newPage())
  } finally {
    await context.close()
  }
}

async function open(page, path) {
  await page.goto(baseURL + path, {waitUntil:'domcontentloaded'})
  await page.locator('main h1').first().waitFor()
}

async function readPage(page) {
  await page.evaluate(async () => {
    await document.fonts.ready
    const images = [...document.images].filter(image => image.getBoundingClientRect().top < innerHeight)
    await Promise.all(images.map(image => image.decode().catch(() => {})))
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
  })
  return page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0]
    const resources = performance.getEntriesByType('resource')
    const type = pattern => resources.filter(item => pattern.test(new URL(item.name).pathname))
    const total = entries => entries.reduce((sum, entry) => sum + entry.transferSize, 0)
    const images = type(/\.webp$/)
    return {paintMs:performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? null,
      contentMs:performance.now(), domMs:nav.domContentLoadedEventEnd, htmlMs:nav.responseEnd,
      transferBytes:total([nav,...resources]), scriptBytes:total(type(/\.js$/)), imageBytes:total(images),
      imageCount:images.length, videoRequests:type(/\.mp4$/).length, modelRequests:type(/\.glb$/).length,
      ...window.vitals}
  })
}

try {
  for (const [name, path] of pages) {
    for (let i = 0; i < 5; i++) await withContext(async page => {
      await open(page,path)
      const cold = await readPage(page)
      await open(page,path)
      const warm = await readPage(page)
      assert.equal(cold.videoRequests + cold.modelRequests + warm.videoRequests + warm.modelRequests, 0)
      report.pages.push({name,path,trial:i+1,cold,warm})
    })
  }
  for (const key of keys) {
    for (let i = 0; i < 5; i++) await withContext(async page => {
      await open(page,`/products/concept-${key}?qa=1`)
      await page.evaluate(() => {
        document.addEventListener('click', () => {window.clicked = performance.now()}, {capture:true,once:true})
      })
      await page.getByRole('link',{name:'打开三维装配'}).click()
      await page.locator(stage).waitFor()
      const metric = await page.evaluate(() => {
        const d = window.bv02ViewerDiagnostics()
        const model = performance.getEntriesByType('resource').find(entry => entry.name.endsWith('.glb'))
        return {readyMs:performance.now()-window.clicked, modelMs:d.modelMs, initMs:d.initializationMs,
          firstDrawMs:d.firstDrawMs, fetchMs:model?.duration, bytes:model?.transferSize, parts:d.parts,
          gpu:d.gpu, geometry:d.memory.geometries, textures:d.memory.textures, render:d.render}
      })
      assert.equal(metric.parts,key === 'b2' ? 66 : 21)
      const canvas = page.locator('canvas')
      await canvas.scrollIntoViewIfNeeded()
      const bounds = await canvas.boundingBox()
      const x = bounds.x + bounds.width/2, y = bounds.y + bounds.height/2
      const first = await page.evaluate(() => window.bv02ViewerDiagnostics().drawCount)
      const started = performance.now()
      await page.mouse.move(x,y)
      await page.mouse.down()
      for (let j = 0; j < 45; j++) await page.mouse.move(x + 44*Math.sin(j/8),y + 24*Math.cos(j/8))
      await page.mouse.up()
      const elapsed = performance.now() - started
      const frames = await page.evaluate(() => window.bv02ViewerDiagnostics().drawCount) - first
      report.viewers.push({key,trial:i+1,fileBytes:(await stat(new URL(`../public/models/bv02-${key}.glb`,import.meta.url))).size,
        ...metric, rotation:{frames,elapsed,drawsPerSecond:frames*1000/elapsed}})
    })
  }
  await withContext(async page => {
    await open(page,'/products?qa=1')
    // Carry the existing local QA query through ordinary catalog navigation.
    await page.evaluate(() => {
      const push = history.pushState.bind(history)
      history.pushState = (state,title,href) => {
        const url = new URL(href,location.origin)
        url.searchParams.set('qa','1')
        return push(state,title,url)
      }
    })
    const menu = page.getByRole('navigation',{name:'主导航'})
    for (let i = 0; i < 12; i++) {
      const key = keys[i%3]
      const start = performance.now()
      await menu.getByRole('link',{name:'产品中心'}).click()
      await page.getByRole('link',{name:'打开三维：'+products[i%3]}).click()
      await page.locator(stage).waitFor()
      report.switches.push({key,ms:performance.now()-start})
    }
    for (const [name] of [pages[0],pages[1],pages[5],pages[6],pages[7]]) {
      const start = performance.now()
      await menu.getByRole('link',{name,exact:true}).click()
      await page.locator('main h1').first().waitFor()
      report.pages.push({name,spaNavigationMs:performance.now()-start})
    }
  })
  for (const key of keys) await withContext(async page => {
    await open(page,'/products/concept-'+key)
    await page.evaluate(() => {
      document.addEventListener('click',() => {window.clicked=performance.now()}, {capture:true,once:true})
      document.addEventListener('playing',() => {window.playing ??= performance.now()}, true)
    })
    await page.getByRole('link',{name:'观看宣传片',exact:true}).click()
    await page.waitForFunction(() => document.querySelector('video')?.currentTime > .15)
    report.videos.push(await page.evaluate(key => ({key, clickToPlayingMs:window.playing-window.clicked,
      requests:performance.getEntriesByType('resource').filter(x => x.name.endsWith('.mp4'))
        .map(x => ({path:new URL(x.name).pathname,bytes:x.transferSize,duration:x.duration}))}),key))
  })
  for (const width of [320,390,768,1440]) await withContext(async page => {
    await open(page,'/')
    await readPage(page)
    report.responsiveImages.push({width,images:await page.locator('img.product-photo').evaluateAll(images => images
      .filter(image => image.complete).map(image => ({source:new URL(image.currentSrc,location.origin).pathname,
        displayedWidth:image.getBoundingClientRect().width})))})
  }, {viewport:{width,height:900}})
  report.status = 'PASS'
} catch (error) {
  report.status = 'FAIL'
  report.error = error.stack
  throw error
} finally {
  await mkdir(output,{recursive:true})
  await writeFile(new URL(label+'.json',output),JSON.stringify(report,null,2)+'\n')
  await browser.close()
}
