import { reviewerName } from '../api/profile'
import { useState, type FormEvent } from 'react'
import { drafts, type Draft } from '../api/drafts'

export default function RestoreDraftBlock({ projectId, draft, blockId, onUpdated }: {
  projectId: string; draft: Draft; blockId: string; onUpdated: (draft: Draft) => void
}) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  async function restore(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    try {
      const form = new FormData(event.currentTarget)
      await drafts.regenerate(projectId, draft.id, blockId, { expected_version: draft.version,
        editor_id: String(form.get('editor')).trim(), rationale: String(form.get('rationale')).trim() })
      onUpdated(await drafts.get(projectId, draft.id))
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось восстановить блок.') }
    finally { setBusy(false) }
  }
  return <details><summary>Восстановить исходный блок</summary><p>Создаётся новая версия заявки с исходным содержимым этого блока.</p>
    <form className="content-stack" onSubmit={(event) => void restore(event)}><fieldset disabled={busy || draft.status === 'STALE'}>
      <label>Автор восстановления<input name="editor" defaultValue={reviewerName()} required maxLength={200} /></label><label>Причина восстановления<textarea name="rationale" required maxLength={2000} /></label>
      <button type="submit" className="secondary-button">Восстановить блок в новой версии</button>
    </fieldset></form>{message && <p role="alert">{message}</p>}
  </details>
}
