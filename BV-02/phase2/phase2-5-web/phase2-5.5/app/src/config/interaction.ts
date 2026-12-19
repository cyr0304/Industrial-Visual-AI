import { assetUrl, loadJson, record, requiredText, ViewerError, type Direction, type Part, type ProductAdapter } from './product'

type QuaternionValues = [number, number, number, number]
export interface NativeMotion {
  kind: 'native'
  clip: string
  targetNode: number
  targetName: string
  children: number[]
  startSeconds: number
  endSeconds: number
  samples: number
  startQuaternion: QuaternionValues
  endQuaternion: QuaternionValues
  axis: Direction
  travelDegrees: number
}

export type AxisTrack = { axis: Direction; pivot: Direction; degrees: number; partIds: string[] }
export type AxisMotion = { kind: 'axes'; seconds: number; travelDegrees: number; tracks: AxisTrack[]; inputReadout: { label: string; track: number } | null }
export type Motion = NativeMotion | AxisMotion
export type ContactEdit = { scale: number } | { x: number; shift: number }

export interface SectionAsset {
  url: string
  sha256: string
  parts: string[]
}

export interface SectionPreset {
  id: string
  label: string
  plane: { axis: 0 | 1 | 2; normalSign: -1 | 1; position: number; min: number; max: number } | null
  dynamic: boolean
  open: SectionAsset
  closed: SectionAsset | null
}

export interface InteractionConfig {
  offsets: Map<string, Direction>
  motion: Motion | null
  sections: SectionPreset[]
  intact: Set<string>
  contactEdits: Map<string, ContactEdit>
}

const bad = (label: string): never => { throw new ViewerError(label + '的数据无效。') }

function number(value: unknown, label: string): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : bad(label)
}

function integer(value: unknown, label: string): number {
  const n = number(value, label)
  return Number.isInteger(n) && n >= 0 ? n : bad(label)
}

function tuple(value: unknown, size: number, label: string): number[] {
  if (!Array.isArray(value) || value.length !== size) return bad(label)
  return value.map(x => number(x, label))
}

