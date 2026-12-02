import { reviews } from './reviews'
import { chemistry } from './chemistry'
import { drafts, type Draft, type DraftSummary } from './drafts'
import { exportsApi } from './exports'

export type HistoryEvent = {
  id: string
  title: string
  author: string
  date: string
  description: string
}
export function draftEvent(draft: DraftSummary, edit?: Draft['edit']): HistoryEvent {
  return {
    id: `draft:${draft.id}:${draft.version}`,
    title: `Черновик заявки · версия ${draft.version}`,
    author: edit?.editor_id ?? 'Система',
    date: draft.created_at,
    description: edit ? `${edit.rationale} · Блоки: ${edit.changed_block_ids.join(', ')}`
      : draft.status === 'STALE' ? 'Исходные данные изменились. Требуется обновление.' : 'Версия сформирована и доступна для экспертной проверки.',
  }
}
export function mergeEvents(previous: HistoryEvent[], incoming: HistoryEvent[]): HistoryEvent[] {
  return [...new Map([...previous, ...incoming].map((item) => [item.id, item])).values()]
    .sort((a, b) => Date.parse(b.date) - Date.parse(a.date) || a.id.localeCompare(b.id))
}

export async function listProjectDrafts(projectId: string, signal: AbortSignal) {
  const all: DraftSummary[] = []
  let page: DraftSummary[]
  do {
    page = await drafts.list(projectId, all.length, signal)
    all.push(...page)
  } while (page.length === 100)
  return all
}

export async function discoveryEvents(projectId: string, runId: string, signal: AbortSignal): Promise<HistoryEvent[]> {
  const state = await reviews.discovery(projectId, runId, signal)
  return state.history.map((row) => ({
    id: `discovery:${row.id}`, title: `Уточнение материалов · версия ${row.version}`,
    author: row.reviewer_id, date: row.created_at, description: row.rationale,
  }))
}
export async function markushEvents(projectId: string, runId: string, signal: AbortSignal): Promise<HistoryEvent[]> {
  const state = await chemistry.validation(projectId, runId, signal)
  return state.reviews.map((row) => ({
    id: `markush:${row.id}`, title: `Решение по формуле Маркуша · ${row.decision}`,
    author: row.reviewer_id, date: row.created_at, description: row.rationale,
  }))
}
export async function matchEvents(projectId: string, runId: string, signal: AbortSignal): Promise<HistoryEvent[]> {
  const events: HistoryEvent[] = []
  let offset = 0
  let page
  do {
    page = await reviews.cases(projectId, runId, offset, signal)
    offset += page.length
    // Keep requests bounded while reading the server's available history for each case.
    for (let index = 0; index < page.length; index += 4) {
      const results = await Promise.allSettled(page.slice(index, index + 4).map((item) =>
        reviews.context(projectId, runId, item.id, '', signal)))
      for (const result of results) {
        if (result.status === 'rejected') throw result.reason
        for (const row of result.value.history) events.push({
          id: `match:${row.id}`, title: `Решение по сопоставлению · ${row.status}`,
          author: row.reviewer_id, date: row.created_at, description: row.rationale,
        })
      }
    }
  } while (page.length === 100)
  return events
}

export async function acceptanceEvents(projectId: string, signal: AbortSignal): Promise<HistoryEvent[]> {
  const prefix = `patentflow.export.${projectId}.`
  const known: { draftId: string; validationId: string }[] = []
  for (let index = 0; index < localStorage.length; index++) {
    const key = localStorage.key(index)
    if (!key?.startsWith(prefix)) continue
    const draftId = key.slice(prefix.length).split('.')[0]
    const validationId = localStorage.getItem(key)
    if (validationId) known.push({ draftId, validationId })
  }
  const events: HistoryEvent[] = []
  for (let index = 0; index < known.length; index += 4) {
    const results = await Promise.allSettled(known.slice(index, index + 4).map((item) =>
      exportsApi.report(projectId, item.draftId, item.validationId, signal)))
    for (const result of results) {
      if (result.status === 'rejected') throw result.reason
      const value = result.value
      if (value.acceptance) events.push({
        id: `acceptance:${value.validation_id}`, title: `Принят документ · версия ${value.report?.draft_version ?? '—'}`,
        author: value.acceptance.reviewer_id, date: value.acceptance.created_at,
        description: value.acceptance.rationale,
      })
    }
  }
  return events
}
