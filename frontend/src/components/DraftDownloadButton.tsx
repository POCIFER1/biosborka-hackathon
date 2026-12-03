import { useState } from 'react'
import { Download, LoaderCircle } from 'lucide-react'
import { drafts, type Draft } from '../api/drafts'
import type { DocumentFormat } from '../api/documentFormats'
import DocumentFormatButton from './DocumentFormatButton'

export default function DraftDownloadButton({ projectId, draft, disabled = false, format }: {
  projectId?: string; draft?: Draft | null; disabled?: boolean; format?: DocumentFormat
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const unavailable = disabled || !projectId || !draft || !draft.automatic?.document_ready
  async function download(selected: DocumentFormat) {
    if (unavailable || busy || !projectId || !draft) return
    setBusy(true); setError('')
    try {
      const blob = await drafts.previewDocument(projectId, draft.id, draft.version, selected)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url; link.download = `patent-application-v${draft.version}.${selected}`
      document.body.append(link); link.click(); link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (failure) { setError(failure instanceof Error ? failure.message : 'Не удалось скачать документ.') }
    finally { setBusy(false) }
  }
  const content = <>{busy ? <LoaderCircle aria-hidden="true" className="button-spinner" /> : <Download aria-hidden="true" />}
    {busy ? 'Формирование файла…' : format ? `Скачать ${format.toUpperCase()}` : 'Скачать документ'}</>
  return <>
    {format ? <button type="button" className="primary-button" disabled={unavailable || busy} aria-busy={busy}
      title={unavailable ? 'Скачивание станет доступно после формирования заявки для выбранных документов' : undefined}
      onClick={() => void download(format)}>{content}</button>
      : <DocumentFormatButton disabled={unavailable} busy={busy} onSelect={(selected) => void download(selected)}>{content}</DocumentFormatButton>}
    {error && <p className="action-error" role="alert">{error}</p>}
  </>
}
