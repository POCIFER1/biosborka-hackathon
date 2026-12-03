export type RiskLevel = 'LOW' | 'MEDIUM' | 'HIGH'
export type FormulaRisk = {
  version: string
  level: RiskLevel
  recommendation: 'INCLUDE' | 'REVIEW' | 'RESOLVE'
  reasons: {
    code: string
    level: RiskLevel
    criterion?: string
    issue_code?: string
    compound_ids?: string[]
    count?: number
    rationale?: string
  }[]
  profile: string | null
  guarantees_patentability: false
}
export const riskOrder: Record<RiskLevel, number> = { LOW: 0, MEDIUM: 1, HIGH: 2 }
export const riskLabels: Record<RiskLevel, string> = {
  LOW: 'Низкий риск', MEDIUM: 'Умеренный риск', HIGH: 'Высокий риск',
}
export const riskRecommendations: Record<RiskLevel, string> = {
  LOW: 'Приоритет для включения в итоговую заявку после финальной проверки.',
  MEDIUM: 'Уточните данные и экспертную оценку перед включением в итоговую заявку.',
  HIGH: 'Устраните блокирующие замечания или пересмотрите объём формулы перед включением.',
}
