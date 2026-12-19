import type { Definition, ManifestNode } from './types'

const hasHan = /\p{Script=Han}/u

export function sourceText(value: string | undefined): string | undefined {
  const name = value?.trim()
  if (!name || hasHan.test(name)) return name || undefined
  // Some older manifests contain UTF-8 Chinese names stored as single-byte characters.
  const bytes = Array.from(name, character => character.codePointAt(0)!)
  if (bytes.every(value => value <= 255)) {
    try {
      const decoded = new TextDecoder('utf-8', { fatal: true }).decode(Uint8Array.from(bytes))
      if (hasHan.test(decoded)) return decoded
    } catch {
      // Valid source names in other encodings or languages are not discarded.
    }
  }
  return name
}

export function sourceEntityName(node?: ManifestNode | null): string | undefined {
  const name = sourceText(node?.source_brep?.name)
  return name === 'NONE' ? undefined : name
}

export function sourceNodeName(node?: ManifestNode, definition?: Definition): string | undefined {
  if (!node) return undefined
  const entityName = sourceEntityName(node)
  // A derived solid shares its parent's definition ID; that name is not the solid's name.
  if (node.kind === 'derived_solid') return entityName
  return sourceText(definition?.source_name) || sourceText(definition?.source_product_exact_name_match?.name) || entityName
}
