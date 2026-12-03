import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api, type Project, type Run } from '../api/client'
import { reviews, type Diagnostic } from '../api/reviews'
import { reviewerName, saveReviewer } from '../api/profile'

export default function WorkspaceTools({ projectId, mode, onClose, onTasks }: {
  projectId?: string; mode: 'profile' | 'notifications'; onClose: () => void; onTasks: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [project, setProject] = useState<Project | null>(null)
  const [issues, setIssues] = useState<Diagnostic[]>([])
  const [jobs, setJobs] = useState<Run[]>([])
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const [offset, setOffset] = useState(0)
  const [more, setMore] = useState(false)
  useEffect(() => { const element = dialog.current; element?.showModal(); return () => element?.close() }, [])
  useEffect(() => {
    if (!projectId) return
    const controller = new AbortController()
    async function load() {
      setBusy(true)
      try {
        if (mode === 'profile') {
          const current = await api.project(projectId!, controller.signal)
          if (!controller.signal.aborted) setProject(current)
        } else {
          const [diagnostics, runs] = await Promise.all([reviews.diagnostics(projectId!, controller.signal), api.runs(projectId!, '', offset, controller.signal)])
          if (controller.signal.aborted) return
          setIssues(diagnostics); setJobs((items) => offset ? [...items, ...runs] : runs); setMore(runs.length === 100)
        }
        setMessage('')
      } catch (error) { if (!controller.signal.aborted) setMessage(error instanceof Error ? error.message : 'Не удалось обновить состояние.') }
      finally { if (!controller.signal.aborted) setBusy(false) }
    }
    void load()
    return () => controller.abort()
  }, [projectId, mode, revision, offset])
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    try {
      const form = new FormData(event.currentTarget)
      saveReviewer(String(form.get('reviewer')))
      if (project) setProject(await api.updateProject(project.id, { expected_config_hash: project.config_hash,
        name: String(form.get('projectName')).trim(), knowledge_enabled: form.has('knowledge') }))
      setMessage('Настройки сохранены.')
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось сохранить настройки.') }
    finally { setBusy(false) }
  }
  return <dialog ref={dialog} className="workspace-dialog" onCancel={(event) => { event.preventDefault(); onClose() }}>
    <div className="content-stack">
      <button type="button" className="text-button" onClick={onClose}>Закрыть</button>
      <h2>{mode === 'profile' ? 'Профиль рабочего пространства' : 'Уведомления проекта'}</h2>
      {message && <p role="status">{message}</p>}
      {mode === 'profile' ? <>
        <p>Локальный однопользовательский режим. Имя используется для заполнения экспертных форм в этом браузере.</p>
        <form className="content-stack" key={project?.config_hash ?? 'local'} onSubmit={(event) => void save(event)}><fieldset disabled={busy}>
          <label>Имя проверяющего<input name="reviewer" required maxLength={200} defaultValue={reviewerName()} /></label>
          {project && <><label>Название проекта<input name="projectName" required maxLength={200} defaultValue={project.name} /></label>
            <label><input name="knowledge" type="checkbox" defaultChecked={(project.config.knowledge as { enabled?: boolean })?.enabled === true} />Разрешить поиск по базе знаний</label><p>Проект — {project.id}</p></>}
          <button type="submit" className="secondary-button">Сохранить настройки</button>
        </fieldset></form>
      </> : !projectId ? <p>Сначала загрузите материалы проекта.</p> : <>
        <button type="button" className="text-button" disabled={busy} onClick={() => { setOffset(0); setRevision((n) => n + 1) }}>Обновить уведомления</button>
        {!busy && !issues.length && !jobs.length && <p>Уведомлений пока нет.</p>}
        {issues.map((item, index) => <article className="panel" key={item.id ?? item.run_id ?? index}><h3>{item.code}</h3><p>{item.message}</p><p>{item.original_name ?? item.stage}</p></article>)}
        {jobs.map((item) => <article className="panel" key={item.id}><h3>{item.stage} · {({ QUEUED: 'В очереди', RUNNING: 'Выполняется', SUCCEEDED: 'Завершено', FAILED: 'Ошибка' })[item.status]}</h3><p>{item.id}</p>{item.error && <p>{item.error.message}</p>}</article>)}
        {more && <button type="button" className="text-button" disabled={busy} onClick={() => setOffset(jobs.length)}>Загрузить предыдущие события</button>}
        <button type="button" className="secondary-button" onClick={onTasks}>Открыть задачи проекта</button>
      </>}
    </div>
  </dialog>
}
