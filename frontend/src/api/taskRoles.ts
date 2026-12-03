import type { Role } from '../types/project'

const scientificCodes = new Set([
  'NO_CONFIRMED_SYNTHESIS', 'NO_CONFIRMED_ACTIVITY', 'PREPARATION_NOT_DESCRIBED', 'PARTIAL_PREPARATION',
  'SYNTHESIS_TRANSLATION_REVIEW_REQUIRED', 'SYNTHESIS_COMPLETENESS_LOSS',
  'SOURCE_TRANSLATION_REQUIRED', 'SOURCE_TRANSLATION_REVIEW_REQUIRED', 'SOURCE_FIGURE_REVIEW_REQUIRED',
  'SOURCE_PARSE_REVIEW_REQUIRED', 'SOURCE_TEXT_UNAVAILABLE', 'SOURCE_READ_FAILED',
  'SOURCE_INTERPRETATION_REQUIRED', 'SOURCE_STRUCTURES_REQUIRED', 'SOURCE_DECLARED_GAP_OR_CONFLICT',
  'RESULT_LINK_REVIEW_REQUIRED', 'CANDIDATE_DEPICTION_REVIEW_REQUIRED', 'CANDIDATE_FORMULA_BLOCKED',
  'NO_MARKUSH_VARIANTS', 'NO_STRUCTURES', 'INVALID_STRUCTURE_RECORDS', 'UNSTRUCTURED_FACTS_REQUIRE_REVIEW',
  'AMBIGUOUS_STRUCTURE_ID_PROPERTIES', 'INCOMPLETE_OR_NONUNIQUE_STRUCTURE_IDS',
  'STRUCTURE_IDENTIFIERS_UNRESOLVED', 'CONFLICTING_STRUCTURE_IDENTIFIERS', 'AMBIGUOUS_TABLE_HEADER',
  'TABLE_MAPPING_UNRESOLVED', 'SAMPLE_SPECIFICITY_REQUIRES_REVIEW', 'AMBIGUOUS_RESULT_COLUMNS',
  'MULTIPLE_RESULT_COLUMNS_REQUIRE_REVIEW', 'AMBIGUOUS_DECIMAL_SEPARATOR', 'MEASUREMENT_UNIT_UNRESOLVED',
  'CONFLICTING_MEASUREMENT_UNITS', 'CONFLICTING_ENDPOINTS', 'RESULT_IDENTIFIERS_UNRESOLVED',
  'DOCUMENT_FACTS_REQUIRE_REVIEW', 'CSV_DELIMITER_UNRESOLVED', 'DUPLICATE_TABLE_HEADERS',
  'UNSUPPORTED_SOURCE_FORMAT',
])
const scientificStages = new Set([
  'intake', 'discovery', 'source_discovery', 'parse', 'parsing', 'annotation', 'inventory',
  'match', 'matching', 'snapshot', 'analysis', 'chemical_analysis', 'synthesis_graph',
  'markush', 'markush_validation',
])

export function taskRole(issue: { code: string; stage?: unknown; remediation_stage?: unknown; first_stage?: unknown }): Role {
  const stage = issue.remediation_stage ?? issue.first_stage ?? issue.stage
  // Completeness losses can originate in source data or in the document renderer.
  if (issue.code === 'SYNTHESIS_COMPLETENESS_LOSS' && typeof stage === 'string') {
    return scientificStages.has(stage) ? 'chemist' : 'patent'
  }
  if (scientificCodes.has(issue.code)) return 'chemist'
  // Patent criteria concern legal scope even when reported by chemical validation.
  if (issue.code.startsWith('FORMULA_CRITERIA_') || issue.code === 'NO_APPROVED_USE_CLAIM'
    || issue.code === 'COMMON_CLAIM_SCOPE_REVIEW_REQUIRED' || issue.code === 'AUTOMATIC_DRAFT_REVIEW_REQUIRED') return 'patent'
  if (typeof stage === 'string' && scientificStages.has(stage)) return 'chemist'
  // Unclassified document issues remain visible to the patent reviewer.
  return 'patent'
}
