import type { Draft } from './drafts'
import { canAcceptExport, type ExportReport } from './exports'
import { taskRole } from './taskRoles'
import type { Role } from '../types/project'

export type PatentTask = {
  id: string
  title: string
  code: string
  role: Role
  description: string
  priority: 'high' | 'medium'
  action: 'draft' | 'report'
  details?: Record<string, unknown>
}
type Issue = { code: string; [key: string]: unknown }
const titles: Record<string, string> = {
  NO_CONFIRMED_SYNTHESIS: 'Проверить описание синтеза',
  NO_CONFIRMED_ACTIVITY: 'Проверить экспериментальные результаты',
  NO_APPROVED_USE_CLAIM: 'Проверить основание притязаний на применение',
  SYNTHESIS_COMPLETENESS_LOSS: 'Восстановить полноту исходных методик',
  FORMULA_CRITERIA_REVIEW_MISSING: 'Добавить экспертную оценку патентных критериев',
  FORMULA_CRITERIA_NOT_SUPPORTED: 'Проверить обоснование патентных критериев',
  SYNTHESIS_TRANSLATION_REVIEW_REQUIRED: 'Проверить перевод методики',
  PREPARATION_NOT_DESCRIBED: 'Дополнить описание получения соединения',
  PARTIAL_PREPARATION: 'Дополнить этапы синтеза',
  SOURCE_DECLARED_GAP_OR_CONFLICT: 'Уточнить пропуски и противоречия в исходных данных',
  NO_MARKUSH_VARIANTS: 'Проверить каркас и правила формул Маркуша',
  CANDIDATE_FORMULA_BLOCKED: 'Устранить замечания к химической формуле',
  CANDIDATE_DEPICTION_REVIEW_REQUIRED: 'Проверить изображение химической структуры',
  SOURCE_FIGURE_REVIEW_REQUIRED: 'Проверить рисунок исходного документа',
  SOURCE_READ_FAILED: 'Проверить доступность исходного файла',
  SOURCE_STRUCTURES_REQUIRED: 'Добавить структуры соединений',
  SOURCE_INTERPRETATION_REQUIRED: 'Уточнить состав научных материалов',
  ROUNDTRIP_MISMATCH: 'Проверить полноту переноса данных в документ',
}
const descriptions: Record<string, string> = {
  NO_CONFIRMED_SYNTHESIS: 'Для соединения отсутствует подтверждённое описание синтеза. Проверьте связанные исходные материалы.',
  NO_CONFIRMED_ACTIVITY: 'Для соединения отсутствуют подтверждённые результаты исследования.',
  NO_APPROVED_USE_CLAIM: 'Черновик не содержит отдельно утверждённого основания для притязаний на применение.',
}
function issueKey(issue: Issue) {
  return JSON.stringify([
    issue.code, issue.compound_id, issue.block_id, issue.fact_id, issue.variant_id,
    issue.record_id, issue.source_file_id, issue.source_locator, issue.details,
  ])
}
export function buildPatentTasks(draft: Draft, report?: ExportReport | null): PatentTask[] {
  if (draft.automatic) {
    const issues: Issue[] = [...draft.issues, ...(draft.automatic.issue ? [draft.automatic.issue] : [])]
    const labels: Record<string, string> = {
      SOURCE_TRANSLATION_REQUIRED: 'Проверить перевод фрагмента источника',
      SOURCE_PARSE_REVIEW_REQUIRED: 'Проверить разбор документа',
      SOURCE_TEXT_UNAVAILABLE: 'Распознать текст исходного документа',
      RESULT_LINK_REVIEW_REQUIRED: 'Уточнить связь результата с соединением',
      COMMON_CLAIM_SCOPE_REVIEW_REQUIRED: 'Проверить формулировку притязаний',
      AUTOMATIC_DRAFT_REVIEW_REQUIRED: 'Проверить сформированную заявку',
    }
    return [...new Map(issues.map((issue) => [JSON.stringify(issue), issue])).values()].map((issue, index) => ({
      id: `document-${index}`, code: issue.code, role: taskRole(issue), title: labels[issue.code] ?? titles[issue.code] ?? issue.code,
      description: typeof issue.remediation === 'string' ? issue.remediation : typeof issue.message === 'string' ? issue.message : 'Сверьте фрагмент заявки с исходными материалами. Документ остаётся доступным для скачивания.',
      priority: 'high' as const, action: 'draft' as const, details: issue,
    }))
  }
  if (draft.status === 'STALE') return [{
    id: 'stale', code: 'STALE_DRAFT', role: 'patent', title: 'Обновить устаревший черновик',
    description: 'Проверьте актуальное утверждение формулы и сформируйте новый черновик.',
    priority: 'high', action: 'draft',
  }]
  const tasks = new Map<string, PatentTask>()
  if (!draft.english_content) tasks.set('english', {
    id: 'english', code: 'ENGLISH_DOCUMENT_REQUIRED', role: 'patent', title: 'Сформировать английский документ',
    description: 'Создайте новый черновик с английским представлением исходных данных.',
    priority: 'high', action: 'draft',
  })
  function addIssue(issue: Issue, action: 'draft' | 'report') {
    const id = issueKey(issue)
    const previous = tasks.get(id)
    tasks.set(id, {
      id, code: issue.code, role: taskRole(issue), title: titles[issue.code] ?? issue.code,
      description: typeof issue.remediation === 'string' ? issue.remediation :
        previous?.description ?? descriptions[issue.code] ?? 'Проверьте замечание и связанные данные в документе.',
      priority: issue.severity === 'CRITICAL' || previous?.priority === 'high' ? 'high' : 'medium',
      action, details: issue,
    })
  }
  draft.issues.forEach((issue) => addIssue(issue, 'draft'))
  const matchingReport = report?.report?.draft_id === draft.id &&
    report.report.draft_version === draft.version
  if (report === null || (report?.report && !matchingReport)) {
    tasks.set('validation', {
      id: 'validation', code: 'EXPORT_VALIDATION_REQUIRED', role: 'patent', title: 'Выполнить проверку документа',
      description: 'Запустите проверку актуальной версии и изучите отчёт.',
      priority: 'medium', action: 'report',
    })
  } else if (report) {
    if (matchingReport) report.report?.issues.forEach((issue) => addIssue(issue, 'report'))
    if (report.job_status === 'FAILED' && (!report.report || !report.report.issues.length)) {
      addIssue({
        code: report.error?.code ?? 'EXPORT_FAILED', severity: 'CRITICAL',
        remediation: report.error?.message ?? 'Проверьте отчёт завершившегося ошибкой задания.',
      }, 'report')
    }
    if (canAcceptExport(report, draft.id, draft.version) && !report.acceptance) {
      tasks.set('acceptance', {
        id: 'acceptance', code: 'EXPORT_ACCEPTANCE_REQUIRED', role: 'patent', title: 'Принять проверенную версию',
        description: 'Сверьте документ с источниками и сохраните экспертное принятие с обоснованием.',
        priority: 'high', action: 'report',
      })
    }
  }
  return [...tasks.values()].sort((a, b) => Number(b.priority === 'high') - Number(a.priority === 'high'))
}
