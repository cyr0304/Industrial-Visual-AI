import { LoadingManager } from 'three'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { ViewerError, type Manifest, type Product } from './types'
import { releaseScene } from './resources'

export const uploadTask = location.pathname.match(/\/tasks\/(upload-[a-f0-9]{16})\/viewer\/$/)?.[1]
export const assetUrl = (relative: string) => new URL(
  (uploadTask ? './cad/' : '../media/') + relative.split('/').map(encodeURIComponent).join('/'), location.href,
)
const requireLocal = (path: string) => {
  const url = new URL(path, location.href)
  if (url.protocol === 'data:' || (url.origin === location.origin && ['http:', 'https:', 'blob:'].includes(url.protocol))) return path
  throw new ViewerError('模型引用了非本地资源。')
}

async function fetchOk(url: URL, signal: AbortSignal, label: string) {
  const response = await fetch(url, { signal })
  if (!response.ok) throw new ViewerError('无法读取' + label + '（HTTP ' + response.status + '）。')
  return response
}

async function readModel(url: URL, signal: AbortSignal, progress: (value: number | null) => void) {
  const response = await fetchOk(url, signal, '模型文件')
  const size = Number(response.headers.get('content-length'))
  if (!size || !response.body || response.headers.has('content-encoding')) return response.arrayBuffer()
  const reader = response.body.getReader()
  const data = new Uint8Array(size)
  let used = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      data.set(value, used)
      used += value.byteLength
      progress(Math.min(100, Math.floor(used / size * 100)))
    }
  } finally {
    reader.releaseLock()
  }
  if (used !== size) throw new ViewerError('模型文件读取不完整。')
  return data.buffer
}

export async function loadProduct(product: Product, parent: AbortSignal, progress: (value: number | null) => void) {
  const signal = AbortSignal.any([parent, AbortSignal.timeout(30_000)])
  const url = assetUrl(product.model)
  const started = performance.now()
  try {
    const [data, manifest] = await Promise.all([
      readModel(url, signal, progress),
      product.manifest
        ? fetchOk(assetUrl(product.manifest), signal, '场景清单').then(r => r.json() as Promise<Manifest>)
        : Promise.resolve(null),
    ])
    signal.throwIfAborted()
    if (manifest && (manifest.schema_version !== 1 || manifest.input_id !== (product.inputId ?? product.id) ||
      !Array.isArray(manifest.nodes) || !Array.isArray(manifest.definitions) ||
      (manifest.units && manifest.units.glb !== 'm'))) {
      throw new ViewerError('场景清单版本、产品标识、节点或单位不匹配。')
    }
    const expected = manifest?.artifacts?.glb?.sha256
    if (expected) {
      const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)),
        byte => byte.toString(16).padStart(2, '0')).join('')
      if (hash !== expected) throw new ViewerError('模型哈希与场景清单不匹配。')
    }
    const transfer = performance.now() - started
    const manager = new LoadingManager()
    manager.setURLModifier(requireLocal)
    let resourceFailed = false
    manager.onError = () => { resourceFailed = true }
    const loader = new GLTFLoader(manager)
    const parseStarted = performance.now()
    signal.throwIfAborted()
    const parsing = loader.parseAsync(data, new URL('.', url).href).then(model => {
      if (!signal.aborted && !resourceFailed) return model
      releaseScene(model.scenes)
      if (resourceFailed) throw new ViewerError('模型引用的本地资源无法读取或解码。')
      throw signal.reason
    })
    let onAbort: () => void = () => {}
    const cancelled = new Promise<never>((_, reject) => {
      onAbort = () => reject(signal.reason)
      signal.addEventListener('abort', onAbort, { once: true })
    })
    try {
      const model = await Promise.race([parsing, cancelled])
      return { model, manifest, bytes: data.byteLength, transfer, parse: performance.now() - parseStarted, started }
    } finally {
      signal.removeEventListener('abort', onAbort)
    }
  } catch (error) {
    if (parent.aborted) throw parent.reason
    if (signal.aborted) throw new ViewerError('模型加载超时，请重试。')
    if (error instanceof ViewerError) throw error
    throw new ViewerError('无法解析模型或场景清单，请检查本地文件后重试。', { cause: error })
  }
}
