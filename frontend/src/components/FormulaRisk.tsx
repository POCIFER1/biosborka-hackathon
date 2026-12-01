import type { FormulaRisk as Risk } from '../api/formulaRisk'
import { riskLabels, riskRecommendations } from '../api/formulaRisk'
import { criteriaLabels, type Criterion } from '../api/patentCriteria'

const reasons: Record<string, string> = {
  STALE_INPUTS: 'Исходные данные или утверждение формулы устарели.',
  VALIDATION_MISSING: 'Машинная проверка формулы недоступна.',
  VALIDATION_BLOCKED: 'Машинная проверка обнаружила блокирующие ошибки.',
  VALIDATION_ISSUE: 'Есть критическое замечание проверки.',
  VALIDATION_WARNING: 'Есть предупреждение проверки.',
  EXPERIMENTAL_SUPPORT_MISSING: 'Нет экспериментальных данных для оценки формулы.',
  SYNTHESIS_SUPPORT_MISSING: 'Для части соединений отсутствует подтверждённая связь с синтезом.',
  ACTIVITY_SUPPORT_MISSING: 'Для части соединений отсутствуют сопоставимые данные активности.',
  SUPPORT_GAP: 'В экспериментальных данных есть пробел или предупреждение.',
  SCOPE_SUPPORT_UNKNOWN: 'Не установлен объём формулы за пределами известных соединений.',
  UNOBSERVED_SCOPE: 'Формула охватывает соединения, отсутствующие в исходных данных.',
  COVERAGE_UNRESOLVED: 'Не подтверждено покрытие всех соединений серии.',
  SCOPE_UNRESOLVED: 'Не удалось полностью проверить пространство структур.',
  EXPERT_REJECTED: 'Эксперт отклонил формулу.',
  EXPERT_CHANGES_REQUESTED: 'Эксперт запросил изменения.',
  CURRENT_APPROVAL_MISSING: 'Актуальное экспертное утверждение формулы отсутствует.',
  CRITERION_UNSUPPORTED: 'Эксперт указал неподтверждённый патентный критерий.',
  CRITERION_UNRESOLVED: 'Патентный критерий не проверен или не установлен.',
  DRAFT_DISCLOSURE_GAP: 'В тексте заявки есть пробел раскрытия, требующий проверки.',
}

export default function FormulaRisk({ value }: { value?: Risk }) {
  const level = value?.level ?? 'MEDIUM'
  return <div className="content-stack">
    <span className={`formula-risk formula-risk--${level.toLowerCase()}`}>{riskLabels[level]}</span>
    <p>{value ? riskRecommendations[level] : 'Оценка риска недоступна. Обновите результаты проверки.'}</p>
    {value?.profile && <p className="muted">Профиль экспертной оценки — {value.profile}</p>}
    {!!value?.reasons.length && <ul className="formula-risk-reasons">
      {value.reasons.map((item, index) => <li key={index}>
        {reasons[item.code] ?? item.code}
        {item.criterion && <> {criteriaLabels[item.criterion as Criterion] ?? item.criterion}.</>}
        {item.count !== undefined && <> Дополнительных структур — {item.count}.</>}
        {!!item.compound_ids?.length && <> Соединений — {item.compound_ids.length}.</>}
        {item.issue_code && <> <code>{item.issue_code}</code></>}
        {item.rationale && <> {item.rationale}</>}
      </li>)}
    </ul>}
    {level === 'LOW' && <p className="muted">Машинная проверка и четыре патентных критерия подтверждены. Оценка не гарантирует патентоспособность.</p>}
  </div>
}
