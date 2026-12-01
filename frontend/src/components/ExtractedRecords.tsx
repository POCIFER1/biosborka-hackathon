import { useEffect, useState } from 'react'
import { api, type SourceFile } from '../api/client'
import type { Preparation } from '../api/preparation'
import { recordsApi, resolveParseRun, parseSource, type ExtractedRecord, type ParseSource } from '../api/records'

const pageSize = 50
const recordLabels: Record<string, string> = {
  structure: 'Структура', table_row: 'Строка таблицы', sample: 'Образец',
  document_text: 'Текст документа', document_image: 'Изображение документа',
  diagnostic: 'Диагностика', synthesis: 'Синтез', synthesis_stage: 'Стадия синтеза',
  assay_result: 'Результат исследования', cross_reference: 'Ссылка на соединение',
}
const jsonStyle = { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } as const

export default function ExtractedRecords({ file, context }: { file: SourceFile; context: Preparation }) {
  const [offset, setOffset] = useState(0)
  const [issuesOnly, setIssuesOnly] = useState(false)
  const [records, setRecords] = useState<ExtractedRecord[]>([])
  const [source, setSource] = useState<ParseSource | null>(null)
  const [parseId, setParseId] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      setLoading(true)
      setRecords([])
      setMessage('')
      setError('')
      try {
        if (file.project_id !== context.projectId) throw new Error('Файл относится к другому проекту.')
        const id = await resolveParseRun(context, controller.signal)
        if (controller.signal.aborted) return
        setParseId(id)
        if (!id) {
          setMessage('Разбор ещё не запущен. Дождитесь подготовки выбранных материалов.')
          setLoading(false)
          return
        }
        const run = await api.run(id, controller.signal)
        if (run.project_id !== context.projectId || run.stage !== 'parse') {
          throw new Error('Сервер вернул другой проект или этап обработки.')
        }
        if (run.status === 'FAILED') throw new Error(run.error?.message ?? 'Разбор завершился ошибкой.')
        if (run.status !== 'SUCCEEDED') {
          if (!controller.signal.aborted) {
            setMessage('Разбор материалов выполняется…')
            timer = setTimeout(() => void load(), 1500)
          }
          return
        }
        const item = parseSource(run, file.id)
        if (!item) {
          if (!controller.signal.aborted) {
            setMessage('Эта версия файла не участвовала в текущем разборе.')
            setLoading(false)
          }
          return
        }
        const result = await recordsApi.list(id, file.id, issuesOnly, offset, pageSize, controller.signal)
        if (controller.signal.aborted) return
        if (result.some((record) => record.source_id !== file.id)) {
          throw new Error('Сервер вернул записи другого источника.')
        }
        setSource(item)
        setRecords(result)
        setLoading(false)
      } catch (error) {
        if (!controller.signal.aborted) {
          setError(error instanceof Error ? error.message : 'Не удалось получить результаты разбора.')
          setLoading(false)
        }
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [context, file.id, file.project_id, offset, issuesOnly, revision])

  const total = source ? issuesOnly ? source.records_with_issues : source.record_count : 0
  return (
    <section className="panel content-stack" aria-label="Результаты разбора выбранного файла">
      <h2>Результаты разбора</h2>
      <p>{file.original_name} · Версия {file.version}</p>
      <button type="button" className="text-button" disabled={loading} onClick={() => setRevision((value) => value + 1)}>Обновить результаты</button>
      {loading && <p role="status">{message || 'Загрузка извлечённых записей…'}</p>}
      {!loading && message && <p role="status">{message}</p>}
      {error && <p role="alert">{error}</p>}
      {source && <>
        <p>Статус файла — {source.status}. Всего записей — {source.record_count}, с замечаниями — {source.records_with_issues}.</p>
        <label><input type="checkbox" checked={issuesOnly} disabled={loading} onChange={(event) => {
          setIssuesOnly(event.target.checked)
          setOffset(0)
        }} />Только записи с замечаниями</label>
        {!!records.length && <p>Записи {offset + 1}–{offset + records.length} из {total}</p>}
        {!loading && !error && !records.length && <p className="muted">{issuesOnly ? 'Записей с замечаниями в этом файле нет.' : 'Извлечённых записей нет.'}</p>}
        <div className="hero-actions">
          <button type="button" className="text-button" disabled={loading || offset === 0} onClick={() => setOffset((value) => Math.max(0, value - pageSize))}>Предыдущие записи</button>
          <button type="button" className="text-button" disabled={loading || offset + records.length >= total} onClick={() => setOffset((value) => value + pageSize)}>Следующие записи</button>
        </div>
      </>}
      {records.map((record) => <article className="content-stack" key={record.id}>
        <h3>Запись {record.ordinal} · {recordLabels[record.record_type] ?? record.record_type}</h3>
        <p>Статус — {record.status}</p>
        <p>Источник — {JSON.stringify(record.evidence.locator)}</p>
        {!!record.issues.length && <ul>{record.issues.map((code, index) => <li key={`${code}-${index}`}>{code}</li>)}</ul>}
        <details><summary>Нормализованные значения</summary><pre style={jsonStyle}>{JSON.stringify(record.normalized_payload, null, 2)}</pre></details>
        <details><summary>Исходные значения</summary><pre style={jsonStyle}>{JSON.stringify(record.raw_payload, null, 2)}</pre></details>
        <details><summary>Исходный фрагмент</summary><pre style={jsonStyle}>{record.evidence.raw_excerpt || 'Текстовый фрагмент отсутствует.'}</pre></details>
        <details><summary>Сведения об извлечении</summary><p>Запуск {parseId}</p><p>Запись {record.id}</p><p>Фрагмент источника {record.evidence.id}</p><p>Экстрактор {record.evidence.extractor_version}</p></details>
      </article>)}
    </section>
  )
}
