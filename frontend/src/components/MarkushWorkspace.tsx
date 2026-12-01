import { reviewerName } from '../api/profile'
import { useState, type FormEvent } from 'react'
import { ApiError } from '../api/client'
import { chemistry, type AnalysisSettings, type MarkushSettings, type ChemistryIssue, type Variant, type Validation } from '../api/chemistry'
import { useChemistry } from '../hooks/useChemistry'
import { riskOrder } from '../api/formulaRisk'
import FormulaRisk from './FormulaRisk'
import FormulaSetReview from './FormulaSetReview'
import { AnalysisOptions, MarkushOptions, ExpertSeriesOptions } from './ChemistryOptions'
import { analysisSettings, cleanRules } from '../api/chemistrySettings'
import KnowledgeSearch from './KnowledgeSearch'
import ChemistryHistory from './ChemistryHistory'

function Issues({ items }: { items: ChemistryIssue[] }) {
  return items.length > 0 && (
    <ul>{items.map((item, index) => <li key={index}>{item.code}{item.remediation ? ` — ${item.remediation}` : ''}</li>)}</ul>
  )
}

function VariantCard({ variant, validation, projectId, onSaved }: {
  variant: Variant; validation: Validation | null; projectId: string; onSaved: (message: string) => void
}) {
  const [decision, setDecision] = useState<'APPROVE' | 'REJECT' | 'REQUEST_CHANGES'>('REQUEST_CHANGES')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const report = validation?.variants.find((item) => item.variant_id === variant.id)
  const stale = validation?.status === 'STALE'
  const canApprove = !!report?.passed && !stale
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!validation || busy) return
    const form = new FormData(event.currentTarget)
    setBusy(true)
    setMessage('')
    try {
      await chemistry.decide(projectId, variant.id, {
        decision, expected_version: validation.review_version,
        validation_id: validation.validation_id,
        reviewer_id: String(form.get('reviewer')).trim(),
        rationale: String(form.get('rationale')).trim(),
      })
      onSaved('Экспертное решение сохранено.')
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        onSaved(`Решение не сохранено. ${error.message} Проверьте обновлённый отчёт.`)
      } else {
        setMessage(error instanceof Error ? error.message : 'Не удалось сохранить решение.')
      }
    } finally {
      setBusy(false)
    }
  }
  return (
    <article className="panel content-stack">
      <h2>Вариант {variant.level}</h2>
      <FormulaRisk value={report?.risk} />
      <p>{variant.rationale}</p>
      <p>Каркас <code style={{ overflowWrap: 'anywhere' }}>{variant.model.mapped_core_smiles}</code></p>
      <dl>
        {Object.entries(variant.model.group_definitions).map(([group, values]) => (
          <div key={group}><dt>{group}</dt><dd>{values.join(', ')}</dd></div>
        ))}
      </dl>
      <p>Наблюдаемых комбинаций {variant.model.observed_combinations.length}</p>
      <Issues items={variant.issues} />
      {report && <>
        <p>{report.passed ? 'Машинная проверка пройдена' : 'Есть блокирующие замечания'}</p>
        <Issues items={report.issues} />
        <details><summary>Отчёт проверки варианта</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(report, null, 2)}</pre></details>
      </>}
      {stale && <p>Результаты устарели. Выполните анализ и генерацию для актуальных данных.</p>}
      <form className="content-stack" onSubmit={(event) => void submit(event)}>
        <fieldset disabled={busy || !validation || stale}>
          <label>Экспертное решение
            <select value={decision} onChange={(event) => setDecision(event.target.value as typeof decision)}>
              <option value="REQUEST_CHANGES">Запросить изменения</option>
              <option value="REJECT">Отклонить</option>
              <option value="APPROVE" disabled={!canApprove}>Утвердить вариант</option>
            </select>
          </label>
          <label>Проверяющий<input name="reviewer" defaultValue={reviewerName()} required maxLength={200} /></label>
          <label>Основание решения<textarea name="rationale" required maxLength={2000} /></label>
          <button type="submit" className="secondary-button" disabled={decision === 'APPROVE' && !canApprove}>
            {busy ? 'Сохранение…' : 'Сохранить решение'}
          </button>
        </fieldset>
      </form>
      {message && <p role="status">{message}</p>}
    </article>
  )
}

