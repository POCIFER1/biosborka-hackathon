import { useId, useRef, type ReactNode } from 'react'
import { FileText, FileType2, X } from 'lucide-react'
import type { DocumentFormat } from '../api/documentFormats'

export default function DocumentFormatButton({ children, disabled, busy, onSelect, className = 'primary-button' }: {
  children: ReactNode; disabled?: boolean; busy?: boolean
  onSelect: (format: DocumentFormat) => void; className?: string
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  function choose(format: DocumentFormat) {
    dialog.current?.close()
    onSelect(format)
  }
  return <>
    <button type="button" className={className} disabled={disabled || busy} aria-busy={busy}
      aria-haspopup="dialog" onClick={() => dialog.current?.showModal()}>{children}</button>
    <dialog ref={dialog} className="document-format-dialog" aria-labelledby={titleId}
      onClick={(event) => { if (event.target === event.currentTarget) dialog.current?.close() }}>
      <div className="section-heading">
        <h2 id={titleId}>Выберите формат документа</h2>
        <button type="button" className="ghost-icon-button" aria-label="Закрыть выбор формата" onClick={() => dialog.current?.close()}><X aria-hidden="true" /></button>
      </div>
      <p className="muted">Одна заявка, два формата для работы с документом.</p>
      <div className="document-format-options">
        <button type="button" className="secondary-button" onClick={() => choose('docx')}><FileText aria-hidden="true" /><span><strong>DOCX</strong><small>Для редактирования в Word</small></span></button>
        <button type="button" className="secondary-button" onClick={() => choose('pdf')}><FileType2 aria-hidden="true" /><span><strong>PDF</strong><small>Для просмотра и печати</small></span></button>
      </div>
    </dialog>
  </>
}
