import type { AutomaticApplication } from '../api/client'
import type { Draft } from '../api/drafts'
import { ListChecks } from 'lucide-react'

const stages: Record<string, string> = { intake: 'Проверка документов', discovery: 'Распознавание материалов',
  parse: 'Разбор научных данных', match: 'Сопоставление соединений', analysis: 'Химический анализ',
  markush: 'Построение формул Маркуша', validation: 'Проверка формул', render: 'Перевод и формирование документа' }

export default function MaterialDocument({ draft, message, application, pending, onTasks }: {
  draft: Draft | null; message: string; application: AutomaticApplication | null; pending: boolean; onTasks: () => void
}) {
  const processing = application?.processing
  const paused = processing?.state === 'PAUSED'
  const progress = processing?.progress
  if (pending) return <section className="panel content-stack" aria-busy={!paused} aria-live="polite">
    <h2>Формирование патентной заявки</h2>
    {paused ? <p role="alert">Обработка приостановлена. Перезапустите локальное приложение, чтобы продолжить. Уже обработанные данные сохранены.</p>
      : <><progress aria-label="Обработка документов" value={progress?.total ? progress.processed : undefined} max={progress?.total || 100} />
        <p role="status">{processing?.state === 'QUEUED' ? 'Заявка ожидает обработки.' : stages[processing?.stage ?? ''] ?? 'Обрабатываем документы и формируем итоговую заявку.'}</p></>}
    {progress && progress.total > 0 && <p>Обработано {processing?.stage === 'parse' ? 'файлов' : 'фрагментов источников'}: {progress.processed} из {progress.total}.</p>}
    <p className="muted">После завершения здесь появятся документ и замечания по недостающим или противоречивым данным.</p>
  </section>
  if (!draft) return <p role="status">{message}</p>
  return <section className="panel content-stack document-summary-card" aria-live="polite">
    <h2>Патентная заявка</h2>
    <p>Заявка сформирована. Версия {draft.version}.</p>
    <p>Недостающие данные и замечания вынесены в задачи. После дополнения материалов запустите формирование новой версии.</p>
    <div className="hero-actions">
      <button type="button" className="secondary-button" onClick={onTasks}><ListChecks aria-hidden="true" />Открыть задачи и замечания</button>
    </div>
    <details><summary>Просмотреть документ</summary><div className="content-stack">
      {draft.english_content?.map((item, index) => item.kind === 'image'
        ? <figure key={index}><img src={`data:image/png;base64,${item.image_png}`} alt={item.caption} style={{ maxWidth: '100%' }} /><figcaption>{item.caption}</figcaption></figure>
        : item.kind === 'table' ? <div key={index} style={{ overflowX: 'auto' }}><table><tbody>{item.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody></table></div>
        : item.style.startsWith('Heading') || item.style === 'Title' ? <h3 key={index}>{item.text}</h3> : <p key={index} style={{ whiteSpace: 'pre-wrap' }}>{item.text}</p>)}
    </div></details>
  </section>
}
