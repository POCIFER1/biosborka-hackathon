import { useState } from 'react'
import { api } from '../api/client'
import { drafts, type Draft } from '../api/drafts'

const phases: Record<string, string> = { intake: 'Проверка оригиналов', discovery: 'Распознавание материалов', parse: 'Разбор документов', match: 'Сопоставление данных', analysis: 'Химический анализ', markush: 'Генерация формул', validation: 'Проверка формул', render: 'Формирование английского документа', complete: 'Готово к экспертной проверке' }
const issues: Record<string, string> = {
  SOURCE_INTERPRETATION_REQUIRED: 'В роли химика откройте «Мои задачи» и ответьте на вопросы о распознавании материалов.',
  SOURCE_STRUCTURES_REQUIRED: 'В загруженных материалах не найдены химические структуры. Добавьте файл структур SDF, чтобы продолжить формирование заявки.',
  ENGLISH_TRANSLATION_UNAVAILABLE: 'Для русских материалов настройте локальную модель перевода в .env, перезапустите приложение и повторите обработку.',
}
export default function AutomaticDraftActions({ projectId, draft, onRefresh, onTasks }: {
  projectId: string; draft: Draft; onRefresh: () => void; onTasks: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const automatic = draft.automatic!
  async function download() {
    setBusy(true)
    try {
      const blob = await drafts.previewDocument(projectId, draft.id, draft.version)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a'); link.href = url; link.download = `application-draft-v${draft.version}.docx`
      document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000)
      setMessage('Черновик DOCX передан для скачивания.')
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось скачать черновик.') }
    finally { setBusy(false) }
  }
  async function retry() {
    setBusy(true)
    try { await api.automaticRetry(projectId, draft.id); window.dispatchEvent(new Event('patentflow:automatic-updated')); onRefresh() }
    catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось продолжить обработку.') }
    finally { setBusy(false) }
  }
  return <section className="panel content-stack">
    <h2>Сформированная заявка — версия {draft.version}</h2>
    <p>Один документ доступен химику и патентному поверенному. Это доэкспертный черновик. Формулы и притязания требуют проверки перед подачей.</p>
    <p role="status">Этап — {phases[automatic.workflow.phase] ?? automatic.workflow.phase}</p>
    {automatic.status === 'PROCESSING' && <p>Формируется новая версия. Здесь сохранена предыдущая завершённая версия заявки.</p>}
    {automatic.status === 'NEEDS_REVIEW' && <p>Требуются уточнения исходных материалов или дополнительные документы. Текущий черновик сохранён.</p>}
    {automatic.status === 'FAILED' && <p role="alert">Автоматическая обработка остановилась. Текущий черновик и оригиналы сохранены.</p>}
    {automatic.issue && <p>{issues[automatic.issue.code] ?? automatic.issue.message ?? 'Проверьте исходные материалы и повторите обработку.'}</p>}
    <div className="hero-actions">
      <button type="button" className="secondary-button" disabled={busy} onClick={() => void download()}>Скачать заявку DOCX</button>
      <button type="button" className="text-button" onClick={onTasks}>Открыть задачи проверки</button>
      {automatic.status === 'FAILED' && <button type="button" className="text-button" disabled={busy} onClick={() => void retry()}>Повторить автоматическую обработку</button>}
    </div>
    {message && <p role="status">{message}</p>}
  </section>
}
