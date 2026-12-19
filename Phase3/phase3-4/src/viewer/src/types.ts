export type Product = {
  id: string
  rev?: number
  poster?: string
  video?: string
  inputId?: string
  title: string
  model: string
  manifest?: string
  distribution?: string
}

export type Definition = {
  xde_label: string
  source_name?: string
  kind: string
  source_product_exact_name_match?: SourceRef | null
}

export type SourceRef = { step_entity: string; name?: string; id?: string }

export type ManifestNode = {
  id: string
  parent_id: string | null
  kind: string
  display_name?: string
  definition_id?: string | null
  xde_label?: string
  mesh_id?: string | null
  solid_id?: string | null
  source_occurrence?: SourceRef | null
  source_brep?: SourceRef | null
  glb_node_index: number
  glb_node_name?: string
  glb_mesh_index?: number | null
  is_reference?: boolean
}

export type Manifest = {
  schema_version: number
  input_id: string
  source_file_name?: string
  display_title?: string
  source_discrepancy?: string | null
  distribution?: string
  units?: { source_length_to_mm: number; glb: string }
  step_occurrence_count?: number
  xde_color_table_count?: number
  definitions: Definition[]
  nodes: ManifestNode[]
  artifacts?: { glb?: { sha256?: string } }
  mesh_inventory?: Record<string, { face_styles?: { style: { rgba_linear: number[]; origin: string } }[] }>
}

export type Appearance = {
  name: string
  rgba: number[]
  source: boolean
}
export type Bounds = { min: number[]; max: number[]; size: number[] }
export type GeometryInfo = {
  bounds: Bounds | null
  triangles: number
  vertices: number
  meshes: number
  solids: number
  materials: Appearance[]
}
export type PartInfo = {
  id: string
  label: string
  parent: string | null
  children: string[]
  depth: number
  source: ManifestNode | null
  definition?: Definition
  info: GeometryInfo
}
export type ModelInfo = {
  nodes: PartInfo[]
  stats: GeometryInfo
  canExpand: boolean
  bytes: number
  definitionCount: number
  instanceCount: number
  sourceColors: number
  derived: boolean
  mapped: boolean
  sourceFile?: string
  sourceFactor?: number
  discrepancy?: string | null
  scope?: string
}
export type Timings = { transfer: number; parse: number; firstFrame: number; ready: number }
export class ViewerError extends Error {}

