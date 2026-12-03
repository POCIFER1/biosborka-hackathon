import { reviewerName } from '../api/profile'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api, ApiError, type Run } from '../api/client'
import { exportsApi, canAcceptExport, type ExportReport, type ExportSettings } from '../api/exports'
import type { Draft } from '../api/drafts'
import type { DocumentFormat } from '../api/documentFormats'
import DocumentFormatButton from './DocumentFormatButton'

export default function DraftExport({ projectId, draft, onStale }: {
  projectId: string; draft: Draft; onStale: () => void
}) {
  const key = `patentflow.export.${projectId}.${draft.id}.${draft.version}`
  const [restored] = useState(() => {
    try {
      const id = localStorage.getItem(key)
      return { id: id ?? '', error: '' }
    } catch { return { id: '', error: 'Не удалось восстановить проверку документа.' } }
  })
  const [validationId, setValidationId] = useState(restored.id)
  const [report, setReport] = useState<ExportReport | null>(null)
  const [purpose, setPurpose] = useState<ExportSettings['purpose']>('STRUCTURAL_DRAFT')
  const [jurisdiction, setJurisdiction] = useState<ExportSettings['jurisdiction']>('PCT')
  const [polling, setPolling] = useState(false)
  const [acting, setActing] = useState(false)
  const [message, setMessage] = useState(restored.error)
  const [revision, setRevision] = useState(0)
  const lock = useRef(false)
  const [history, setHistory] = useState<Run[]>([])

  useEffect(() => {
    if (!validationId) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      setPolling(true)
      try {
        const next = await exportsApi.report(projectId, draft.id, validationId, controller.signal)
        if (controller.signal.aborted) return
        setReport(next)
        if (next.job_status === 'QUEUED' || next.job_status === 'RUNNING') {
          setMessage('Проверка и сборка документа…')
          timer = setTimeout(() => void poll(), 1500)
          return
        }
        setMessage(next.report?.status === 'PASSED' ? 'Проверка пройдена.' : next.error?.message ?? 'Документ требует исправлений.')
        setPolling(false)
      } catch (error) {
        if (!controller.signal.aborted) {
          setMessage(error instanceof Error ? error.message : 'Не удалось получить отчёт.')
          setPolling(false)
        }
      }
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [projectId, draft.id, validationId, revision])

  const busy = acting || polling
  const passed = canAcceptExport(report, draft.id, draft.version)
  const current = draft.status !== 'STALE' && !!draft.english_content

  async function act(action: () => Promise<void>) {
    if (lock.current || busy) return
    lock.current = true
    setActing(true)
    setMessage('')
    try { await action() }
    catch (error) {
      setMessage(error instanceof Error ? error.message : 'Операция не выполнена.')
      if (error instanceof ApiError && error.status === 409) {
        setReport(null)
        setMessage(`${error.message} Обновите черновик перед повторной проверкой.`)
      }
    } finally { lock.current = false; setActing(false) }
  }

  async function create() {
    await act(async () => {
      const run = await exportsApi.create(projectId, draft.id, {
        expected_version: draft.version, purpose, jurisdiction,
      })
      localStorage.setItem(key, run.id)
      setReport(null)
      setValidationId(run.id)
      setRevision((value) => value + 1)
    })
  }
  async function accept(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    await act(async () => {
      const next = await exportsApi.accept(projectId, draft.id, validationId, {
        reviewer_id: String(form.get('reviewer')).trim(),
        rationale: String(form.get('rationale')).trim(),
      })
      setReport(next)
      setMessage('Принятие документа сохранено.')
    })
  }
  async function download(format: DocumentFormat) {
    await act(async () => {
      const blob = await exportsApi.document(projectId, draft.id, validationId, format)
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `patent-${draft.id}-v${draft.version}.${format}`
      document.body.append(anchor)
      anchor.click()
      anchor.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      setMessage('Документ передан для скачивания.')
    })
  }

  return (
    <section className="panel content-stack">
      <h2>Проверка и экспорт документа</h2>
      <p>Проверяется версия {draft.version}. После успешной проверки требуется экспертное принятие.</p>
      <details><summary>Предыдущие проверки этой версии</summary>
        <button type="button" className="text-button" disabled={busy} onClick={() => void act(async () => {
          const all: Run[] = []; let page: Run[]
          do { page = await api.runs(projectId, 'patent_export', all.length); all.push(...page) } while (page.length === 100)
          const matching = all.filter((item) => item.result?.draft_id === draft.id && item.result?.draft_version === draft.version)
          setHistory(matching); setMessage(matching.length ? 'Проверки текущей версии загружены.' : 'Опубликованных проверок этой версии пока нет.')
        })}>Загрузить сохранённые проверки</button>
        {!!history.length && <label>Сохранённая проверка<select disabled={busy} value={validationId} onChange={(event) => {
          localStorage.setItem(key, event.target.value); setValidationId(event.target.value); setReport(null); setRevision((n) => n + 1)
        }}><option value="">Выберите отчёт</option>{history.map((item) => <option key={item.id} value={item.id}>{item.id} · {String(item.result?.status)} · {String(item.result?.purpose)}</option>)}</select></label>}
      </details>
      <fieldset disabled={busy || !current}>
        <label>Назначение проверки
          <select value={purpose} onChange={(event) => setPurpose(event.target.value as typeof purpose)}>
            <option value="STRUCTURAL_DRAFT">Проверка структуры черновика</option>
            <option value="FILING_REVIEW">Проверка перед подачей</option>
          </select>
        </label>
        <label>Юрисдикция
          <select value={jurisdiction} onChange={(event) => setJurisdiction(event.target.value as typeof jurisdiction)}>
            <option value="PCT">PCT</option><option value="EPO">EPO</option><option value="US">US</option>
          </select>
        </label>
        <button type="button" className="primary-button" onClick={() => void create()}>Проверить и собрать документ</button>
      </fieldset>
      {message && <p role="status">{message}</p>}
      {validationId && <button type="button" className="text-button" disabled={busy} onClick={() => { setReport(null); setRevision((value) => value + 1) }}>Обновить отчёт</button>}
      <button type="button" className="text-button" disabled={busy} onClick={onStale}>Обновить черновик</button>
      {report?.report && <>
        <p>Версия {report.report.draft_version} · {report.report.status} · {report.report.jurisdiction ?? '—'}</p>
        <ul>{report.report.issues.map((item, index) => <li key={index}>{item.code}{item.remediation ? ` — ${item.remediation}` : ''}</li>)}</ul>
        <details><summary>Полный отчёт проверки</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(report.report, null, 2)}</pre></details>
      </>}
      {passed && current && !report?.acceptance && (
        <form className="content-stack" onSubmit={(event) => void accept(event)}>
          <fieldset disabled={busy}>
            <label>Проверяющий<input name="reviewer" defaultValue={reviewerName()} required maxLength={200} /></label>
            <label>Основание принятия<textarea name="rationale" required maxLength={2000} /></label>
            <button type="submit" className="secondary-button">Принять проверенную версию</button>
          </fieldset>
        </form>
      )}
      {report?.acceptance && <>
        <p>Принял {report.acceptance.reviewer_id} · {new Date(report.acceptance.created_at).toLocaleString('ru-RU')}</p>
        <p>{report.acceptance.rationale}</p>
      </>}
      <DocumentFormatButton className="secondary-button" disabled={busy || !current || !passed || !report?.acceptance} onSelect={(format) => void download(format)}>Скачать документ</DocumentFormatButton>
    </section>
  )
}
