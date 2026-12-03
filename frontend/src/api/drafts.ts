import { request, requestResponse, type Run, type AutomaticApplication } from './client'
import type { FormulaRisk } from './formulaRisk'
import { documentMediaTypes, type DocumentFormat } from './documentFormats'

export type DraftSummary = {
  id: string
  version: number
  status: string
  approval_id: string | null
  automatic?: AutomaticApplication
  created_at: string
  stale_reason: string | null
}
export type Claim = {
  id: string
  number: number
  text: string
  dependency_ids: string[]
  fact_ids: string[]
}
export type DraftBlock = {
  id: string
  kind: string
  fact_ids: string[]
  editable?: boolean
  allowed_fact_ids?: string[]
  text?: string
  image_png?: string
  caption?: string
  claim_id?: string
  [key: string]: unknown
}
export type EnglishContent =
  | { kind: 'text'; text: string; style: string; block_id?: string }
  | { kind: 'table'; rows: string[][] }
  | { kind: 'image'; caption: string; image_png: string }

export type Draft = DraftSummary & {
  material_document?: boolean
  coverage_report?: { source_passages: number; included_passages: number; remaining_passages: number; numeric_verification: string }
  prose_suggestions?: { text: string; status: string; fact_ids: string[] }[]
  formula_priorities?: { fact_id: string; variant_id: string | null; evidence_ids: string[]; uses: string[]; risk: FormulaRisk }[]
  english_content?: EnglishContent[]
  english_translations?: Record<string, { source: string; english: string }>
  project_id: string
  edit?: { editor_id: string; rationale: string; changed_block_ids: string[] }
  validation_id?: string
  approved_variant_id?: string
  document_title?: string
  sections: { name: string; blocks: DraftBlock[] }[]
  claims: Claim[]
  fact_map: Record<string, unknown>
  evidence: Record<string, unknown>
  issues: { code: string; [key: string]: unknown }[]
}
export type DraftPlan = {
  run_id: string
  status: string
  plan: unknown
  completed_block_ids: string[]
}
export type ActivityBand = { label: string; lower?: string; upper?: string; lower_inclusive: boolean; upper_inclusive: boolean }
export type ActivityProfile = { assay_id: string; endpoint: string; unit: string; bands: ActivityBand[] }
export type DraftSettings = {
  approval_id: string; language: 'en'; title?: string; include_abstract?: boolean
  compound_order?: string[]; activity_profiles?: ActivityProfile[]
  external_sections?: Partial<Record<'TECHNICAL FIELD' | 'BACKGROUND', string>>
  drafting_context_ids?: string[]; suggest_prose?: boolean; request_revision?: string
}
export type DraftEdit = {
  expected_version: number
  editor_id: string
  rationale: string
  blocks: Record<string, { text: string; fact_ids: string[] }>
}
const path = (project: string) => `/projects/${project}/drafts`
const jsonBody = (body: unknown, method = 'POST') => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})
export const drafts = {
  list: (project: string, offset: number, signal?: AbortSignal) =>
    request<DraftSummary[]>(path(project) + `?offset=${offset}&limit=100`, { signal }),
  create: (project: string, settings: DraftSettings) => {
    if (settings.title) requireEnglish(settings.title)
    return request<Run>(path(project), jsonBody({ ...settings, language: 'en' }))
  },
  get: (project: string, id: string, version?: number, signal?: AbortSignal) =>
    request<Draft>(path(project) + `/${id}${version === undefined ? '' : '?version=' + version}`, { signal }),
  edit: (project: string, id: string, body: DraftEdit) => {
    Object.values(body.blocks).forEach((block) => requireEnglish(block.text))
    return request<Draft>(path(project) + '/' + id, jsonBody(body, 'PATCH'))
  },
  plan: (project: string, id: string, signal?: AbortSignal) =>
    request<DraftPlan>(path(project) + `/${id}/plan`, { signal }),
  resume: (project: string, id: string) =>
    request<{ run_id: string; status: string }>(path(project) + `/${id}/resume`, { method: 'POST' }),
  regenerate: (project: string, id: string, block: string, body: { expected_version: number; editor_id: string; rationale: string }) =>
    request<Draft>(path(project) + `/${id}/blocks/${encodeURIComponent(block)}/regenerate`, jsonBody(body)),
  previewDocument: async (project: string, id: string, version: number, format: DocumentFormat = 'docx') => {
    const response = await requestResponse(path(project) + `/${id}/preview-document?version=${version}&format=${format}`)
    if (response.headers.get('content-type')?.split(';')[0] !== documentMediaTypes[format]) throw new Error('Сервер вернул файл неожиданного формата.')
    const blob = await response.blob()
    if (!blob.size) throw new Error('Сервер вернул пустой документ.')
    return blob
  },
}

export function editableBlock(block: DraftBlock): boolean {
  return block.editable === true && typeof block.text === 'string' &&
    (block.allowed_fact_ids?.length ?? 0) > 0
}

export function requireEnglish(text: string): void {
  if (/[Ѐ-ԯ]/u.test(text)) {
    throw new Error('Текст документа должен быть на английском. Переведите заголовок или правку на английский.')
  }
}

export function documentText(draft: Draft, source: string): string {
  return Object.values(draft.english_translations ?? {}).find((item) => item.source === source)?.english ?? source
}
