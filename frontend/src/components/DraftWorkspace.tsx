import { reviewerName } from '../api/profile'
import { useEffect, useState, type FormEvent } from 'react'
import { ApiError } from '../api/client'
import { chemistry } from '../api/chemistry'
import { drafts, editableBlock, documentText, type Draft, type DraftBlock, type DraftSettings } from '../api/drafts'
import type { Context } from '../api/knowledge'
import KnowledgeSearch from './KnowledgeSearch'
import DraftOptions from './DraftOptions'
import RestoreDraftBlock from './RestoreDraftBlock'
import AutomaticDraftActions from './AutomaticDraftActions'
import PatentCriteriaReview from './PatentCriteriaReview'
import DraftExport from './DraftExport'
import { useDrafts } from '../hooks/useDrafts'
import { RefreshCw } from 'lucide-react'

function BlockEditor({ block, draft, projectId, onUpdated }: {
  block: DraftBlock; draft: Draft; projectId: string; onUpdated: (draft: Draft) => void
}) {
  const [text, setText] = useState(documentText(draft, block.text ?? ''))
  const [facts, setFacts] = useState(block.fact_ids)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [latest, setLatest] = useState<Draft | null>(null)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = new FormData(event.currentTarget)
    setBusy(true)
    setMessage('')
    try {
      const updated = await drafts.edit(projectId, draft.id, {
        expected_version: draft.version,
        editor_id: String(form.get('editor')).trim(),
        rationale: String(form.get('rationale')).trim(),
        blocks: { [block.id]: { text, fact_ids: facts } },
      })
      onUpdated(updated)
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Не удалось сохранить текст.')
      if (error instanceof ApiError && error.status === 409) {
        try {
          setLatest(await drafts.get(projectId, draft.id))
          setMessage('Сохранение отклонено. Актуальная версия загружена для проверки. Ваш текст остаётся в поле до перехода к ней.')
        } catch (reloadError) {
          setMessage(reloadError instanceof Error ? reloadError.message : 'Не удалось получить актуальную версию.')
        }
      }
    } finally { setBusy(false) }
  }
  return (
    <form className="content-stack" onSubmit={(event) => void submit(event)}>
      <fieldset disabled={busy || draft.status === 'STALE' || (!!draft.automatic && draft.automatic.status !== 'READY_FOR_REVIEW')}>
        <label>Текст блока на английском<textarea required maxLength={4000} rows={6} value={text} onChange={(event) => setText(event.target.value)} /></label>
        <fieldset><legend>Факты, подтверждающие текст</legend>
          {block.allowed_fact_ids?.map((id) => (
            <label key={id}><input type="checkbox" checked={facts.includes(id)} onChange={(event) =>
              setFacts((previous) => event.target.checked ? [...previous, id] : previous.filter((item) => item !== id))} />{id}</label>
          ))}
        </fieldset>
        <label>Редактор<input name="editor" defaultValue={reviewerName()} required maxLength={200} /></label>
        <label>Основание правки<textarea name="rationale" required maxLength={2000} /></label>
        <button type="submit" className="secondary-button" disabled={!facts.length || facts.length > 100}>{busy ? 'Сохранение…' : 'Сохранить новую версию'}</button>
      </fieldset>
      {message && <p role="status">{message}</p>}
      {latest && <button type="button" className="text-button" onClick={() => onUpdated(latest)}>Открыть актуальную версию {latest.version}</button>}
    </form>
  )
}

function ClaimList({ draft }: { draft: Draft }) {
  return (
    <div className="content-stack">
      {draft.claims.map((claim) => (
        <article className="panel content-stack" key={claim.id}>
          <h2>Пункт {claim.number}</h2>
          <p style={{ whiteSpace: 'pre-wrap' }}>{documentText(draft, claim.text)}</p>
          {!!claim.dependency_ids.length && <p>Зависит от {claim.dependency_ids.map((id) => draft.claims.find((item) => item.id === id)?.number ?? id).join(', ')}</p>}
          <details><summary>Подтверждающие факты</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(Object.fromEntries(claim.fact_ids.map((id) => [id, draft.fact_map[id]])), null, 2)}</pre></details>
        </article>
      ))}
    </div>
  )
}

