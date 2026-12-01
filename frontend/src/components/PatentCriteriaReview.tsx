import { reviewerName } from '../api/profile'
import { useEffect, useState, type FormEvent } from 'react'
import { api, ApiError } from '../api/client'
import { chemistry, type Validation, type MarkushDecision, type Variant, type FormulaMember } from '../api/chemistry'
import type { Draft } from '../api/drafts'
import {
  criteriaLabels, emptyCriteria, validateCriteria,
  type CriteriaReview, type Criterion, type CriterionFinding, type FindingStatus,
} from '../api/patentCriteria'

type Evidence = Validation['evidence']
export function CriteriaEditor({ value, onChange, evidence, names }: {
  value: CriteriaReview; onChange: (value: CriteriaReview) => void; evidence: Evidence
  names: Record<string, string>
}) {
  function update(finding: CriterionFinding) {
    onChange({ ...value, findings: value.findings.map((item) => item.criterion === finding.criterion ? finding : item) })
  }
  return (
    <div className="content-stack">
      <label>Профиль оценки
        <select value={value.profile} onChange={(event) => onChange({ ...value, profile: event.target.value as CriteriaReview['profile'] })}>
          <option value="PCT">PCT</option><option value="EPO">EPO</option><option value="US">US</option>
        </select>
      </label>
      {(Object.keys(criteriaLabels) as Criterion[]).map((criterion) => {
        const finding = value.findings.find((item) => item.criterion === criterion)
        return <fieldset key={criterion}>
          <legend>{criteriaLabels[criterion]}</legend>
          <label><input type="checkbox" checked={!!finding} onChange={(event) => {
            const defaults = emptyCriteria().findings.find((item) => item.criterion === criterion)!
            onChange({
              ...value,
              findings: event.target.checked ? [...value.findings, defaults] : value.findings.filter((item) => item.criterion !== criterion),
            })
          }} />Включить оценку</label>
          {finding && <>
            <label>Заключение по критерию
              <select value={finding.status} onChange={(event) => update({ ...finding, status: event.target.value as FindingStatus })}>
                <option value="UNKNOWN">Не установлено</option>
                <option value="SUPPORTED">Подтверждено</option>
                <option value="UNSUPPORTED">Не подтверждено</option>
                {criterion === 'novelty' && <option value="NOT_SEARCHED">Поиск не проводился</option>}
              </select>
            </label>
            <label>Обоснование оценки<textarea required maxLength={2000} value={finding.rationale} onChange={(event) => update({ ...finding, rationale: event.target.value })} /></label>
            <label>Источники из текущего отчёта
              <select multiple value={finding.evidence_ids} onChange={(event) => update({ ...finding, evidence_ids: Array.from(event.target.selectedOptions, (option) => option.value) })}>
                {Object.entries(evidence).map(([id, source]) => <option key={id} value={id}>
                  {names[source.source_file_id] ?? source.source_file_id} · v{source.source_version} · {JSON.stringify(source.locator)}
                </option>)}
              </select>
            </label>
            <label>Конкретные ссылки на документы или публикации, по одной на строку
              <textarea value={finding.source_references.join('\n')} onChange={(event) => update({ ...finding, source_references: event.target.value.split('\n') })} />
            </label>
          </>}
        </fieldset>
      })}
    </div>
  )
}

