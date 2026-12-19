import assert from 'node:assert/strict'
import { mkdir, writeFile } from 'node:fs/promises'
import { setTimeout as pause } from 'node:timers/promises'
import { baseURL } from './browser.mjs'
import { openMemoryBrowser } from './chromium-memory.mjs'
import { installMemoryWorkload } from './memory-workload.mjs'

const args = process.argv.slice(2)
const probe = args.includes('--probe')
const windowsOnly = args.includes('--windows-only')
const label = args.find(arg => !arg.startsWith('--')) ?? 'memory-steady'
assert(/^[a-z0-9-]+$/i.test(label), '报告标识应使用字母、数字或连字符')
assert(!(probe && windowsOnly), '请选择冒烟或独立窗口复测')
const mode = probe ? 'probe' : windowsOnly ? 'windows' : 'full'
const warmupRounds = probe ? 3 : 150
const roundsPerWindow = probe ? 5 : 50
const idleMs = probe ? 1000 : 22000
const viewport = { width: 1440, height: 900 }
const blinkQuery = 'blink::MediaQueryFeatureExpNode'
const folder = new URL('../../qa/memory/', import.meta.url)
await mkdir(folder, { recursive: true })
const result = {
  label, mode, baseURL, viewport, warmupRounds, roundsPerWindow,
  transport: '原生 CDP，Network 域关闭',
  startedAt: new Date().toISOString(), status: 'RUNNING',
  samples: [], windows: [], browserErrors: [], retired: 0,
}
const save = () => writeFile(new URL(label + '.json', folder), JSON.stringify(result, null, 2) + '\n')
let chunks = null
const browser = await openMemoryBrowser(viewport, event => {
  if (event.method === 'HeapProfiler.addHeapSnapshotChunk' && chunks) chunks.push(event.params.chunk)
  if (event.method === 'Runtime.exceptionThrown') {
    const { exception, text } = event.params.exceptionDetails
    result.browserErrors.push(exception?.description ?? text)
  }
})
const { session } = browser
result.browser = browser.version
let round = 0
let checkpointState

async function rounds(count) {
  for (let i = 0; i < count; i++) {
    await session.evaluate(index => window.runMemoryRound(index), round++)
  }
}

async function sample(label) {
  await pause(150)
  await session.send('HeapProfiler.collectGarbage')
  await session.send('HeapProfiler.collectGarbage')
  const dom = await session.send('Memory.getDOMCounters')
  const heap = await session.send('Runtime.getHeapUsage')
  const record = await session.evaluate(() => window.takeMemoryCheckpoint())
  const data = { label, ...heap, ...dom, ...record }
  result.samples.push(data)
  result.retired += record.checked - record.live
  assert.equal(record.live, 0, label + '仍有退役引用存活')
  assert.equal(record.failedReleases, 0, label + '资源退役检查失败')
  if (checkpointState) assert.deepEqual(record.state, checkpointState, label + '页面采样状态变化')
  return data
}

