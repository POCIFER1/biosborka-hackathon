import { request, type Run } from './client'

export type Corpus = { id: string; name: string; version: string; sha256: string; embedding_version: string | null }
export type Citation = {
  source: string; document: string; version: string; published_on: string; jurisdiction: string
  area: string; kind: string; locator: string; quote: string; fragment_id: string
}
export type Context = {
  project_id: string; run_id: string; purpose: 'MARKUSH' | 'PATENT_DRAFT'
  corpus: Corpus | null; status: 'VERIFIED' | 'LIMITED' | 'FALLBACK'
  citations: Citation[]; guidance: { quote: string; kind: string; fragment_id: string }[]
  issues: { code: string }[]; fallback: { template: string[]; glossary: Record<string, string> }
}
export type ContextSettings = {
  query: string; purpose: Context['purpose']; corpus_version_id?: string; source?: string
  jurisdiction?: string; area?: string; kind?: string; published_from?: string; as_of?: string
  limit: number; semantic: boolean; extract_guidance: boolean
}
const post = (body: unknown) => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
export const knowledge = {
  corpora: (project: string, signal?: AbortSignal) => request<Corpus[]>(`/projects/${project}/knowledge-corpora`, { signal }),
  import: (project: string, body: { name: string; version: string; excerpts: (Omit<Citation, 'quote' | 'fragment_id'> & { text: string })[] }) =>
    request<Corpus>(`/projects/${project}/knowledge-corpora`, post({ ...body, project_id: project })),
  search: (project: string, body: ContextSettings) => request<Run>(`/projects/${project}/context-runs`, post(body)),
  get: (project: string, id: string, signal?: AbortSignal) => request<Context>(`/projects/${project}/context-runs/${id}`, { signal }),
}
