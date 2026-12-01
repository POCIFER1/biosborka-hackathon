import { api, request, type Run } from './client'
import type { Preparation } from './preparation'

export type ExtractedRecord = {
  id: string
  source_id: string
  ordinal: number
  record_type: string
  status: string
  issues: string[]
  raw_payload: Record<string, unknown>
  normalized_payload: Record<string, unknown>
  evidence: {
    id: string
    locator: Record<string, unknown>
    raw_excerpt: string | null
    extractor_version: string
  }
}
export type ParseSource = {
  source_id: string
  status: string
  record_count: number
  records_with_issues: number
}
export const recordsApi = {
  list: (runId: string, sourceId: string, issuesOnly: boolean, offset: number, limit: number, signal?: AbortSignal) => {
    const params = new URLSearchParams({
      source_id: sourceId, issues_only: String(issuesOnly), offset: String(offset), limit: String(limit),
    })
    return request<ExtractedRecord[]>(`/runs/${runId}/records?${params}`, { signal })
  },
}

export async function resolveParseRun(context: Preparation, signal: AbortSignal): Promise<string | null> {
  if (context.phase === 'parse') return context.runId
  if (context.parseRunId) return context.parseRunId
  if (!context.discoveryRunId) return null
  const discovery = await api.run(context.discoveryRunId, signal)
  if (discovery.project_id !== context.projectId || discovery.stage !== 'source_discovery') {
    throw new Error('Запуск распознавания относится к другому проекту или этапу.')
  }
  if (discovery.status === 'FAILED') throw new Error(discovery.error?.message ?? 'Распознавание материалов завершилось ошибкой.')
  return typeof discovery.result?.parse_run_id === 'string' ? discovery.result.parse_run_id : null
}

export function parseSource(run: Run, sourceId: string): ParseSource | null {
  const sources = run.result?.sources
  if (!Array.isArray(sources)) return null
  const source = sources.find((item) => item?.source_id === sourceId)
  if (!source) return null
  if (typeof source.status !== 'string' || typeof source.record_count !== 'number' ||
    typeof source.records_with_issues !== 'number') throw new Error('Сервер вернул неполный отчёт разбора файла.')
  return source
}
