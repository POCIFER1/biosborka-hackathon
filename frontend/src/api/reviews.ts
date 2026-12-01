import { request } from './client'

export type DiscoveryQuestion = {
  id: string
  question: string
  source: string
  locator: Record<string, unknown>
  excerpt: string
  blocking: boolean
  status: string
  options: { id: string; label: string; requires_citation?: boolean }[]
}
export type DiscoveryAnswer = {
  question_id: string
  option_id: string
  citation?: { context_id: string; quote: string }
}
export type ExpertHistoryEntry = {
  id: string
  version: number
  reviewer_id: string
  rationale: string
  created_at: string
}
export type DiscoveryState = {
  history: ExpertHistoryEntry[]
  run_id: string
  current_run_id: string
  current: boolean
  job_status: string
  version: number
  questions: DiscoveryQuestion[]
  answers: Record<string, DiscoveryAnswer>
  contexts: { id: string; source: string; excerpt: string; locator: Record<string, unknown> }[]
}
export type ReviewStatus = 'CONFIRMED_EXPERT' | 'REJECTED' | 'AMBIGUOUS'
export type Relation = 'ALIAS_OF' | 'SAMPLE_OF' | 'RESULT_FOR_SAMPLE' | 'RESULT_FOR_COMPOUND' | 'SYNTHESIS_OF'
export type ReviewCase = {
  id: string
  record_id: string
  status: string
  relation_type: string | null
  version: number
  algorithmic_status: string
  reasons: string[]
}
export type Fragment = {
  id: string
  original_name: string
  evidence: { id: string; raw_excerpt: string | null; locator: Record<string, unknown> }
}
export type ReviewContext = ReviewCase & {
  history: (ExpertHistoryEntry & { status: string })[]
  source: Fragment
  candidates: { status: string }[]
  candidate_records: Fragment[]
  identifier_hits: Fragment[]
  document_hits: Fragment[]
  review_records: Fragment[]
}
export type ReviewDecision = {
  expected_version: number
  reviewer_id: string
  rationale: string
  status: ReviewStatus
  target_id?: string
  relation_type?: Relation
  citations: { evidence_id: string; start: number; quote: string }[]
}
export type Diagnostic = {
  id?: string
  run_id?: string
  stage: string
  code: string
  message: string
  original_name?: string
}
const discoveryPath = (project: string, run: string) => `/projects/${project}/discovery-runs/${run}`
const reviewPath = (project: string, run: string) => `/projects/${project}/match-runs/${run}/reviews`
const jsonBody = (body: unknown) => ({
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})
export const reviews = {
  discovery: (project: string, run: string, signal?: AbortSignal) =>
    request<DiscoveryState>(discoveryPath(project, run) + '/questions', { signal }),
  answer: (project: string, run: string, body: {
    expected_version: number; reviewer_id: string; rationale: string; answers: DiscoveryAnswer[]
  }) => request<{ run_id: string }>(discoveryPath(project, run) + '/answers', jsonBody(body)),
  cases: (project: string, run: string, offset: number, signal?: AbortSignal) =>
    request<ReviewCase[]>(reviewPath(project, run) + `?offset=${offset}&limit=100`, { signal }),
  context: (project: string, run: string, decision: string, query = '', signal?: AbortSignal) =>
    request<ReviewContext>(reviewPath(project, run) + `/${decision}?limit=50${query.trim() ? '&query=' + encodeURIComponent(query.trim()) : ''}`, { signal }),
  decide: (project: string, run: string, decision: string, body: ReviewDecision) =>
    request(reviewPath(project, run) + '/' + decision, jsonBody(body)),
  diagnostics: (project: string, signal?: AbortSignal) =>
    request<Diagnostic[]>(`/projects/${project}/issues`, { signal }),
}

export function citationStart(excerpt: string, quote: string): number {
  const offset = excerpt.indexOf(quote)
  if (!quote.trim() || offset < 0) throw new Error('Цитата должна дословно совпадать с фрагментом источника.')
  // Python indexes Unicode code points, while JavaScript indexes UTF-16 code units.
  return Array.from(excerpt.slice(0, offset)).length
}
