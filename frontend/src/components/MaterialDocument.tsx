import { useState } from 'react'
import { drafts } from '../api/drafts'
import { useDrafts } from '../hooks/useDrafts'
import type { AutomaticApplication } from '../api/client'

export default function MaterialDocument({ projectId, application, requestedId, onTasks }: {
  projectId: string; application: AutomaticApplication | null; requestedId?: string; onTasks: () => void
}) {
  const { draft, message } = useDrafts(projectId)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = application ? (application.status !== 'SUPERSEDED' && !application.document_ready) || Boolean(requestedId && application.id !== requestedId)
    : Boolean(requestedId || localStorage.getItem(`patentflow.automatic.${projectId}`))
  if (pending) return <section className="panel content-stack" aria-busy="true" aria-live="polite">
    <h2>Формирование патентной заявки</h2>
    <progress aria-label="Обработка документов" />
    <p role="status">Обрабатываем документы, сопоставляем соединения и формируем итоговую заявку. На больших наборах это может занять десятки минут.</p>
    <p className="muted">После завершения здесь появятся документ и замечания по недостающим или противоречивым данным.</p>
  </section>
  if (!draft) return <p role="status">{message}</p>
  async function download() {
    if (!draft) return
    setBusy(true); setError('')
    try {
      const blob = await drafts.previewDocument(projectId, draft.id, draft.version)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url; link.download = `patent-application-v${draft.version}.docx`
      document.body.append(link); link.click(); link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (failure) { setError(failure instanceof Error ? failure.message : 'Не удалось скачать документ.') }
    finally { setBusy(false) }
  }
  return <section className="panel content-stack" aria-live="polite">
    <h2>Патентная заявка</h2>
    <p>Заявка сформирована. Версия {draft.version}.</p>
    <p>Недостающие данные и замечания вынесены в задачи. После дополнения материалов запустите формирование новой версии.</p>
    <div className="hero-actions">
      <button type="button" className="primary-button" disabled={busy} onClick={() => void download()}>Скачать документ DOCX</button>
      <button type="button" className="text-button" onClick={onTasks}>Открыть задачи и замечания</button>
    </div>
    {error && <p role="alert">{error}</p>}
    <details><summary>Просмотреть документ</summary><div className="content-stack">
      {draft.english_content?.map((item, index) => item.kind === 'image'
        ? <figure key={index}><img src={`data:image/png;base64,${item.image_png}`} alt={item.caption} style={{ maxWidth: '100%' }} /><figcaption>{item.caption}</figcaption></figure>
        : item.kind === 'table' ? <div key={index} style={{ overflowX: 'auto' }}><table><tbody>{item.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody></table></div>
        : item.style.startsWith('Heading') || item.style === 'Title' ? <h3 key={index}>{item.text}</h3> : <p key={index} style={{ whiteSpace: 'pre-wrap' }}>{item.text}</p>)}
    </div></details>
  </section>
}
