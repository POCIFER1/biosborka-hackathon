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

export default function ProjectHistory({ projectId, matchRunId, discoveryRunId }: {
  projectId: string; matchRunId?: string; discoveryRunId?: string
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
      const sources: { label: string; read: () => Promise<HistoryEvent[]> }[] = [
        { label: 'Версии черновиков', read: async () => {
          const rows = await listProjectDrafts(projectId, controller.signal)
          if (!controller.signal.aborted) setItems(rows)
          return rows.map((row) => draftEvent(row))
        } },
        { label: 'Принятие документов', read: () => acceptanceEvents(projectId, controller.signal) },
      ]
      if (discoveryRunId) sources.push({
        label: 'Уточнения материалов', read: () => discoveryEvents(projectId, discoveryRunId, controller.signal),
      })
      if (matchRunId) {
        sources.push({ label: 'Сопоставление', read: () => matchEvents(projectId, matchRunId, controller.signal) })
        sources.push({ label: 'Формулы Маркуша', read: async () => {
          const raw = localStorage.getItem(`patentflow.chemistry.${projectId}.${matchRunId}`)
          const runId = raw ? JSON.parse(raw)?.markushRunId : null
          return typeof runId === 'string' ? markushEvents(projectId, runId, controller.signal) : []
        } })
      }
      const results = await Promise.allSettled(sources.map((source) => source.read()))
      if (controller.signal.aborted) return
      const collected: HistoryEvent[] = []
      const failures: string[] = []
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
  }, [projectId, matchRunId, discoveryRunId, revision])
  return (
    <section className="content-stack">
      <p className="muted">История доступных запусков проекта, решений экспертов и загруженных версий черновиков.</p>
      <button type="button" className="text-button" disabled={loading} onClick={() => setRevision((value) => value + 1)}>Обновить историю</button>
      {loading && <p role="status">Загрузка истории…</p>}
      {errors.map((error) => <p role="alert" key={error}>{error}</p>)}
      {!loading && !events.length && !errors.length && <p className="muted">Событий пока нет.</p>}
      {!!items.length && <details className="panel"><summary>Загрузить более ранние версии черновиков</summary>
        {items.map((item) => <DraftVersions key={`${item.id}-${item.version}-${revision}`} projectId={projectId} item={item} onLoaded={(rows) => setEvents((previous) => mergeEvents(previous, rows))} />)}
      </details>}
      <div className="history-list">
        {events.map((item) => <article className="panel history-card" key={item.id}>
          <div className="history-card__icon"><History aria-hidden="true" /></div>
          <div className="history-card__body">
            <div className="history-card__meta"><strong>{item.title}</strong><span>{new Date(item.date).toLocaleString('ru-RU')}</span></div>
            <p><b>{item.author}:</b> {item.description}</p>
          </div>
        </article>)}
      </div>
    </section>
  )
}
