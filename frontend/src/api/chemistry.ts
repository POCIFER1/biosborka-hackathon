import type { CriteriaReview } from './patentCriteria'
import type { FormulaRisk } from './formulaRisk'
import type { ExpertHistoryEntry } from './reviews'
import { request, type Run } from './client'

export type AnalysisSettings = {
  similarity?: number
  fingerprint_radius?: number
  fingerprint_bits?: number
  min_core_atoms?: number
  mcs_timeout_seconds?: number
  decomposition_timeout_seconds?: number
  max_core_candidates?: number
  max_subseries_mcs?: number
  large_r_group_fraction?: number | null
  unified_series_name?: string
  series?: {
    name: string
    compound_ids: string[]
    core_smarts?: string
    reviewer_id: string
    rationale: string
  }[]
}
export type RuleApproval = { reviewer_id: string; rationale: string; evidence_ids: string[] }
export type MarkushSettings = {
  scaffold_source?: 'selected_core' | 'fragment_scaffold' | 'variable_scaffold'
  expand_paired_groups?: boolean
  rule_version?: string
  enumeration_limit?: number
  exclusions?: { groups: Record<string, string>; approval: RuleApproval }[]
  classes?: { name: string; site: string; smarts: string; members: string[]; approval: RuleApproval;
    chemical_class?: 'HALOGEN' | 'ALKYL' | 'ARYL' | 'HETEROARYL' | null; carbon_bounds: [number, number] }[]
  activity_rules?: { assay_id: string; endpoint: string; unit: string; weak_when: 'at_or_above' | 'at_or_below'; threshold: string }[]
}
export type ApprovalSet = Omit<MarkushDecision, 'decision' | 'additional_variant_ids'> & { variant_ids: string[] }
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
export type AnalysisSummary = { id: string; created_at: string; dataset_revision_id: string; series_count: number }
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
  analyses: (project: string, offset = 0, signal?: AbortSignal) =>
    request<AnalysisSummary[]>(`/projects/${project}/analyses?offset=${offset}&limit=100`, { signal }),
  analyze: (project: string, match: string, settings?: AnalysisSettings) =>
    request<Run>(`/projects/${project}/match-runs/${match}/analyze`, post(settings)),
  analysis: (project: string, id: string, signal?: AbortSignal) =>
    request<Analysis>(`/projects/${project}/analyses/${id}`, { signal }),
  generate: (project: string, analysis: string, series: string, core?: string, settings?: MarkushSettings) =>
    request<Run>(`/projects/${project}/analyses/${analysis}/markush`, post({
      ...settings, series_name: series, ...(core ? { core_candidate_id: core } : {}),
    })),
  variants: (project: string, run: string, signal?: AbortSignal) =>
    request<Variants>(`/projects/${project}/markush-variants?run_id=${encodeURIComponent(run)}`, { signal }),
  validate: (project: string, run: string, signal?: AbortSignal) =>
    request<Run>(`/projects/${project}/markush-runs/${run}/validation`, { ...post(), signal }),
  validation: (project: string, run: string, signal?: AbortSignal) =>
    request<Validation>(`/projects/${project}/markush-runs/${run}/validation`, { signal }),
  decide: (project: string, variant: string, decision: MarkushDecision) =>
    request(`/projects/${project}/markush-variants/${variant}/decision`, post(decision)),
  approveSet: (project: string, run: string, body: ApprovalSet) =>
    request(`/projects/${project}/markush-runs/${run}/approval-sets`, post(body)),
}
