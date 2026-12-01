import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api, type Project, type Run } from '../api/client'
import { knowledge, type Context, type Corpus, type ContextSettings } from '../api/knowledge'

export default function KnowledgeSearch({ projectId, purpose, onSelect }: {
  projectId: string; purpose: Context['purpose']; onSelect?: (context: Context) => void
}) {
  const [open, setOpen] = useState(false)
  const [corpora, setCorpora] = useState<Corpus[]>([])
  const [project, setProject] = useState<Project | null>(null)
  const [history, setHistory] = useState<Run[]>([])
  const [context, setContext] = useState<Context | null>(null)
  const [pending, setPending] = useState<string>()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [revision, setRevision] = useState(0)
  const lock = useRef(false)
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      setBusy(true)
      try {
        if (pending) {
          const run = await api.run(pending, controller.signal)
          if (controller.signal.aborted) return
          if (run.project_id !== projectId || run.stage !== 'knowledge') throw new Error('Запуск поиска относится к другому проекту.')
          if (run.status === 'FAILED') throw new Error(run.error?.message ?? 'Поиск завершился ошибкой.')
          if (run.status !== 'SUCCEEDED') { timer = setTimeout(() => void load(), 1500); return }
          const found = await knowledge.get(projectId, pending, controller.signal)
          if (controller.signal.aborted) return
          setContext(found); setPending(undefined)
        }
        const [settings, collections] = await Promise.all([api.project(projectId, controller.signal), knowledge.corpora(projectId, controller.signal)])
        const jobs: Run[] = []
        let page: Run[]
        do { page = await api.runs(projectId, 'knowledge', jobs.length, controller.signal); jobs.push(...page) } while (page.length === 100)
        if (controller.signal.aborted) return
        setProject(settings); setCorpora(collections); setHistory(jobs); setMessage('Поиск и доступные корпуса обновлены.')
      } catch (error) {
        if (!controller.signal.aborted) { setMessage(error instanceof Error ? error.message : 'Поиск недоступен.'); setPending(undefined) }
      } finally { if (!controller.signal.aborted) setBusy(false) }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [open, projectId, pending, revision])
  const waiting = busy || !!pending
  const enabled = (project?.config.knowledge as { enabled?: boolean } | undefined)?.enabled === true
  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (lock.current || pending) return
    lock.current = true; setBusy(true); setContext(null)
    try {
      const form = new FormData(event.currentTarget)
      const body: ContextSettings = { query: String(form.get('query')).trim(), purpose,
        limit: Number(form.get('limit')), semantic: form.has('semantic'), extract_guidance: form.has('guidance') }
      for (const key of ['corpus_version_id', 'source', 'jurisdiction', 'area', 'kind', 'published_from', 'as_of'] as const) {
        const value = String(form.get(key) ?? '').trim()
        if (value) body[key] = value
      }
      if (!body.corpus_version_id && corpora[0]) body.corpus_version_id = corpora[0].id
      const run = await knowledge.search(projectId, body)
      setPending(run.id); setMessage('Выполняется поиск…')
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось запустить поиск.'); setBusy(false) }
    finally { lock.current = false }
  }
  async function enable() {
    if (!project || lock.current || pending) return
    lock.current = true; setBusy(true)
    try { setProject(await api.updateProject(projectId, { name: project.name, expected_config_hash: project.config_hash, knowledge_enabled: true })); setRevision((n) => n + 1) }
    catch (error) { setMessage(error instanceof Error ? error.message : 'Настройка не сохранена.'); setRevision((n) => n + 1) }
    finally { lock.current = false; setBusy(false) }
  }
  async function importExcerpt(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (lock.current || pending) return
    lock.current = true; setBusy(true)
    try {
      const form = new FormData(event.currentTarget)
      const get = (key: string) => String(form.get(key)).trim()
      await knowledge.import(projectId, { name: get('corpusName'), version: get('corpusVersion'), excerpts: [{
        source: get('source'), document: get('document'), version: get('sourceVersion'), published_on: get('published_on'),
        jurisdiction: get('jurisdiction'), area: get('area'), kind: get('kind'), locator: get('locator'), text: get('text'),
      }] })
      setRevision((n) => n + 1); setMessage('Новая версия корпуса сохранена.')
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось добавить источник.') }
    finally { lock.current = false; setBusy(false) }
  }
  return <details className="panel content-stack" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>База знаний и внешние источники</summary>
    <p>Поиск выполняется по импортированным источникам. Цитаты сохраняют документ, дату и локатор. Результат поиска не устанавливает новизну формулы автоматически.</p>
    <button type="button" className="text-button" disabled={waiting} onClick={() => setRevision((n) => n + 1)}>Обновить базу знаний</button>
    {message && <p role="status">{message}</p>}
    {project && !enabled && <><p>База знаний отключена в настройках проекта.</p><button type="button" className="secondary-button" disabled={waiting} onClick={() => void enable()}>Включить базу знаний проекта</button></>}
    <form className="content-stack" onSubmit={(event) => void search(event)}><fieldset disabled={waiting || !enabled}>
      <label>Поисковый запрос<input name="query" required maxLength={200} /></label>
      <label>Корпус<select name="corpus_version_id"><option value="">{corpora[0] ? `${corpora[0].name} · ${corpora[0].version}` : 'Доступных корпусов пока нет'}</option>{corpora.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.version}</option>)}</select></label>
      <label>Юрисдикция<input name="jurisdiction" maxLength={200} /></label><label>Тематика<input name="area" maxLength={200} /></label>
      <label>Тип источника<select name="kind"><option value="">Все</option>{['PATENT', 'GUIDELINE', 'DEFINITION', 'EXAMPLE', 'REGULATION'].map((value) => <option key={value}>{value}</option>)}</select></label>
      <label>URL источника<input name="source" type="url" /></label>
      <label>Опубликовано с<input name="published_from" type="date" /></label><label>По дату<input name="as_of" type="date" /></label>
      <label>Количество фрагментов<input name="limit" type="number" min={1} max={20} defaultValue={8} required /></label>
      <label><input name="semantic" type="checkbox" />Семантический поиск при наличии векторного индекса</label>
      <label><input name="guidance" type="checkbox" />Выделить рекомендации локальной моделью</label>
      <button type="submit" className="secondary-button">Найти источники</button>
    </fieldset></form>
    {!!history.length && <label>Сохранённые поиски<select disabled={waiting} value={context?.run_id ?? ''} onChange={(event) => { setContext(null); setPending(event.target.value) }}>
      <option value="" disabled>Выберите запуск</option>{history.map((item) => <option key={item.id} value={item.id}>{item.id} · {item.status}</option>)}</select></label>}
    {context && <section className="content-stack">
      <h3>Результат поиска · {context.status}</h3>
      <p>Назначение — {context.purpose === 'PATENT_DRAFT' ? 'патентная заявка' : 'Маркуш'}</p>
      {context.issues.map((item, index) => <p key={index}>{item.code}</p>)}
      {context.citations.map((item) => <article className="panel content-stack" key={item.fragment_id}>
        <h4>{item.document} · {item.version}</h4><blockquote>{item.quote}</blockquote>
        <p>{item.published_on} · {item.jurisdiction} · {item.locator}</p>
        <a href={item.source} target="_blank" rel="noreferrer">Открыть источник</a>
      </article>)}
      {context.guidance.map((item, index) => <blockquote key={index}>{item.quote}</blockquote>)}
      {context.status !== 'VERIFIED' && <p>Проверенного контекста нет. Используется шаблон с ограничениями. Такой результат нельзя включить как подтверждённый источник заявки.</p>}
      {onSelect && context.status === 'VERIFIED' && context.purpose === 'PATENT_DRAFT' && !!context.citations.length && <button type="button" className="secondary-button" onClick={() => onSelect(context)}>Использовать проверенный контекст в заявке</button>}
    </section>}
    <details><summary>Добавить источник в новую версию корпуса</summary>
      <form className="content-stack" onSubmit={(event) => void importExcerpt(event)}><fieldset disabled={waiting}>
        {([['corpusName', 'Название корпуса'], ['corpusVersion', 'Новая версия корпуса'], ['document', 'Название документа'], ['sourceVersion', 'Версия документа'], ['jurisdiction', 'Юрисдикция документа'], ['area', 'Тематика документа'], ['locator', 'Раздел или страница']] as const).map(([name, label]) => <label key={name}>{label}<input required maxLength={200} name={name} /></label>)}
        <label>URL документа<input type="url" name="source" required /></label><label>Дата публикации<input type="date" name="published_on" required /></label>
        <label>Тип документа<select name="kind">{['PATENT', 'GUIDELINE', 'DEFINITION', 'EXAMPLE', 'REGULATION'].map((item) => <option key={item}>{item}</option>)}</select></label>
        <label>Дословный фрагмент источника<textarea required maxLength={60000} name="text" /></label>
        <button type="submit" className="secondary-button">Сохранить источник</button>
      </fieldset></form>
    </details>
  </details>
}
