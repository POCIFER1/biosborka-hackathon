import { useState } from 'react'
import { documentText } from '../api/drafts'
import { riskLabels, type RiskLevel } from '../api/formulaRisk'
import { useDrafts } from '../hooks/useDrafts'
import FormulaRisk from './FormulaRisk'

export default function DraftFormulaPriorities({ projectId, onOpenDraft }: {
  projectId: string; onOpenDraft: () => void
}) {
  const workspace = useDrafts(projectId)
  const [filter, setFilter] = useState<RiskLevel | 'ALL'>('ALL')
  const draft = workspace.draft
  const formulas = draft?.formula_priorities ?? []
  const visible = formulas.filter((item) => filter === 'ALL' || item.risk.level === filter)
  return <section className="panel content-stack formula-priorities">
    <h2>Приоритет формул из заявки</h2>
    <p className="muted">Зелёные — низкий риск по проверенным данным, жёлтые — требуется проверка, красные — есть блокирующие замечания. Цвет не гарантирует получение патента и не меняет состав заявки.</p>
    <button type="button" className="text-button" disabled={workspace.busy} onClick={workspace.refresh}>Обновить приоритеты</button>
    <p role="status">{workspace.busy ? 'Загрузка формул заявки…' : workspace.message}</p>
    {!!workspace.items.length && <label>Патентная заявка
      <select disabled={workspace.busy} value={workspace.selected ?? ''} onChange={(event) => workspace.select(event.target.value)}>
        <option value="" disabled>Выберите заявку</option>
        {workspace.items.map((item) => <option key={item.id} value={item.id}>{new Date(item.created_at).toLocaleString('ru-RU')} · Версия {item.version} · {item.status}</option>)}
      </select>
    </label>}
    {draft && <>
      <p>{draft.document_title ?? 'Patent application draft'} · Версия {draft.version}</p>
      {draft.status === 'STALE' && <p role="alert">Заявка устарела. Обновите данные и экспертное утверждение перед использованием формул.</p>}
      <label>Степень риска
        <select value={filter} onChange={(event) => setFilter(event.target.value as typeof filter)}>
          <option value="ALL">Все формулы · {formulas.length}</option>
          {(['LOW', 'MEDIUM', 'HIGH'] as const).map((level) => <option key={level} value={level}>
            {riskLabels[level]} · {formulas.filter((item) => item.risk.level === level).length}
          </option>)}
        </select>
      </label>
      <button type="button" className="secondary-button" onClick={onOpenDraft}>Открыть заявку и экспертную оценку</button>
      {!formulas.length && <p>Формулы или оценки недоступны. Обновите состояние и проверьте заявку.</p>}
      {!!formulas.length && !visible.length && <p>Формул с выбранным риском нет.</p>}
      {visible.map((formula) => {
        const block = draft.sections.flatMap((section) => section.blocks).find((item) =>
          item.kind === 'formula' && item.fact_ids.includes(formula.fact_id))
        return <article className="panel content-stack" key={formula.fact_id}>
          <h3>{block?.caption ? documentText(draft, block.caption) : `Формула ${['I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X'][formula.fact_id === 'formula' ? 0 : Number(formula.fact_id.split(':')[1]) - 1] ?? formula.fact_id}`}</h3>
          <FormulaRisk value={formula.risk} />
          <p>Включена в {formula.uses.includes('CLAIMS') ? 'описание и притязания' : 'описание'} заявки.</p>
          {block?.image_png && <img className="formula-structure" src={`data:image/png;base64,${block.image_png}`} alt="Структура формулы Маркуша из заявки" />}
          {block?.text && <details><summary>Определение формулы</summary><p style={{ whiteSpace: 'pre-wrap' }}>{documentText(draft, block.text)}</p></details>}
          <details><summary>Факты и источники оценки</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify({
            fact_id: formula.fact_id, variant_id: formula.variant_id,
            fact: draft.fact_map[formula.fact_id], risk: formula.risk,
            evidence: Object.fromEntries(formula.evidence_ids.map((id) => [id, draft.evidence[id]])),
          }, null, 2)}</pre></details>
        </article>
      })}
    </>}
    {!workspace.busy && !draft && !workspace.items.length && <p>После создания заявки здесь появятся все включённые формулы Маркуша. До создания заявки варианты и их риски доступны ниже после генерации и проверки.</p>}
  </section>
}
