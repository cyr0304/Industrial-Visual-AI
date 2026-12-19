export const views = ['hero', 'front', 'side', 'top'] as const
export type View = typeof views[number]
export type Direction = [number, number, number]
export const viewLabels: Record<View, string> = { hero: '展示', front: '正视', side: '侧视', top: '俯视' }

// 只有经过本地化的错误才可直接展示。
export class ViewerError extends Error {}

export const capabilityLabels = {
  partSelection: '零件点选', bomInspector: '零件清单', explodedView: '连续爆炸',
  mechanicalAnimation: '机械联动', sectionView: '封口剖视', liveClipping: '实时裁剪',
} as const
export type Capabilities = Record<keyof typeof capabilityLabels, boolean>
export type RegistryEntry = { id: string; name: string; config: string; partCount: number }

export interface ProductAdapter {
  id: string
  name: string
  description: string
  model: string
  capabilities: Capabilities
  parameters: Record<string, string>
  partCount: number
  bomCount: number
  bom: string | null
  camera: Record<View, Direction>
  animation: string | null
  explosion: string | null
  section: string | null
}

export interface Part {
  node: number
  name: string
  displayName: string
  partId: string
  bomId: string
  quantity: number | null
  assembly: string | null
  description: string | null
}

export function record(value: unknown, label: string): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new ViewerError(label + '格式错误。')
  }
  return value as Record<string, unknown>
}

export function requiredText(value: unknown, label: string): string {
  if (typeof value !== 'string' || !value.trim()) throw new ViewerError(label + '缺失。')
  return value
}

export function assetUrl(value: unknown, label: string): string {
  const url = requiredText(value, label)
  if (!/^\/[a-z0-9][a-z0-9_./-]*$/i.test(url) || url.includes('..')) {
    throw new ViewerError(label + '必须指向同源资源。')
  }
  return url
}

function optionalAsset(value: unknown, label: string) {
  return value === null || value === undefined ? null : assetUrl(value, label)
}

export async function requestAsset(url: string, label: string, accept: string, signal: AbortSignal): Promise<Response> {
  const response = await fetch(url, { signal, redirect: 'error', headers: { Accept: accept } })
  if (!response.ok) throw new ViewerError(label + '请求失败（HTTP ' + response.status + '）。')
  return response
}

export function assetDeadline(parent: AbortSignal, milliseconds: number) {
  const controller = new AbortController()
  const forwardAbort = () => controller.abort(parent.reason)
  if (parent.aborted) forwardAbort()
  else parent.addEventListener('abort', forwardAbort, { once: true })
  const timer = window.setTimeout(() => {
    controller.abort(new DOMException('Asset request timed out', 'TimeoutError'))
  }, milliseconds)
  return {
    signal: controller.signal,
    dispose() {
      window.clearTimeout(timer)
      parent.removeEventListener('abort', forwardAbort)
    },
  }
}

export async function loadJson(url: string, label: string, signal: AbortSignal): Promise<unknown> {
  const deadline = assetDeadline(signal, 12_000)
  const requestSignal = deadline.signal
  try {
    const response = await requestAsset(url, label, 'application/json', requestSignal)
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw new ViewerError(label + '缺失或响应类型错误。')
    }
    return await response.json()
  } catch (error) {
    if (signal.aborted) throw signal.reason
    if (requestSignal.aborted) throw new ViewerError(label + '加载超时。')
    if (error instanceof SyntaxError) throw new ViewerError(label + '的 JSON 内容无法解析。', { cause: error })
    if (error instanceof TypeError) throw new ViewerError(label + '无法连接本地服务。', { cause: error })
    throw error
  } finally {
    deadline.dispose()
  }
}

function positiveInteger(value: unknown, label: string) {
  if (typeof value !== 'number' || !Number.isInteger(value) || value <= 0)
    throw new ViewerError(label + '无效。')
  return value
}

