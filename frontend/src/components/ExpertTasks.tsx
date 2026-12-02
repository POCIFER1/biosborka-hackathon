import { reviewerName } from '../api/profile'
import { useState, type FormEvent } from 'react'
import { ApiError } from '../api/client'
import {
  reviews, citationStart, type DiscoveryQuestion, type DiscoveryState,
  type ReviewCase, type ReviewContext, type Relation, type ReviewStatus, type Diagnostic,
} from '../api/reviews'
import type { useExpertTasks } from '../hooks/useExpertTasks'
import type { usePreparation } from '../hooks/usePreparation'

type Tasks = ReturnType<typeof useExpertTasks>
type Preparation = ReturnType<typeof usePreparation>

export function DiagnosticTasks({ items }: { items: Diagnostic[] }) {
  return <div className="issue-list">{items.map((item, index) => (
    <article className="panel issue-card" key={item.id ?? item.run_id ?? index}>
      <div><h2>{item.code}</h2><p>{item.original_name ?? item.stage}</p><p>{item.message}</p></div>
    </article>
  ))}</div>
}

function ReviewerFields() {
  return (
    <>
      <label>Проверяющий<input name="reviewer" defaultValue={reviewerName()} required maxLength={200} /></label>
      <label>Основание решения<textarea name="rationale" required maxLength={4000} /></label>
    </>
  )
}

function errorMessage(error: unknown) {
  if (error instanceof ApiError && error.status === 409) {
    return `Решение не сохранено. ${error.message} Проверьте актуальные данные перед повторной отправкой.`
  }
  return error instanceof Error ? error.message : 'Не удалось сохранить решение.'
}

function DiscoveryCard({ question, state, projectId, onSaved, onConflict }: {
  question: DiscoveryQuestion; state: DiscoveryState; projectId: string
  onSaved: (runId: string) => void; onConflict: () => void
}) {
  const [optionId, setOptionId] = useState('')
  const [contextId, setContextId] = useState('')
  const [quote, setQuote] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const context = state.contexts.find((item) => item.id === contextId)
  const option = question.options.find((item) => item.id === optionId)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = new FormData(event.currentTarget)
    setBusy(true)
    setMessage('')
    try {
      if (!option) throw new Error('Выберите вариант ответа.')
      if (option.requires_citation && !context) throw new Error('Выберите фрагмент, подтверждающий ответ.')
      if (context) citationStart(context.excerpt, quote)
      const result = await reviews.answer(projectId, state.run_id, {
        expected_version: state.version,
        reviewer_id: String(form.get('reviewer')).trim(),
        rationale: String(form.get('rationale')).trim(),
        answers: [{
          question_id: question.id, option_id: option.id,
          ...(context ? { citation: { context_id: context.id, quote } } : {}),
        }],
      })
      onSaved(result.run_id)
    } catch (error) {
      setMessage(errorMessage(error))
      if (error instanceof ApiError && error.status === 409) onConflict()
    } finally {
      setBusy(false)
    }
  }

  return (
    <article className="panel issue-card">
      <div className="content-stack">
        <span className={`priority priority--${question.blocking ? 'high' : 'medium'}`}>
          {question.blocking ? 'Требуется уточнение' : 'Требует проверки'}
        </span>
        <h2>{question.question}</h2>
        <p>{question.source} · {JSON.stringify(question.locator)}</p>
        {question.excerpt && <blockquote>{question.excerpt}</blockquote>}
        {!question.options.length ? (
          <p>Дополните или исправьте исходные материалы и запустите подготовку повторно.</p>
        ) : (
          <form className="content-stack" onSubmit={(event) => void submit(event)}>
            <fieldset disabled={busy || !state.current || state.job_status !== 'SUCCEEDED'}>
              <label>Ответ
                <select required value={optionId} onChange={(event) => setOptionId(event.target.value)}>
                  <option value="">Выберите ответ</option>
                  {question.options.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
                </select>
              </label>
              <label>Фрагмент источника
                <select required={option?.requires_citation} value={contextId} onChange={(event) => { setContextId(event.target.value); setQuote('') }}>
                  <option value="">Выберите фрагмент</option>
                  {state.contexts.map((item) => <option key={item.id} value={item.id}>{item.source} · {item.excerpt.slice(0,120)}</option>)}
                </select>
              </label>
              {context && <>
                <blockquote>{context.excerpt}</blockquote>
                <label>Точная цитата<textarea required value={quote} maxLength={4000} onChange={(event) => setQuote(event.target.value)} /></label>
              </>}
              <ReviewerFields />
              <button type="submit" className="secondary-button">{busy ? 'Сохранение…' : 'Сохранить ответ и продолжить'}</button>
            </fieldset>
          </form>
        )}
        {message && <p role="status">{message}</p>}
      </div>
    </article>
  )
}