function CriteriaForm({ projectId, draft, report, variants, names, onSaved }: {
  projectId: string; draft: Draft; report: Validation; variants: Variant[]
  names: Record<string, string>; onSaved: () => void
}) {
  const origin = report.reviews.find((item) => item.id === draft.approval_id)
  const members: FormulaMember[] = origin?.formula_members?.length ? origin.formula_members : [{
    variant_id: draft.approved_variant_id!, uses: ['DESCRIPTION', 'CLAIMS'], rationale: origin?.rationale ?? '',
  }]
  const currentReview = report.reviews[0]
  const [values, setValues] = useState<Record<string, CriteriaReview>>(() => Object.fromEntries(
    members.map((member) => [member.variant_id,
      currentReview?.criteria_reviews?.[member.variant_id] ?? origin?.criteria_reviews?.[member.variant_id] ?? { profile: 'PCT', findings: [] }]),
  ))
  const [decision, setDecision] = useState<MarkushDecision['decision']>('REQUEST_CHANGES')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const active = draft.status !== 'STALE' && report.status !== 'STALE' &&
    report.active_approval_id === draft.approval_id
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !origin || !draft.approved_variant_id) return
    const form = new FormData(event.currentTarget)
    setBusy(true)
    setMessage('')
    try {
      const criteria: Record<string, CriteriaReview> = {}
      for (const member of members) {
        const value = values[member.variant_id]
        if (value.findings.length) {
          const cleaned = { ...value, findings: value.findings.map((finding) => ({
            ...finding, rationale: finding.rationale.trim(),
            source_references: finding.source_references.map((entry) => entry.trim()).filter(Boolean),
          })) }
          validateCriteria(cleaned, Object.keys(report.evidence), decision === 'APPROVE' && member.uses.includes('CLAIMS'))
          criteria[member.variant_id] = cleaned
        } else if (decision === 'APPROVE' && member.uses.includes('CLAIMS')) {
          throw new Error('Добавьте и подтвердите обязательные критерии каждой формулы, используемой в притязаниях.')
        }
      }
      if (!Object.keys(criteria).length) throw new Error('Включите хотя бы одну оценку критерия.')
      const body: MarkushDecision = {
        decision, validation_id: report.validation_id, expected_version: report.review_version,
        reviewer_id: String(form.get('reviewer')).trim(), rationale: String(form.get('rationale')).trim(),
        additional_variant_ids: members.filter((member) => member.variant_id !== draft.approved_variant_id).map((member) => member.variant_id),
        formula_criteria: criteria,
        ...(decision === 'APPROVE' && origin.formula_members?.length ? {
          formula_uses: Object.fromEntries(members.map((member) => [member.variant_id, member.uses])),
          formula_rationales: Object.fromEntries(members.map((member) => [member.variant_id, member.rationale])),
        } : {}),
      }
      await chemistry.decide(projectId, draft.approved_variant_id, body)
      onSaved()
    } catch (error) {
      setMessage(error instanceof ApiError && error.status === 409
        ? `${error.message} Обновите оценку и проверьте актуальную версию перед повторной отправкой.`
        : error instanceof Error ? error.message : 'Не удалось сохранить оценку.')
    } finally { setBusy(false) }
  }
  return (
    <form className="content-stack" onSubmit={(event) => void submit(event)}>
      <p>Оценка относится к формуле и источникам утверждения текущего черновика.</p>
      <p>Новое решение заменит текущее утверждение. После сохранения создайте черновик с новым утверждением.</p>
      {!active && <p role="status">Для этой версии утверждение уже изменилось или устарело. Оценки доступны для просмотра.</p>}
      <fieldset disabled={busy || !active || !origin}>
        {members.map((member) => {
          const variant = variants.find((item) => item.id === member.variant_id)
          return <section className="content-stack" key={member.variant_id}>
            <h3>Формула {variant?.level ?? member.variant_id}</h3>
            <p>{member.uses.includes('CLAIMS') ? 'Используется в описании и притязаниях' : 'Используется в описании'}</p>
            {variant && <code style={{ overflowWrap: 'anywhere' }}>{variant.model.mapped_core_smiles}</code>}
            <CriteriaEditor value={values[member.variant_id]} onChange={(value) => setValues((previous) => ({ ...previous, [member.variant_id]: value }))} evidence={report.evidence} names={names} />
          </section>
        })}
        <label>Итоговое решение
          <select value={decision} onChange={(event) => setDecision(event.target.value as typeof decision)}>
            <option value="REQUEST_CHANGES">Запросить изменения</option>
            <option value="REJECT">Отклонить</option>
            <option value="APPROVE">Утвердить с оценкой критериев</option>
          </select>
        </label>
        <label>Проверяющий критерии<input name="reviewer" defaultValue={reviewerName()} required maxLength={200} /></label>
        <label>Основание итогового решения<textarea name="rationale" required maxLength={2000} /></label>
        <button type="submit" className="secondary-button">{busy ? 'Сохранение…' : 'Сохранить экспертную оценку'}</button>
      </fieldset>
      {message && <p role="alert">{message}</p>}
    </form>
  )
}

export default function PatentCriteriaReview({ projectId, draft, onSaved }: {
  projectId: string; draft: Draft; onSaved: () => void
}) {
  const [open, setOpen] = useState(false)
  const [data, setData] = useState<{ report: Validation; variants: Variant[]; names: Record<string, string> } | null>(null)
  const [loading, setLoading] = useState(false)
  const [message, setMessage] = useState('')
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    async function load() {
      setLoading(true)
      setData(null)
      setMessage('')
      try {
        if (!draft.validation_id || !draft.approved_variant_id) throw new Error('У черновика отсутствуют ссылки на утверждённую формулу. Создайте новый черновик.')
        const job = await api.run(draft.validation_id, controller.signal)
        if (job.project_id !== projectId || job.stage !== 'markush_validation' || typeof job.result?.run_id !== 'string') {
          throw new Error('Не удалось определить исходную проверку формулы.')
        }
        const runId = job.result.run_id
        const results = await Promise.allSettled([
          chemistry.validation(projectId, runId, controller.signal),
          chemistry.variants(projectId, runId, controller.signal),
          api.files(projectId),
        ])
        if (controller.signal.aborted) return
        const [reportResult, variantsResult, namesResult] = results
        if (reportResult.status === 'rejected') throw reportResult.reason
        if (variantsResult.status === 'rejected') throw variantsResult.reason
        if (namesResult.status === 'rejected') throw namesResult.reason
        setData({
          report: reportResult.value, variants: variantsResult.value.variants,
          names: Object.fromEntries(namesResult.value.map((source) => [source.id, source.original_name])),
        })
      } catch (error) {
        if (!controller.signal.aborted) setMessage(error instanceof Error ? error.message : 'Не удалось загрузить оценку.')
      } finally { if (!controller.signal.aborted) setLoading(false) }
    }
    void load()
    return () => controller.abort()
  }, [open, revision, projectId, draft.validation_id, draft.approved_variant_id])
  return (
    <details className="panel content-stack" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Оценка патентных критериев формулы</summary>
      {loading && <p role="status">Загрузка формулы и источников…</p>}
      {message && <p role="alert">{message}</p>}
      <button type="button" className="text-button" disabled={loading} onClick={() => setRevision((value) => value + 1)}>Обновить оценку</button>
      {data && <CriteriaForm key={data.report.review_version} projectId={projectId} draft={draft} report={data.report} variants={data.variants} names={data.names} onSaved={onSaved} />}
    </details>
  )
}
