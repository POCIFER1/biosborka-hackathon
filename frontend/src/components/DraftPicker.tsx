import { useId } from 'react'
import { ChevronDown, FileText } from 'lucide-react'
import type { DraftSummary } from '../api/drafts'

export function DraftStatus({ status }: { status: string }) {
  return <span className={`draft-status${status === 'STALE' ? ' draft-status--stale' : ''}`}>
    {status === 'STALE' ? 'Данные устарели' : status === 'REVIEW_REQUIRED' ? 'Требует проверки' : 'Черновик'}
  </span>
}

export default function DraftPicker({ label, items, value, disabled, onChange }: {
  label: string; items: DraftSummary[]; value?: string; disabled?: boolean; onChange: (id: string) => void
}) {
  const id = useId()
  const selected = items.find((item) => item.id === value)
  return <div className="draft-picker">
    <label htmlFor={id} className="draft-picker__label">{label}</label>
    <div className={`draft-picker__body${disabled ? ' draft-picker__body--disabled' : ''}`}>
      <span className="draft-picker__icon"><FileText aria-hidden="true" /></span>
      <div className="draft-picker__control">
        <select id={id} disabled={disabled} value={value ?? ''} onChange={(event) => onChange(event.target.value)}>
          <option value="" disabled>Выберите черновик</option>
          {items.map((item) => <option key={item.id} value={item.id}>
            Версия {item.version} · {new Date(item.created_at).toLocaleString('ru-RU', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })}
          </option>)}
        </select>
        <ChevronDown aria-hidden="true" className="draft-picker__chevron" />
      </div>
      {selected && <DraftStatus status={selected.status} />}
    </div>
  </div>
}
