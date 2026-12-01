import type { CriteriaReview } from './patentCriteria'
import type { FormulaRisk } from './formulaRisk'
import type { ExpertHistoryEntry } from './reviews'
import { request, type Run } from './client'

export type AnalysisSettings = {
  unified_series_name?: string
  series?: {
    name: string
    compound_ids: string[]
    core_smarts: string
    reviewer_id: string
    rationale: string
  }[]
}
export type ChemistryIssue = { code: string; remediation?: string; severity?: string }
export type Analysis = {
  id: string
  dataset_revision_id: string
  warnings: ChemistryIssue[]
  series: {
    name: string
    compound_ids: string[]
    selected_core_id: string | null
    cores: { core_id: string; smarts?: string }[]
    warnings: ChemistryIssue[]
  }[]
}
export type Variant = {
  id: string
  level: string
  rationale: string
  model: {
    mapped_core_smiles: string
    group_definitions: Record<string, string[]>
    observed_combinations: Record<string, string>[]
  }
  issues: ChemistryIssue[]
}
export type Variants = { variants: Variant[]; issues: ChemistryIssue[] }
export type FormulaMember = { variant_id: string; uses: ('DESCRIPTION' | 'CLAIMS')[]; rationale: string }
export type MarkushReview = ExpertHistoryEntry & {
  decision: string
  variant_id: string
  criteria_reviews: Record<string, CriteriaReview> | null
  formula_members: FormulaMember[] | null
}
export type Validation = {
  evidence: Record<string, { source_file_id: string; source_version: number; locator: Record<string, unknown> }>
  reviews: MarkushReview[]
  validation_id: string
  status: string
  review_version: number
  active_approval_id: string | null
  issues: ChemistryIssue[]
  variants: { variant_id: string; passed: boolean; issues: ChemistryIssue[]; risk?: FormulaRisk }[]
}
export type MarkushDecision = {
  decision: 'APPROVE' | 'REJECT' | 'REQUEST_CHANGES'
  expected_version: number
  validation_id: string
  reviewer_id: string
  rationale: string
  additional_variant_ids?: string[]
  formula_uses?: Record<string, ('DESCRIPTION' | 'CLAIMS')[]>
  formula_rationales?: Record<string, string>
  formula_criteria?: Record<string, CriteriaReview>
}
const post = (body?: unknown) => ({
  method: 'POST',
  ...(body === undefined ? {} : {
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }),
})
export const chemistry = {
  analyze: (project: string, match: string, settings?: AnalysisSettings) =>
    request<Run>(`/projects/${project}/match-runs/${match}/analyze`, post(settings)),
  analysis: (project: string, id: string, signal?: AbortSignal) =>
    request<Analysis>(`/projects/${project}/analyses/${id}`, { signal }),
  generate: (project: string, analysis: string, series: string, core?: string) =>
    request<Run>(`/projects/${project}/analyses/${analysis}/markush`, post({
      series_name: series, ...(core ? { core_candidate_id: core } : {}),
    })),
  variants: (project: string, run: string, signal?: AbortSignal) =>
    request<Variants>(`/projects/${project}/markush-variants?run_id=${encodeURIComponent(run)}`, { signal }),
  validate: (project: string, run: string, signal?: AbortSignal) =>
    request<Run>(`/projects/${project}/markush-runs/${run}/validation`, { ...post(), signal }),
  validation: (project: string, run: string, signal?: AbortSignal) =>
    request<Validation>(`/projects/${project}/markush-runs/${run}/validation`, { signal }),
  decide: (project: string, variant: string, decision: MarkushDecision) =>
    request(`/projects/${project}/markush-variants/${variant}/decision`, post(decision)),
}