const relations: Record<Relation, string> = {
  ALIAS_OF: 'Обозначение соединения',
  SAMPLE_OF: 'Образец соединения',
  RESULT_FOR_SAMPLE: 'Результат для образца',
  RESULT_FOR_COMPOUND: 'Результат для соединения',
  SYNTHESIS_OF: 'Синтез соединения',
}

function MatchForm({ context, projectId, runId, onSaved }: {
  context: ReviewContext; projectId: string; runId: string; onSaved: (message: string) => void
}) {
  const [status, setStatus] = useState<ReviewStatus>('AMBIGUOUS')
  const [relation, setRelation] = useState(context.relation_type ?? '')
  const [targetId, setTargetId] = useState('')
  const [evidenceId, setEvidenceId] = useState('')
  const [quote, setQuote] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const fragments = [...new Map([
    context.source, ...context.candidate_records, ...context.identifier_hits,
    ...context.document_hits, ...context.review_records,
  ].map((item) => [item.id, item])).values()]
  const evidence = fragments.find((item) => item.evidence.id === evidenceId)
  const hardConflict = context.algorithmic_status === 'CONFLICT' || context.candidates.some((item) => item.status === 'CONFLICT')

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = new FormData(event.currentTarget)
    setBusy(true)
    setMessage('')
    try {
      const confirmed = status === 'CONFIRMED_EXPERT'
      if (confirmed && (!targetId || !(relation in relations) || !evidence)) {
        throw new Error('Выберите цель, тип связи и подтверждающий источник.')
      }
      const citations = confirmed && evidence ? [{
        evidence_id: evidence.evidence.id,
        start: citationStart(evidence.evidence.raw_excerpt ?? '', quote),
        quote,
      }] : []
      await reviews.decide(projectId, runId, context.id, {
        expected_version: context.version, status,
        reviewer_id: String(form.get('reviewer')).trim(),
        rationale: String(form.get('rationale')).trim(),
        citations,
        ...(confirmed ? { target_id: targetId, relation_type: relation as Relation } : {}),
      })
      onSaved('Экспертное решение сохранено.')
    } catch (error) {
      setMessage(errorMessage(error))
      if (error instanceof ApiError && error.status === 409) onSaved(errorMessage(error))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="content-stack" onSubmit={(event) => void submit(event)}>
      <p>{context.source.original_name} · {JSON.stringify(context.source.evidence.locator)}</p>
      <blockquote>{context.source.evidence.raw_excerpt}</blockquote>
      {hardConflict && <p>Конфликт требует исправления исходных данных и новой обработки.</p>}
      <fieldset disabled={busy}>
        <label>Решение
          <select value={status} onChange={(event) => setStatus(event.target.value as ReviewStatus)}>
            <option value="AMBIGUOUS">Вернуть на проверку</option>
            <option value="REJECTED">Отклонить связь</option>
            <option value="CONFIRMED_EXPERT" disabled={hardConflict}>Подтвердить связь</option>
          </select>
        </label>
        {status === 'CONFIRMED_EXPERT' && <>
          <label>Тип связи
            <select required value={relation} onChange={(event) => setRelation(event.target.value)}>
              <option value="">Выберите тип связи</option>
              {Object.entries(relations).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
          </label>
          <label>Целевая запись
            <select required value={targetId} onChange={(event) => setTargetId(event.target.value)}>
              <option value="">Выберите подтверждённую запись реестра</option>
              {fragments.filter((item) => item.id !== context.source.id).map((item) =>
                <option key={item.id} value={item.id}>{item.original_name} · {(item.evidence.raw_excerpt ?? '').slice(0,120)} · {item.id}</option>)}
            </select>
          </label>
          <label>Подтверждающий источник
            <select required value={evidenceId} onChange={(event) => { setEvidenceId(event.target.value); setQuote('') }}>
              <option value="">Выберите источник</option>
              {fragments.map((item) => <option key={item.id} value={item.evidence.id}>{item.original_name} · {(item.evidence.raw_excerpt ?? '').slice(0,120)}</option>)}
            </select>
          </label>
          {evidence && <blockquote>{evidence.evidence.raw_excerpt}</blockquote>}
          <label>Точная цитата<textarea required maxLength={2000} value={quote} onChange={(event) => setQuote(event.target.value)} /></label>
        </>}
        <ReviewerFields />
        <button type="submit" className="secondary-button">{busy ? 'Сохранение…' : 'Сохранить решение'}</button>
      </fieldset>
      {message && <p role="status">{message}</p>}
    </form>
  )
}

function MatchCard({ item, projectId, runId, onChanged }: {
  item: ReviewCase; projectId: string; runId: string; onChanged: (message: string) => void
}) {
  const [context, setContext] = useState<ReviewContext | null>(null)
  const [query, setQuery] = useState('')
  const [contextVersion, setContextVersion] = useState(0)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  async function open() {
    if (busy) return
    setBusy(true)
    setMessage('')
    try {
      setContext(await reviews.context(projectId, runId, item.id, query))
      setContextVersion((value) => value + 1)
    } catch (error) {
      setMessage(errorMessage(error))
    } finally {
      setBusy(false)
    }
  }

  return (
    <article className="panel issue-card">
      <div className="content-stack">
        <h2>Проверка сопоставления</h2>
        <p>{item.status} · {item.reasons.join(', ')}</p>
        <p>Запись {item.record_id}</p>
        <button type="button" className="secondary-button" disabled={busy} onClick={() => void open()}>{busy ? 'Загрузка…' : 'Открыть проверку'}</button>
        {context && <>
          <form onSubmit={(event) => { event.preventDefault(); void open() }}>
            <label>Поиск обозначения в источниках<input value={query} maxLength={200} onChange={(event) => setQuery(event.target.value)} /></label>
            <button type="submit" className="text-button" disabled={busy}>Найти</button>
          </form>
          <MatchForm key={`${context.version}-${contextVersion}`} context={context} projectId={projectId} runId={runId} onSaved={onChanged} />
        </>}
        {message && <p role="status">{message}</p>}
      </div>
    </article>
  )
}

export default function ExpertTasks({ tasks, preparation, preparationCurrent }: {
  tasks: Tasks; preparation: Preparation; preparationCurrent: boolean
}) {
  const [message, setMessage] = useState('')
  const context = preparation.context
  const state = tasks.discovery
  function continueDiscovery(runId: string) {
    if (!context) return
    try {
      preparation.continueDiscovery(context.projectId, runId)
    } catch (error) {
      setMessage(errorMessage(error))
    }
  }

  return (
    <section className="content-stack">
      <p className="muted">Замечания и экспертные решения по текущему набору материалов.</p>
      {!preparationCurrent && !preparation.busy && <p role="status">Выберите материалы и запустите подготовку актуального набора на странице обзора.</p>}

        <button type="button" className="text-button" disabled={tasks.loading} onClick={() => tasks.refresh()}>Обновить задачи</button>
        {tasks.loading && <p role="status">Загрузка задач…</p>}
        {tasks.error && <p role="alert">{tasks.error}</p>}
        {tasks.notice && <p role="status">{tasks.notice}</p>}
        {message && <p role="status">{message}</p>}
        {preparation.busy && <p role="status">{preparation.message}</p>}
        {state && context && state.run_id !== context.discoveryRunId && (
          <button type="button" className="secondary-button" onClick={() => continueDiscovery(state.run_id)}>Продолжить актуальную обработку</button>
        )}
        {state && !state.current && <p>Материалы изменились. Запустите подготовку актуального набора.</p>}
        {!tasks.loading && !tasks.error && !tasks.count && <p className="muted">Открытых экспертных задач нет.</p>}
        <div className="issue-list">
          {state && context && tasks.questions.map((question) => (
            <DiscoveryCard key={`${state.run_id}-${state.version}-${question.id}`} question={question} state={state} projectId={context.projectId} onSaved={continueDiscovery} onConflict={() => tasks.refresh('План изменился. Проверьте актуальные вопросы перед повторной отправкой.')} />
          ))}
          {context?.phase === 'match' && tasks.cases.map((item) => (
            <MatchCard key={`${context.runId}-${item.id}-${item.version}`} item={item} projectId={context.projectId} runId={context.runId} onChanged={tasks.refresh} />
          ))}
        </div>
        {!!tasks.diagnostics.length && <DiagnosticTasks items={tasks.diagnostics} />}
    </section>
  )
}
