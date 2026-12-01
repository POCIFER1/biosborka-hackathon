export type Profile = 'PCT' | 'EPO' | 'US'
export type Criterion = 'common_structure_and_use' | 'written_description' | 'enablement' | 'novelty'
export type FindingStatus = 'SUPPORTED' | 'UNSUPPORTED' | 'UNKNOWN' | 'NOT_SEARCHED'
export type CriterionFinding = {
  criterion: Criterion
  status: FindingStatus
  rationale: string
  evidence_ids: string[]
  source_references: string[]
}
export type CriteriaReview = { profile: Profile; findings: CriterionFinding[] }
export const criteriaLabels: Record<Criterion, string> = {
  common_structure_and_use: 'Общая структура и применение',
  written_description: 'Полнота письменного описания',
  enablement: 'Осуществимость заявленного объёма',
  novelty: 'Новизна',
}
export function emptyCriteria(): CriteriaReview {
  return {
    profile: 'PCT',
    findings: (Object.keys(criteriaLabels) as Criterion[]).map((criterion) => ({
      criterion, status: criterion === 'novelty' ? 'NOT_SEARCHED' : 'UNKNOWN',
      rationale: '', evidence_ids: [], source_references: [],
    })),
  }
}
export function validateCriteria(review: CriteriaReview, allowedEvidence: string[], claims: boolean): void {
  if (!review.findings.length || review.findings.length > 4) throw new Error('Включите от одного до четырёх критериев.')
  const criteria = new Set<Criterion>()
  for (const finding of review.findings) {
    if (!(finding.criterion in criteriaLabels) || criteria.has(finding.criterion)) {
      throw new Error('Каждый критерий указывается один раз.')
    }
    criteria.add(finding.criterion)
    if (!finding.rationale.trim() || finding.rationale.length > 2000) throw new Error('Укажите обоснование для каждого критерия длиной до 2000 символов.')
    if (finding.status === 'NOT_SEARCHED' && finding.criterion !== 'novelty') throw new Error('Статус «Поиск не проводился» применим к новизне.')
    if (finding.evidence_ids.length > 100) throw new Error('Для одного критерия можно выбрать до 100 источников.')
    if (finding.evidence_ids.some((id) => !allowedEvidence.includes(id))) throw new Error('Выберите источники из текущего отчёта.')
    if (finding.source_references.length > 30 ||
      finding.source_references.some((value) => !value.trim() || value.length > 2000)) {
      throw new Error('Укажите до 30 ссылок на источники длиной до 2000 символов каждая.')
    }
    if (finding.status === 'SUPPORTED' && !finding.evidence_ids.length && !finding.source_references.length) {
      throw new Error('Подтверждённый критерий требует источника или конкретной ссылки.')
    }
  }
  if (claims && ['common_structure_and_use', 'written_description', 'enablement'].some((criterion) =>
    !review.findings.some((finding) => finding.criterion === criterion && finding.status === 'SUPPORTED'))) {
    throw new Error('Для утверждения формулы в притязаниях подтвердите общую структуру и применение, описание и осуществимость.')
  }
}