export function parseProduct(value: unknown, id: string): ProductAdapter {
  const item = record(value, '产品配置')
  if (item.id !== id) throw new ViewerError('产品配置 ID 与注册表不符。')
  const rawCamera = record(item.camera, '相机配置')
  const camera = {} as Record<View, Direction>
  for (const view of views) {
    const v = rawCamera[view]
    if (!Array.isArray(v) || v.length !== 3 || !v.every(n => typeof n === 'number' && Number.isFinite(n))
        || Math.hypot(...v) < 0.001) {
      throw new ViewerError('相机方向无效（' + viewLabels[view] + '）。')
    }
    camera[view] = v as Direction
  }
  const rawCaps = record(item.capabilities, '产品能力')
  const capabilities = Object.fromEntries(Object.keys(capabilityLabels).map(key => {
    if (typeof rawCaps[key] !== 'boolean') throw new ViewerError('产品能力配置不完整。')
    return [key, rawCaps[key]]
  })) as Capabilities
  if (capabilities.liveClipping && !capabilities.sectionView ||
      (capabilities.partSelection || capabilities.explodedView || capabilities.sectionView) && !capabilities.bomInspector ||
      capabilities.bomInspector !== Boolean(item.bom) ||
      capabilities.explodedView !== Boolean(item.explosion) ||
      capabilities.mechanicalAnimation !== Boolean(item.animation) ||
      capabilities.sectionView !== Boolean(item.section))
    throw new ViewerError('产品能力与资源配置不符。')
  return {
    id,
    capabilities,
    parameters: Object.fromEntries(Object.entries(record(item.parameters, '产品参数'))
      .map(([key, value]) => [key, requiredText(value, '产品参数')])),
    partCount: positiveInteger(item.partCount, '实体零件数'),
    bomCount: positiveInteger(item.bomCount, '物料编号数'),
    name: requiredText(item.name, '产品名称'),
    description: requiredText(item.description, '产品说明'),
    model: assetUrl(item.model, 'GLB 路径'),
    bom: optionalAsset(item.bom, 'BOM 路径'),
    camera,
    animation: optionalAsset(item.animation, '动画配置'),
    explosion: optionalAsset(item.explosion, '爆炸配置'),
    section: optionalAsset(item.section, '剖视配置'),
  }
}

export async function loadRegistry(signal: AbortSignal): Promise<RegistryEntry[]> {
  const registry = record(await loadJson('/products/index.json', '产品注册表', signal), '产品注册表')
  if (!Object.keys(registry).length) throw new ViewerError('产品注册表没有可用产品。')
  return Object.entries(registry).map(([id, value]) => {
    if (!/^[a-z0-9-]+$/i.test(id)) throw new ViewerError('注册表中的产品编号无效。')
    const entry = record(value, '产品注册条目')
    return { id, name: requiredText(entry.name, '产品名称'),
      partCount: positiveInteger(entry.partCount, '实体零件数'),
      config: assetUrl(entry.config, '产品配置路径') }
  })
}

export async function loadProduct(entry: RegistryEntry, signal: AbortSignal) {
  const product = parseProduct(await loadJson(entry.config, '产品配置', signal), entry.id)
  if (product.name !== entry.name || product.partCount !== entry.partCount)
    throw new ViewerError('产品名称或零件数量与注册表不符。')
  return product
}

export async function loadParts(url: string, signal: AbortSignal, productId: string): Promise<{ sha256: string; parts: Map<number, Part> }> {
  const data = record(await loadJson(url, 'BOM 映射', signal), 'BOM 映射')
  if (data.productId !== productId || data.schemaVersion !== 1) {
    throw new ViewerError('BOM 映射与产品版本不符。')
  }
  if (!Array.isArray(data.parts)) throw new ViewerError('BOM 映射缺少零件列表。')
  const result = new Map<number, Part>()
  const optionalText = (value: unknown, label: string) => value == null ? null : requiredText(value, label)
  for (const raw of data.parts) {
    const item = record(raw, 'BOM 条目')
    const node = item.node
    if (typeof node !== 'number' || !Number.isInteger(node) || node < 0 || result.has(node)) {
      throw new ViewerError('BOM 节点索引无效或重复。')
    }
    const quantity = item.quantity ?? null
    if (quantity !== null && (typeof quantity !== 'number' || !Number.isInteger(quantity) || quantity < 1)) {
      throw new ViewerError('BOM 数量无效。')
    }
    if (item.mappingStatus !== 'MAPPED') throw new ViewerError('BOM 条目的映射状态无效。')
    result.set(node, { node, name: requiredText(item.name, 'BOM 对象名称'),
      displayName: requiredText(item.displayName, 'BOM 零件中文名'),
      partId: requiredText(item.partId, '零件实例标识'),
      bomId: requiredText(item.bomId ?? item.partId, 'BOM 零件编号'), quantity,
      assembly: optionalText(item.assembly, '所属装配'), description: optionalText(item.description, '零件用途') })
  }
  const sha256 = requiredText(data.source_glb_sha256, 'GLB SHA-256')
  if (!/^[a-f0-9]{64}$/.test(sha256)) throw new ViewerError('BOM 映射的 GLB SHA-256 格式错误。')
  return { sha256, parts: result }
}