async function idle(label) {
  await pause(idleMs)
  const samples = []
  for (let i = 1; i <= 3; i++) samples.push(await sample(label + ' 空闲 ' + i))
  return samples
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

function summarize(series, idleSamples) {
  const half = Math.floor(series.length / 2)
  assert(half > 0)
  return Object.fromEntries(['usedSize','backingStorageSize','embedderHeapUsedSize',
    'nodes','jsEventListeners','documents'].map(key => {
    const early = median(series.slice(0, half).map(row => row[key]))
    const late = median(series.slice(-half).map(row => row[key]))
    const end = median(idleSamples.map(row => row[key]))
    const count = ['nodes','jsEventListeners','documents'].includes(key)
    const tolerance = count ? 0 : Math.max(65536, Math.round(early * .01))
    const growth = late - early
    const idleGrowth = end - late
    return [key, { early, late, end, growth, idleGrowth, tolerance,
      passed: growth <= tolerance && idleGrowth <= tolerance }]
  }))
}

async function snapshot() {
  chunks = []
  const total = {}
  try {
    await session.send('HeapProfiler.takeHeapSnapshot', { reportProgress: false })
    const { snapshot, nodes, strings } = JSON.parse(chunks.join(''))
    const { node_fields: fields, node_types: types } = snapshot.meta
    const type = fields.indexOf('type')
    const name = fields.indexOf('name')
    const size = fields.indexOf('self_size')
    for (let i = 0; i < nodes.length; i += fields.length) {
      const kind = types[type][nodes[i + type]]
      const key = kind === 'native' ? strings[nodes[i + name]] : kind
      const stat = total[key] ??= { count: 0, bytes: 0 }
      stat.count++
      stat.bytes += nodes[i + size]
    }
    return total
  } finally {
    chunks = null
  }
}

try {
  await session.send('Runtime.enable')
  await session.send('HeapProfiler.enable')
  await session.send('Page.navigate', { url: baseURL + '/products?qa=1' })
  let build
  for (let i = 0; i < 150 && !build; i++) {
    build = await session.evaluate(() => document.querySelectorAll('.item-card').length === 3 &&
      document.querySelector('script[type="module"][src]')?.getAttribute('src')).catch(() => null)
    if (!build) await pause(100)
  }
  assert(build?.startsWith('/assets/'), '测试地址应运行生产构建')
  result.build = build
  await session.evaluate(installMemoryWorkload)
  const warmBatch = probe ? 1 : 10
  for (let i = warmBatch; i <= warmupRounds; i += warmBatch) {
    await rounds(warmBatch)
    const record = await sample('预热 ' + i)
    if (i === warmupRounds) {
      checkpointState = record.state
      result.warmup = record.totals
    }
    if (i % 30 === 0 || i === warmupRounds) {
      console.log('预热轮数', i)
      await save()
    }
  }

  const probeBefore = probe ? await snapshot() : null
  if (!windowsOnly && !probe) {
    const before = await snapshot()
    const series = []
    const started = performance.now()
    const base = result.warmup
    do {
      await rounds(15)
      const mark = await sample('组合 ' + (series.length + 1))
      series.push(mark)
      result.combinationSeconds = (performance.now() - started) / 1000
      console.log('组合运行秒数', Math.floor(result.combinationSeconds))
      await save()
    } while (result.combinationSeconds < 1200)
    result.combination = Object.fromEntries(Object.entries(series.at(-1).totals).map(([key,value]) => [key,value-base[key]]))
    assert(result.combination.combinations >= 100 && result.combination.recoveries >= 18)
    assert(result.combination.films > 0 && result.combination.navigations > 0 && result.combination.mounts > 0)
    result.combinationHeap = summarize(series, await idle('组合结束'))
    const after = await snapshot()
    result.blinkMediaQueryNodes = {
      before: before[blinkQuery]?.count ?? 0,
      after: after[blinkQuery]?.count ?? 0,
    }
    result.heapSnapshotGrowth = Object.entries(after).map(([name, stats]) => ({
      name, count: stats.count - (before[name]?.count ?? 0), bytes: stats.bytes - (before[name]?.bytes ?? 0),
    })).filter(row => row.count > 0 || row.bytes > 0).sort((a,b) => b.bytes - a.bytes).slice(0, 20)
    await save()
  }

  const batch = probe ? 1 : 5
  for (let window = 1; window <= 2; window++) {
    const series = []
    for (let i = batch; i <= roundsPerWindow; i += batch) {
      await rounds(batch)
      series.push(await sample('固定 ' + window + ' / ' + i * 3))
    }
    const stats = summarize(series, await idle('固定 ' + window))
    result.windows.push({ window, switches: roundsPerWindow * 3, stats })
    console.log('固定窗口', window, stats.usedSize, stats.embedderHeapUsedSize)
    await save()
  }

  if (probe) {
    const after = await snapshot()
    result.blinkMediaQueryNodes = {
      before: probeBefore[blinkQuery]?.count ?? 0,
      after: after[blinkQuery]?.count ?? 0,
    }
    assert(result.blinkMediaQueryNodes.after <= result.blinkMediaQueryNodes.before,
      '短程复验中 Blink 媒体查询对象持续增长')
  }
  assert.deepEqual(result.browserErrors, [])
  const checks = [...result.windows.map(window => window.stats), ...(result.combinationHeap ? [result.combinationHeap] : [])]
  result.resourceRelease = 'PASS'
  result.thresholdsPassed = checks.every(stats => Object.values(stats).every(metric => metric.passed))
  result.status = probe ? 'PROBE_COMPLETED' : result.thresholdsPassed ? 'PASS' : 'FAIL'
  if (result.status === 'FAIL') process.exitCode = 1
} catch (error) {
  result.status = 'FAIL'
  result.error = error.stack
  console.error(result.error)
  process.exitCode = 1
} finally {
  result.endedAt = new Date().toISOString()
  await save()
  await browser.close()
}
