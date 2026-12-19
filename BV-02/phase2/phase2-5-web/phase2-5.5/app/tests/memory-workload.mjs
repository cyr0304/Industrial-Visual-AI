// This function runs inside the production page through native CDP.
export function installMemoryWorkload() {
  const products = [['a', 21], ['b', 21], ['b2', 66]]
  const totals = { switches: 0, combinations: 0, films: 0, navigations: 0, mounts: 0, recoveries: 0 }
  const retired = []
  const seen = new WeakSet()
  let released = 0
  let failedReleases = 0

  const wait = async (read, label) => {
    const deadline = performance.now() + 18000
    while (performance.now() < deadline) {
      const value = read()
      if (value) return value
      await new Promise(resolve => setTimeout(resolve, 16))
    }
    throw new Error('等待超时：' + label)
  }
  const get = selector => wait(() => document.querySelector(selector), selector)
  const button = label => wait(() => [...document.querySelectorAll('button')].find(
    element => !element.disabled && element.textContent.trim() === label), label)
  const requireState = (condition, label) => { if (!condition) throw new Error(label) }
  const diagnostic = () => window.bv02ViewerDiagnostics?.()
  const ready = (key, count) => wait(() => {
    const model = diagnostic()
    return document.querySelectorAll('.stage[data-status="ready"] canvas').length === 1 &&
      model?.productId === 'BV02-' + key.toUpperCase() && model.parts === count && model
  }, key + ' 三维就绪')
  const catalog = () => wait(() => location.pathname === '/products' &&
    document.querySelectorAll('.item-card').length === products.length &&
    !document.querySelector('canvas,video'), '产品目录且三维和影片已卸载')
  const nativeValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set
  async function input(selector, value) {
    const field = await get(selector)
    nativeValue.call(field, String(value))
    field.dispatchEvent(new Event('input', { bubbles: true }))
    field.dispatchEvent(new Event('change', { bubbles: true }))
  }

  const pushState = history.pushState.bind(history)
  history.pushState = (data, title, href) => {
    const url = new URL(href, location.href)
    url.searchParams.set('qa', '1')
    return pushState(data, title, url)
  }
  function remember(element) {
    if (element.isConnected || seen.has(element)) return
    seen.add(element)
    retired.push(new WeakRef(element))
    if (element instanceof HTMLCanvasElement) {
      const context = element.getContext('webgl2')
      if (context) retired.push(new WeakRef(context))
    }
  }
  new MutationObserver(records => {
    for (const { removedNodes } of records) for (const node of removedNodes) {
      if (!(node instanceof Element)) continue
      if (node.matches('canvas,video')) remember(node)
      for (const child of node.querySelectorAll('canvas,video')) remember(child)
    }
  }).observe(document, { childList: true, subtree: true })
  window.addEventListener('bv02-release', ({ detail }) => {
    released++
    if (!detail.lost || detail.geometries || detail.textures) failedReleases++
  })

  const initial = model => requireState(model.view === 'hero' && !model.selected &&
    !model.interaction.section && model.interaction.explode === 0 && model.interaction.travel === 0,
    '产品切换或重试后的初始状态异常')
  async function section() {
    const enable = await button('启用剖视')
    enable.click()
    await wait(() => diagnostic()?.interaction.sectionMode === 'solid', '正式封口剖视')
  }
  async function combine(key, count, round) {
    await section()
    const row = document.querySelectorAll('.bom-row')[(round * 7) % count]
    const id = row?.dataset.partId
    requireState(id, '零件映射缺失')
    await input('input[type="search"]', id)
    await wait(() => document.querySelectorAll('.bom-row').length === 1, '按实例编号检索')
    const match = await get('.bom-row')
    match.click()
    await wait(() => diagnostic()?.selected?.partId === id, '清单与模型联动')
    await input('input[type="search"]', '')
    if (key !== 'b2') {
      await input('input[aria-label="切位偏移"]', 10 + round % 60)
      await wait(() => diagnostic()?.interaction.sectionMode === 'visual', '实时裁剪')
    }
    const travel = 11 + round * 13 % 80
    const explode = 11 + round * 17 % 80
    await input('input[aria-label="开关行程"]', travel)
    await input('input[aria-label="爆炸程度"]', explode)
    await wait(() => {
      const state = diagnostic()?.interaction
      return state?.travel === travel / 100 && state.explode === explode / 100 &&
        state.sectionMode === (key === 'b2' ? 'assembled-only' : 'visual')
    }, '启闭、爆炸与剖视联动')
    const reset = await button('重置交互')
    reset.click()
    initial(diagnostic())
    totals.combinations++
  }

  window.runMemoryRound = async round => {
    for (const [key, count] of products) {
      const link = await get('.card-links a[href^="/products/concept-' + key + '?"]')
      link.click()
      initial(await ready(key, count))
      totals.switches++
      await combine(key, count, round)
      if (round % 5 === 0) {
        const open = await get('.detail-top a[href*="video="]')
        open.click()
        await wait(() => document.querySelector('video')?.currentTime > .15 &&
          !document.querySelector('canvas'), '影片播放且三维已卸载')
        const close = await get('dialog button[aria-label="关闭播放器"]')
        close.click()
        await wait(() => !document.querySelector('video'), '播放器已卸载')
        initial(await ready(key, count))
        totals.films++
      }
      if (round % 7 === 0) {
        const compare = await get('.site-nav a[href="/compare"]')
        compare.click()
        await get('.comparison-table')
        requireState(!document.querySelector('canvas,video'), '比较页面残留查看器或播放器')
        history.back()
        initial(await ready(key, count))
        totals.navigations++
      }
      if (round % 9 === 0) {
        const collapse = await button('收起三维')
        collapse.click()
        await wait(() => !document.querySelector('canvas'), '查看器已收起')
        const open = await get('.viewer-gate a[href*="view=3d"]')
        open.click()
        initial(await ready(key, count))
        totals.mounts++
      }
      if (round % 11 === 0) {
        await section()
        const canvas = await get('.stage[data-status="ready"] canvas')
        const extension = canvas.getContext('webgl2').getExtension('WEBGL_lose_context')
        requireState(extension, '浏览器缺少 WebGL 上下文恢复测试能力')
        extension.loseContext()
        await wait(() => !document.querySelector('canvas') &&
          document.querySelector('.stage[role="alert"], .stage [role="alert"]')
            ?.textContent.includes('WebGL 图形上下文已丢失'), 'WebGL 丢失反馈')
        const retry = await button('重试')
        retry.click()
        initial(await ready(key, count))
        totals.recoveries++
      }
      const back = await get('.site-nav a[href="/products"]')
      back.click()
      await catalog()
    }
  }

  window.takeMemoryCheckpoint = () => {
    requireState(location.pathname === '/products' && document.querySelectorAll('.item-card').length === 3 &&
      !document.querySelector('canvas,video,dialog'), '采样时目录状态不一致')
    const live = retired.filter(ref => ref.deref())
    const checked = retired.length
    retired.length = 0
    retired.push(...live)
    return {
      totals: { ...totals },
      checked,
      live: live.length,
      released,
      failedReleases,
      state: {
        route: location.pathname,
        elements: document.querySelectorAll('*').length,
        preload: [...document.querySelectorAll('head link[rel="modulepreload"]')].map(link => link.pathname).sort(),
      },
    }
  }
}