export async function loadInteraction(product: ProductAdapter, sha256: string, parts: Part[], signal: AbortSignal): Promise<InteractionConfig> {
  const ids = new Set(parts.map(part => part.partId))
  async function get(url: string | null, label: string) {
    if (!url) return null
    const raw = record(await loadJson(url, label, signal), label)
    if (raw.schemaVersion !== 1 || raw.productId !== product.id || raw.source_glb_sha256 !== sha256) {
      throw new ViewerError(label + '与产品或 GLB 版本不符。')
    }
    return raw
  }

  const [explosion, motion, section] = await Promise.all([
    get(product.explosion, '爆炸位置配置'),
    get(product.animation, '机械运动配置'),
    get(product.section, '剖视配置'),
  ])
  const offsets = new Map(Object.entries(explosion ? record(explosion.worldOffsets, '爆炸位置') : {})
    .map(([id, value]) => [id, tuple(value, 3, '爆炸位移') as Direction]))
  if (explosion && (offsets.size !== ids.size || [...ids].some(id => !offsets.has(id)))) bad('爆炸位置')

  function partIds(value: unknown) {
    if (!Array.isArray(value) || value.some(id => typeof id !== 'string' || !ids.has(id)) ||
        new Set(value).size !== value.length) return bad('零件实例列表')
    return value as string[]
  }

  let parsedMotion: Motion | null = null
  if (motion && motion.kind === 'native') {
    parsedMotion = {
      kind: 'native',
      clip: requiredText(motion.clip, '动作标识'),
      targetNode: integer(motion.targetNode, '运动目标节点'),
      targetName: requiredText(motion.targetName, '运动目标名称'),
      children: Array.isArray(motion.children) ? motion.children.map(x => integer(x, '联动节点')) : bad('联动节点'),
      startSeconds: number(motion.startSeconds, '运动开始时间'),
      endSeconds: number(motion.endSeconds, '运动结束时间'),
      samples: integer(motion.samples, '动作采样数'),
      startQuaternion: tuple(motion.startQuaternion, 4, '开启姿态') as QuaternionValues,
      endQuaternion: tuple(motion.endQuaternion, 4, '关闭姿态') as QuaternionValues,
      axis: tuple(motion.axis, 3, '运动方向') as Direction,
      travelDegrees: number(motion.travelDegrees, '全行程转角'),
    }
    if (parsedMotion.startSeconds < 0 || parsedMotion.endSeconds <= parsedMotion.startSeconds ||
        parsedMotion.samples < 2 || parsedMotion.travelDegrees <= 0) bad('机械运动配置')
  } else if (motion && motion.kind === 'axes') {
    if (!Array.isArray(motion.tracks) || !motion.tracks.length) return bad('转轴列表')
    const tracks = motion.tracks.map(raw => {
      const t = record(raw, '转轴')
      const axis = tuple(t.axis, 3, '转轴方向') as Direction
      const pivot = tuple(t.pivot, 3, '转轴原点') as Direction
      const degrees = number(t.degrees, '转轴角度')
      const members = partIds(t.partIds)
      if (!members.length || Math.abs(Math.hypot(...axis) - 1) > 1e-6 || !degrees) bad('转轴')
      return { axis, pivot, degrees, partIds: members }
    })
    const members = tracks.flatMap(t => t.partIds)
    const seconds = number(motion.seconds, '运动时间')
    const travelDegrees = number(motion.travelDegrees, '输出行程')
    if (new Set(members).size !== members.length || seconds <= 0 || travelDegrees <= 0) bad('独立转轴配置')
    const input = motion.inputReadout == null ? null : record(motion.inputReadout, '输入端读数')
    const inputReadout = input ? { label: requiredText(input.label, '输入端名称'), track: integer(input.track, '输入端转轴') } : null
    if (inputReadout && !tracks[inputReadout.track]) bad('输入端转轴')
    parsedMotion = { kind: 'axes', seconds, travelDegrees, tracks, inputReadout }
  } else if (motion) bad('机械策略')

  function asset(value: unknown): SectionAsset {
    const item = record(value, '剖视网格')
    const digest = requiredText(item.sha256, '剖视 SHA-256')
    if (!/^[a-f0-9]{64}$/.test(digest)) bad('剖视 SHA-256')
    return { url: assetUrl(item.url, '剖视网格路径'), sha256: digest, parts: partIds(item.parts) }
  }

  const contactEdits = new Map<string, ContactEdit>()
  if (!section) return { offsets, motion: parsedMotion, sections: [], intact: new Set(), contactEdits }
  if (!Array.isArray(section.presets) || !section.presets.length) throw new ViewerError('剖视配置缺少预设。')
  const sections = section.presets.map((entry): SectionPreset => {
    const item = record(entry, '剖视预设')
    const open = asset(item.open)
    const dynamic = item.dynamic === true
    let plane: SectionPreset['plane'] = null
    if (product.capabilities.liveClipping) {
      const axis = item.axis
      const normalSign = item.normalSign
      if ((axis !== 0 && axis !== 1 && axis !== 2) || (normalSign !== -1 && normalSign !== 1)) return bad('剖视方向')
      const position = number(item.position, '默认切位')
      const min = number(item.min, '最小切位')
      const max = number(item.max, '最大切位')
      if (min >= position || max <= position) bad('剖视范围')
      plane = { axis, normalSign, position, min, max }
    }
    if (dynamic && (parsedMotion?.kind !== 'axes' || parsedMotion.tracks.some(t => t.partIds.some(id => !open.parts.includes(id)))))
      bad('剖视联动部件')
    return { id: requiredText(item.id, '剖视标识'), label: requiredText(item.label, '剖视名称'),
      plane, dynamic, open, closed: item.closed == null ? null : asset(item.closed) }
  })
  if (new Set(sections.map(preset => preset.id)).size !== sections.length) bad('剖视标识')
  for (const [id, raw] of Object.entries(record(section.contactEdits ?? {}, '裁剪显示修正'))) {
    if (!ids.has(id)) bad('裁剪显示修正')
    const value = record(raw, '裁剪显示修正')
    if (value.scale !== undefined) {
      const scale = number(value.scale, '显示比例')
      if (scale <= 0) bad('显示比例')
      contactEdits.set(id, { scale })
    } else contactEdits.set(id, { x: number(value.x, '接触位置'), shift: number(value.shift, '显示位移') })
  }
  return { offsets, motion: parsedMotion, sections, intact: new Set(partIds(section.intact)), contactEdits }
}