function BlockView({ block, draft }: { block: DraftBlock; draft: Draft }) {
  if (block.kind === 'claim') {
    const claim = draft.claims.find((item) => item.id === block.claim_id)
    return <p style={{ whiteSpace: 'pre-wrap' }}>{claim ? `${claim.number}. ${documentText(draft, claim.text)}` : 'Притязание недоступно.'}</p>
  }
  return (
    <>
      {block.caption && <h3>{documentText(draft, block.caption)}</h3>}
      {block.image_png && <img src={`data:image/png;base64,${block.image_png}`} alt={block.caption ?? 'Химическая структура'} style={{ maxWidth: '100%' }} />}
      {block.text && <p style={{ whiteSpace: 'pre-wrap' }}>{documentText(draft, block.text)}</p>}
      <details>
        <summary>Данные и источники блока</summary>
        <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify({
          ...Object.fromEntries(Object.entries(block).filter(([key]) => key !== 'image_png')),
          facts: Object.fromEntries(block.fact_ids.map((id) => [id, draft.fact_map[id]])),
        }, null, 2)}</pre>
      </details>
    </>
  )
}

export default function DraftWorkspace({ projectId, matchRunId, mode, onOpenTasks }: {
  projectId: string; matchRunId?: string; mode: 'draft' | 'editor' | 'claims'; onOpenTasks: () => void
}) {
  const workspace = useDrafts(projectId)
  const [criteriaNotice, setCriteriaNotice] = useState('')
  const [editing, setEditing] = useState(false)
  const [approvalId, setApprovalId] = useState<string | null>(null)
  const [approvalMessage, setApprovalMessage] = useState('')
  const [approvalLoading, setApprovalLoading] = useState(true)
  const [revision, setRevision] = useState(0)
  const [settings, setSettings] = useState<DraftSettings>({ approval_id: '', language: 'en' })
  const [contexts, setContexts] = useState<Context[]>([])
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      setApprovalLoading(true)
      setApprovalId(null)
      try {
        if (!matchRunId) throw new Error('Для генерации требуется завершить подготовку материалов и утвердить формулу Маркуша.')
        const raw = localStorage.getItem(`patentflow.chemistry.${projectId}.${matchRunId}`)
        const runId = raw ? JSON.parse(raw)?.markushRunId : undefined
        if (typeof runId !== 'string') throw new Error('Утвердите вариант в разделе «Формулы Маркуша».')
        const report = await chemistry.validation(projectId, runId, controller.signal)
        if (controller.signal.aborted) return
        setApprovalId(report.active_approval_id)
        setApprovalMessage(report.active_approval_id ? 'Доступна актуальная утверждённая формула.' : 'Актуальное утверждение формулы отсутствует.')
      } catch (error) {
        if (!controller.signal.aborted) setApprovalMessage(error instanceof Error ? error.message : 'Не удалось проверить утверждение.')
      } finally {
        if (!controller.signal.aborted) setApprovalLoading(false)
      }
    }
    void load()
    return () => controller.abort()
  }, [projectId, matchRunId, revision])
  const draft = workspace.draft
  return (
    <div className="content-stack draft-workspace button-system">
      <section className="panel content-stack">
        <div className="section-heading">
          <h2>Черновики проекта</h2>
          <button type="button" className="secondary-button button--compact" disabled={workspace.busy} onClick={() => { workspace.refresh(); setRevision((value) => value + 1) }}><RefreshCw aria-hidden="true" />Обновить состояние</button>
        </div>
        {workspace.message && <p role="status">{workspace.message}</p>}
        {criteriaNotice && <p role="status">{criteriaNotice}</p>}
        {!!workspace.items.length && <label>Черновик
          <select disabled={workspace.busy} value={workspace.selected ?? ''} onChange={(event) => workspace.select(event.target.value)}>
            <option value="" disabled>Выберите черновик</option>
            {workspace.items.map((item) => <option key={item.id} value={item.id}>{new Date(item.created_at).toLocaleString('ru-RU')} · Версия {item.version} · {item.status}</option>)}
          </select>
        </label>}
        {workspace.plan && <details>
          <summary>Ход генерации — готово блоков {workspace.plan.completed_block_ids.length}</summary>
          <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(workspace.plan, null, 2)}</pre>
        </details>}
        {workspace.generationStatus === 'FAILED' && <button type="button" className="secondary-button" disabled={workspace.busy} onClick={() => void workspace.resume()}>Возобновить генерацию</button>}
        <details>
          <summary>Создать черновик</summary>
          <p role="status">{approvalMessage}</p>
          <form className="content-stack" onSubmit={(event) => {
            event.preventDefault()
            if (!approvalId) return
            const form = new FormData(event.currentTarget)
            const title = String(form.get('title')).trim()
            void workspace.create({
              ...settings,
              approval_id: approvalId,
              language: 'en',
              compound_order: settings.compound_order?.map((id) => id.trim()).filter(Boolean),
              ...(title ? { title } : {}),
            })
          }}>
            <fieldset disabled={workspace.busy || approvalLoading || !approvalId}>
              <label>Название заявки на английском<input name="title" maxLength={200} placeholder="Patent application title" /></label>
              <p>Язык документа — English</p>
              <DraftOptions value={settings} onChange={setSettings} contexts={contexts} />
              <button type="submit" className="primary-button">Сформировать черновик</button>
            </fieldset>
          </form>
        </details>
      </section>
      <KnowledgeSearch projectId={projectId} purpose="PATENT_DRAFT" onSelect={(context) => {
        setContexts((items) => [...items.filter((item) => item.run_id !== context.run_id), context])
        setSettings((value) => ({ ...value, drafting_context_ids: [...new Set([...(value.drafting_context_ids ?? []), context.run_id])] }))
        setCriteriaNotice('Источник выбран. Он будет использован при создании следующего черновика.')
      }} />
      {draft && <>
        {draft.automatic && <AutomaticDraftActions projectId={projectId} draft={draft} onRefresh={workspace.refresh} onTasks={onOpenTasks} />}
        {!!draft.prose_suggestions?.length && <section className="panel content-stack"><h2>Предложения текста для проверки</h2>
          {draft.prose_suggestions.map((item, index) => <article key={index}><p>{documentText(draft, item.text)}</p><p>Факты — {item.fact_ids.join(', ')}</p></article>)}
          <p>Проверьте формулировку по источникам перед переносом в редактируемый блок заявки.</p>
        </section>}
        {!draft.automatic && <PatentCriteriaReview key={`criteria-${draft.id}-${draft.version}`} projectId={projectId} draft={draft} onSaved={() => {
          setCriteriaNotice('Экспертная оценка сохранена. Состояние утверждения и черновика обновлено.')
          setRevision((value) => value + 1)
          workspace.refresh()
        }} />}
        {!draft.automatic && <DraftExport key={`${draft.id}-${draft.version}`} projectId={projectId} draft={draft} onStale={workspace.refresh} />}
        <section className="panel content-stack">
          <h2>{draft.english_content ? draft.document_title ?? 'Patent application draft' : 'Черновик предыдущей версии'}</h2>
          <p>Версия {draft.version} · {draft.status}</p>
          {mode === 'draft' && draft.english_content && <button type="button" className="secondary-button" disabled={!!draft.automatic && draft.automatic.status !== 'READY_FOR_REVIEW'} onClick={() => setEditing((value) => !value)}>{editing ? 'Просмотреть документ' : 'Редактировать текст'}</button>}
          {draft.status === 'STALE' && <p>Черновик устарел. Требуется актуальное утверждение формулы и новая генерация. {draft.stale_reason}</p>}
          {!!draft.issues.length && <details><summary>Замечания к черновику — {draft.issues.length}</summary>
            <ul>{draft.issues.map((item, index) => <li key={index}>{item.code}<pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(item, null, 2)}</pre></li>)}</ul>
          </details>}
        </section>
        {!draft.english_content ? <section className="panel"><p>Для полностью английского документа создайте черновик заново с актуальным утверждением формулы.</p></section>
        : mode === 'claims' ? <ClaimList draft={draft} />
        : mode === 'draft' && !editing ? <section className="panel content-stack">
          {draft.english_content.map((item, index) => {
            if (item.kind === 'image') return <figure key={index}><img src={`data:image/png;base64,${item.image_png}`} alt={item.caption} style={{ maxWidth: '100%' }} /><figcaption>{item.caption}</figcaption></figure>
            if (item.kind === 'table') return <div key={index} style={{ overflowX: 'auto' }}><table><tbody>{item.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody></table></div>
            return item.style.startsWith('Heading') || item.style === 'Title'
              ? <h2 key={index}>{item.text}</h2> : <p key={index} style={{ whiteSpace: 'pre-wrap' }}>{item.text}</p>
          })}
        </section> : draft.sections.map((section) => (
          <section className="panel content-stack" key={section.name}>
            <h2>{section.name}</h2>
            {section.blocks.map((block) => <article className="content-stack" key={block.id}>
              <BlockView block={block} draft={draft} />
              {!draft.automatic && <RestoreDraftBlock projectId={projectId} draft={draft} blockId={block.id} onUpdated={workspace.updated} />}
              {editableBlock(block) && <details open={mode === 'editor'}>
                <summary>Редактировать текст</summary>
                <BlockEditor key={`${draft.id}-${draft.version}-${block.id}`} block={block} draft={draft} projectId={projectId} onUpdated={workspace.updated} />
              </details>}
            </article>)}
          </section>
        ))}
        <section className="panel">
          <details><summary>Источники заявки</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(draft.evidence, null, 2)}</pre></details>
        </section>
      </>}
    </div>
  )
}