export default function MarkushWorkspace({ projectId, matchRunId }: { projectId: string; matchRunId: string }) {
  const workspace = useChemistry(projectId, matchRunId)
  const [selection, setSelection] = useState({ series: '', core: '' })
  const [coreSmarts, setCoreSmarts] = useState('')
  const [unifiedSeries, setUnifiedSeries] = useState('')
  const [notice, setNotice] = useState('')
  const [rules, setRules] = useState<MarkushSettings>({})
  const [expertSeries, setExpertSeries] = useState<NonNullable<AnalysisSettings['series']>>([])
  const analysis = workspace.analysis
  const series = analysis?.series.find((item) => item.name === selection.series)

  function onSaved(message: string) {
    setNotice(message)
    workspace.refresh()
  }

  return (
    <div className="content-stack">
      <ChemistryHistory projectId={projectId} disabled={workspace.busy} onSelect={(analysisId, runId) => {
        setSelection({ series: '', core: '' }); workspace.restore(analysisId, runId)
      }} />
      <section className="panel content-stack">
        <h2>Химический анализ</h2>
        <p>Анализ использует подтверждённые структуры и связи текущего запуска сопоставления.</p>
        <form className="content-stack" onSubmit={(event) => {
          event.preventDefault()
          const form = new FormData(event.currentTarget)
          const settings: AnalysisSettings = analysisSettings(form)
          if (expertSeries.length) {
            settings.series = expertSeries.map((item) => ({ ...item, name: item.name.trim(),
              compound_ids: item.compound_ids.map((id) => id.trim()).filter(Boolean), core_smarts: item.core_smarts?.trim() || undefined,
              reviewer_id: item.reviewer_id.trim(), rationale: item.rationale.trim() }))
          } else if (coreSmarts.trim() && analysis) {
            settings.series = [{
              name: unifiedSeries.trim(),
              compound_ids: [...new Set(analysis.series.flatMap((item) => item.compound_ids))],
              core_smarts: coreSmarts.trim(),
              reviewer_id: String(form.get('coreReviewer')).trim(),
              rationale: String(form.get('coreRationale')).trim(),
            }]
          } else if (unifiedSeries.trim()) {
            settings.unified_series_name = unifiedSeries.trim()
          }
          setSelection({ series: '', core: '' })
          setNotice('')
          void workspace.start('analysis', '', '', settings)
        }}>
          <fieldset disabled={workspace.busy}>
            <label>Единая серия, если соединения относятся к одному семейству
              <input required={!!coreSmarts.trim()} value={unifiedSeries} maxLength={200} onChange={(event) => setUnifiedSeries(event.target.value)} />
            </label>
            <p className="muted">Оставьте поле пустым для автоматической группировки.</p>
            <AnalysisOptions />
            <ExpertSeriesOptions value={expertSeries} onChange={setExpertSeries} />
            {analysis && <details>
              <summary>Экспертное уточнение каркаса</summary>
              <label>Каркас серии в формате SMARTS
                <input value={coreSmarts} onChange={(event) => setCoreSmarts(event.target.value)} maxLength={4000} />
              </label>
              <p className="muted">Каркас применяется к подтверждённым соединениям текущего анализа.</p>
              {!!coreSmarts.trim() && <>
                <label>Проверяющий каркас<input name="coreReviewer" defaultValue={reviewerName()} required maxLength={200} /></label>
                <label>Основание выбора каркаса<textarea name="coreRationale" required maxLength={2000} /></label>
              </>}
            </details>}
            <button type="submit" className="primary-button">{analysis ? 'Обновить химический анализ' : 'Выполнить химический анализ'}</button>
          </fieldset>
        </form>
        <button type="button" className="text-button" disabled={workspace.busy} onClick={workspace.refresh}>Обновить состояние</button>
        {workspace.message && <p role="status">{workspace.message}</p>}
        {notice && <p role="status">{notice}</p>}
        {analysis && <>
          <p>Найдено серий {analysis.series.length}</p>
          <Issues items={analysis.warnings} />
          {!analysis.series.length && <p>Проверьте исходные структуры и решения сопоставления в «Моих задачах».</p>}
          <form className="content-stack" onSubmit={(event) => {
            event.preventDefault()
            setNotice('')
            void workspace.start('markush', selection.series, selection.core, undefined, cleanRules(rules))
          }}>
            <fieldset disabled={workspace.busy}>
              <label>Химическая серия
                <select required value={selection.series} onChange={(event) => setSelection({ series: event.target.value, core: '' })}>
                  <option value="">Выберите серию</option>
                  {analysis.series.map((item) => <option key={item.name} value={item.name}>{item.name} · {item.compound_ids.length} соединений</option>)}
                </select>
              </label>
              {series && <>
                <Issues items={series.warnings} />
                <details>
                  <summary>Результаты анализа серии</summary>
                  <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(series, null, 2)}</pre>
                </details>
                <label>Каркас
                  <select value={selection.core} onChange={(event) => setSelection({ ...selection, core: event.target.value })}>
                    <option value="">Выбранный сервером каркас</option>
                    {series.cores.map((core) => <option key={core.core_id} value={core.core_id}>{core.core_id}{core.smarts ? ` · ${core.smarts}` : ''}</option>)}
                  </select>
                </label>
              </>}
              <MarkushOptions value={rules} onChange={setRules} />
              <button type="submit" className="secondary-button" disabled={!series}>Сформировать и проверить варианты</button>
            </fieldset>
          </form>
        </>}
      </section>
      {workspace.validation?.active_approval_id && (
        <section className="panel"><h2>Формула утверждена</h2><p>Актуальное утверждение сохранено. Формулу можно использовать при создании черновика заявки.</p></section>
      )}
      {workspace.variants && <section className="panel content-stack">
        <h2>Результаты генерации</h2>
        {!workspace.validation && <button type="button" className="secondary-button" disabled={workspace.busy} onClick={() => void workspace.validate()}>Проверить опубликованные варианты</button>}
        <Issues items={workspace.variants.issues} />
        {!workspace.variants.variants.length && <p>Варианты не сформированы. Проверьте замечания, выбранную серию и каркас.</p>}
      </section>}
      {workspace.validation && <section className="panel">
        <h2>Проверка формул</h2><p>{workspace.validation.status}</p>
        <Issues items={workspace.validation.issues} />
      </section>}
      {workspace.validation && workspace.variants && workspace.workflow.markushRunId && <FormulaSetReview
        key={`${workspace.workflow.markushRunId}-${workspace.validation.review_version}`}
        projectId={projectId} runId={workspace.workflow.markushRunId} variants={workspace.variants.variants}
        report={workspace.validation} onSaved={onSaved} />}
      {workspace.variants && [...workspace.variants.variants].sort((first, second) => {
        const risk = (id: string) => workspace.validation?.variants.find((item) => item.variant_id === id)?.risk?.level ?? 'MEDIUM'
        return riskOrder[risk(first.id)] - riskOrder[risk(second.id)]
      }).map((variant) => (
        <VariantCard key={`${variant.id}-${workspace.validation?.review_version ?? 'pending'}`} variant={variant} validation={workspace.validation} projectId={projectId} onSaved={onSaved} />
      ))}
      <KnowledgeSearch projectId={projectId} purpose="MARKUSH" />
    </div>
  )
}
