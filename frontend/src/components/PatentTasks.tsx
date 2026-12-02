import { useState } from 'react'
import { canAcceptExport } from '../api/exports'
import type { usePatentTasks } from '../hooks/usePatentTasks'
import { RefreshCw } from 'lucide-react'
import DraftPicker from './DraftPicker'

export default function PatentTasks({ workspace, onOpenDraft }: {
  workspace: ReturnType<typeof usePatentTasks>
  onOpenDraft: (draftId: string) => void
}) {
  const [message, setMessage] = useState('')
  const { draft, report, tasks, items, loading, error } = workspace
  function select(id: string) {
    try { workspace.select(id); setMessage('') }
    catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось выбрать черновик.') }
  }
  return (
    <section className="content-stack patent-tasks button-system">
      <section className="panel content-stack">
        <div className="section-heading">
          <h2>Проверка заявки</h2>
          <button type="button" className="secondary-button button--compact" disabled={loading} onClick={workspace.refresh}><RefreshCw aria-hidden="true" />Обновить задачи</button>
        </div>
        <p className="muted">Замечания к текущему черновику и его последней проверке.</p>
        {loading && <p role="status">Загрузка задач…</p>}
        {error && <p role="alert">{error}</p>}
        {message && <p role="status">{message}</p>}
        {!!items.length && <DraftPicker label="Черновик для проверки" items={items} value={draft?.id}
          disabled={loading} onChange={select} />}
        {!loading && !error && !draft && <p className="muted">Сначала сформируйте черновик на основе утверждённой формулы Маркуша.</p>}
      </section>
      {draft && <>
        {(report?.job_status === 'QUEUED' || report?.job_status === 'RUNNING') && <p role="status">Проверка документа выполняется.</p>}
        {report?.report && <p>Последняя проверка — {report.report.purpose === 'FILING_REVIEW' ? 'перед подачей' : 'структура черновика'} · {report.report.jurisdiction ?? '—'}</p>}
        {draft.status !== 'STALE' && canAcceptExport(report, draft.id, draft.version) && report?.acceptance && <p>Версию принял {report.acceptance.reviewer_id}. Замечания к данным доступны в списке задач.</p>}
        {!loading && !error && !tasks.length && <p className="muted">Открытых патентных задач для выбранной версии нет.</p>}
        <div className="issue-list">
          {tasks.map((task) => <article className="panel issue-card" key={task.id}>
            <div className="content-stack">
              <span className={`priority priority--${task.priority}`}>{task.priority === 'high' ? 'Высокий приоритет' : 'Требует проверки'}</span>
              <h2>{task.title}</h2><p>{task.description}</p>
              {task.details && <details><summary>Связанные данные</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(task.details, null, 2)}</pre></details>}
              <button type="button" className="secondary-button" onClick={() => {
                try { onOpenDraft(draft.id) }
                catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось открыть документ.') }
              }}>{task.action === 'report' ? 'Открыть проверку документа' : 'Открыть черновик'}</button>
            </div>
          </article>)}
        </div>
      </>}
    </section>
  )
}
