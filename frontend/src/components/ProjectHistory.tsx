import { useEffect, useRef, useState } from 'react'
import { History } from 'lucide-react'
import { drafts, type DraftSummary } from '../api/drafts'
import {
  acceptanceEvents, discoveryEvents, draftEvent, listProjectDrafts, markushEvents,
  matchEvents, mergeEvents, type HistoryEvent,
} from '../api/history'

function DraftVersions({ projectId, item, onLoaded }: {
  projectId: string; item: DraftSummary; onLoaded: (events: HistoryEvent[]) => void
}) {
  const [nextVersion, setNextVersion] = useState(item.version)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const abort = useRef<AbortController | null>(null)
  useEffect(() => () => abort.current?.abort(), [])
  async function load() {
    if (busy) return
    const controller = new AbortController()
    abort.current = controller
    setBusy(true)
    setMessage('')
    const versions = Array.from({ length: Math.min(nextVersion, 5) }, (_, index) => nextVersion - index)
    const results = await Promise.allSettled(versions.map((version) =>
      drafts.get(projectId, item.id, version, controller.signal)))
    if (controller.signal.aborted) return
    const events: HistoryEvent[] = []
    let failed = false
    for (const result of results) {
      if (result.status === 'fulfilled') events.push(draftEvent(result.value, result.value.edit))
      else failed = true
    }
    onLoaded(events)
    if (failed) setMessage('Часть версий недоступна. Повторите загрузку.')
    else setNextVersion(nextVersion - versions.length)
    setBusy(false)
  }
  return (
    <div>
      <p>Черновик {item.id} · Версия {item.version}</p>
      <button type="button" className="text-button" disabled={busy || nextVersion === 0} onClick={() => void load()}>
        {busy ? 'Загрузка…' : nextVersion ? 'Загрузить историю версий' : 'Все версии загружены'}
      </button>
      {message && <p role="status">{message}</p>}
    </div>
  )
}

export default function ProjectHistory({ projectId, matchRunId, discoveryRunId, compact = false, createdAt }: {
  projectId: string; matchRunId?: string; discoveryRunId?: string; compact?: boolean; createdAt?: string
}) {
  const [events, setEvents] = useState<HistoryEvent[]>([])
  const [items, setItems] = useState<DraftSummary[]>([])
  const [loading, setLoading] = useState(false)
  const [errors, setErrors] = useState<string[]>([])
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      setLoading(true)
      setErrors([])
      let rows: DraftSummary[] = []
      const failures: string[] = []
      try { rows = await listProjectDrafts(projectId, controller.signal) }
      catch (error) { failures.push(`Версии черновиков: ${error instanceof Error ? error.message : 'не удалось загрузить'}`) }
      if (controller.signal.aborted) return
      setItems(rows)
      const sources: { label: string; read: () => Promise<HistoryEvent[]> }[] = [
        { label: 'Версии черновиков', read: async () => rows.map((row) => draftEvent(row)) },
        { label: 'Принятие документов', read: () => acceptanceEvents(projectId, controller.signal) },
      ]
      const discoveryIds = new Set(rows.flatMap((row) => row.automatic?.workflow.discovery_id ? [row.automatic.workflow.discovery_id] : []))
      const matchIds = new Set(rows.flatMap((row) => row.automatic?.workflow.match_id ? [row.automatic.workflow.match_id] : []))
      const markushIds = new Set(rows.flatMap((row) => row.automatic?.workflow.markush_ids ?? []))
      if (discoveryRunId) discoveryIds.add(discoveryRunId)
      if (matchRunId) matchIds.add(matchRunId)
      try {
        const saved = JSON.parse(localStorage.getItem(`patentflow.preparation.${projectId}`) ?? 'null')
        if (saved?.projectId === projectId) {
          if (saved.discoveryRunId) discoveryIds.add(saved.discoveryRunId)
          if (saved.phase === 'match') matchIds.add(saved.runId)
        }
        for (const id of matchIds) {
          const value = JSON.parse(localStorage.getItem(`patentflow.chemistry.${projectId}.${id}`) ?? 'null')
          if (typeof value?.markushRunId === 'string') markushIds.add(value.markushRunId)
        }
      } catch { failures.push('Часть локальной истории недоступна. История черновиков загружена с сервера.') }
      for (const id of discoveryIds) sources.push({ label: 'Уточнения материалов', read: () => discoveryEvents(projectId, id, controller.signal) })
      for (const id of matchIds) sources.push({ label: 'Сопоставление', read: () => matchEvents(projectId, id, controller.signal) })
      for (const id of markushIds) sources.push({ label: 'Формулы Маркуша', read: () => markushEvents(projectId, id, controller.signal) })
      const results = await Promise.allSettled(sources.map((source) => source.read()))
      if (controller.signal.aborted) return
      const collected: HistoryEvent[] = createdAt ? [{ id: `project:${projectId}`, title: 'Заявка создана',
        date: createdAt, author: 'PatentFlow', description: 'Создано отдельное рабочее пространство заявки.' }] : []
      results.forEach((result, index) => {
        if (result.status === 'fulfilled') collected.push(...result.value)
        else failures.push(`${sources[index].label}: ${result.reason instanceof Error ? result.reason.message : 'не удалось загрузить'}`)
      })
      setEvents(mergeEvents([], collected))
      setErrors(failures)
      setLoading(false)
    }
    void load()
    return () => controller.abort()
  }, [projectId, matchRunId, discoveryRunId, createdAt, revision])
  return (
    <section className={`content-stack${compact ? ' application-timeline' : ''}`}>
      {!compact && <p className="muted">История доступных запусков проекта, решений экспертов и загруженных версий черновиков.</p>}
      <button type="button" className="text-button" disabled={loading} onClick={() => setRevision((value) => value + 1)}>Обновить историю</button>
      {loading && <p role="status">Загрузка истории…</p>}
      {errors.map((error) => <p role="alert" key={error}>{error}</p>)}
      {!loading && !events.length && !errors.length && <p className="muted">Событий пока нет.</p>}
      {!!items.length && <details className={compact ? undefined : 'panel'}><summary>Предыдущие версии</summary>
        {items.map((item) => <DraftVersions key={`${item.id}-${item.version}-${revision}`} projectId={projectId} item={item} onLoaded={(rows) => setEvents((previous) => mergeEvents(previous, rows))} />)}
      </details>}
      <div className="history-list">
        {events.map((item) => <article className={compact ? 'application-timeline__event' : 'panel history-card'} key={item.id}>
          {!compact && <div className="history-card__icon"><History aria-hidden="true" /></div>}
          <div className="history-card__body">
            <div className="history-card__meta"><strong>{item.title}</strong><span>{new Date(item.date).toLocaleString('ru-RU')}</span></div>
            <p><b>{item.author}:</b> {item.description}</p>
          </div>
        </article>)}
      </div>
    </section>
  )
}
