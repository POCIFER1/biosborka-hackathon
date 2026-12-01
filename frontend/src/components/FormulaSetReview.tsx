import { reviewerName } from '../api/profile'
import { useState, type FormEvent } from 'react'
import { chemistry, type Validation, type Variant } from '../api/chemistry'
import { emptyCriteria, validateCriteria, type CriteriaReview } from '../api/patentCriteria'
import { CriteriaEditor } from './PatentCriteriaReview'

export default function FormulaSetReview({ projectId, runId, variants, report, onSaved }: {
  projectId: string; runId: string; variants: Variant[]; report: Validation; onSaved: (message: string) => void
}) {
  const active = report.reviews.find((item) => item.id === report.active_approval_id)
  const [selected, setSelected] = useState<Record<string, boolean>>(() => Object.fromEntries(
    (active?.formula_members ?? (active ? [{ variant_id: active.variant_id }] : [])).map((item) => [item.variant_id, true])))
  const [uses, setUses] = useState<Record<string, boolean>>(() => Object.fromEntries(
    (active?.formula_members ?? []).map((item) => [item.variant_id, item.uses.includes('CLAIMS')])))
  const [criteria, setCriteria] = useState<Record<string, CriteriaReview>>(active?.criteria_reviews ?? {})
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setBusy(true); setMessage('')
    try {
      const form = new FormData(event.currentTarget)
      const ids = variants.filter((item) => selected[item.id]).map((item) => item.id)
      if (!ids.length || !ids.some((id) => uses[id] !== false)) throw new Error('Выберите формулы и разрешите хотя бы одну для притязаний.')
      const cleaned: Record<string, CriteriaReview> = {}
      for (const id of ids) {
        if (criteria[id]) {
          const value = { ...criteria[id], findings: criteria[id].findings.map((item) => ({
            ...item, rationale: item.rationale.trim(), source_references: item.source_references.map((s) => s.trim()).filter(Boolean),
          })) }
          validateCriteria(value, Object.keys(report.evidence), uses[id] !== false)
          cleaned[id] = value
        }
      }
      await chemistry.approveSet(projectId, runId, {
        variant_ids: ids, expected_version: report.review_version, validation_id: report.validation_id,
        reviewer_id: String(form.get('reviewer')).trim(), rationale: String(form.get('rationale')).trim(),
        formula_uses: Object.fromEntries(ids.map((id) => [id, uses[id] === false ? ['DESCRIPTION'] : ['DESCRIPTION', 'CLAIMS']])),
        formula_rationales: Object.fromEntries(ids.map((id) => [id, String(form.get(`reason-${id}`)).trim()])),
        formula_criteria: cleaned,
      })
      onSaved('Набор формул утверждён. Теперь создайте заявку с актуальным утверждением.')
    } catch (error) { onSaved(`${error instanceof Error ? error.message : 'Не удалось утвердить набор.'} Проверьте актуальную версию отчёта перед повторной отправкой.`) }
    finally { setBusy(false) }
  }
  return <section className="panel content-stack">
    <h2>Формулы для итоговой заявки</h2>
    <p>Выберите одну или несколько проверенных формул и назначьте их для описания или также для притязаний. Новый набор заменяет прежнее утверждение.</p>
    <form className="content-stack" onSubmit={(event) => void submit(event)}>
      <fieldset disabled={busy || report.status === 'STALE'}>
        {variants.map((variant) => {
          const passed = report.variants.find((item) => item.variant_id === variant.id)?.passed
          return <section className="content-stack" key={variant.id}>
            <label><input type="checkbox" checked={!!selected[variant.id]} disabled={!passed}
              onChange={(event) => setSelected({ ...selected, [variant.id]: event.target.checked })} />Включить вариант {variant.level}</label>
            {selected[variant.id] && <>
              <label>Использование варианта {variant.level}<select value={uses[variant.id] === false ? 'DESCRIPTION' : 'CLAIMS'} onChange={(event) => setUses({ ...uses, [variant.id]: event.target.value === 'CLAIMS' })}>
                <option value="CLAIMS">Описание и притязания</option><option value="DESCRIPTION">Только описание</option>
              </select></label>
              <label>Основание включения варианта {variant.level}<textarea name={`reason-${variant.id}`} required maxLength={2000} defaultValue={active?.formula_members?.find((item) => item.variant_id === variant.id)?.rationale ?? ''} /></label>
              <details><summary>Патентные критерии варианта {variant.level}</summary>
                <label><input type="checkbox" checked={!!criteria[variant.id]} onChange={(event) => {
                  if (event.target.checked) setCriteria({ ...criteria, [variant.id]: emptyCriteria() })
                  else setCriteria(Object.fromEntries(Object.entries(criteria).filter(([id]) => id !== variant.id)))
                }} />Добавить экспертную оценку критериев</label>
                {criteria[variant.id] && <CriteriaEditor value={criteria[variant.id]} onChange={(value) => setCriteria({ ...criteria, [variant.id]: value })} evidence={report.evidence} names={{}} />}
              </details>
            </>}
          </section>
        })}
        <label>Проверяющий набора<input name="reviewer" defaultValue={reviewerName()} required maxLength={200} /></label>
        <label>Основание утверждения набора<textarea name="rationale" required maxLength={2000} /></label>
        <button type="submit" className="primary-button">{busy ? 'Сохранение…' : 'Утвердить выбранный набор'}</button>
      </fieldset>
    </form>
    {message && <p role="alert">{message}</p>}
  </section>
}
