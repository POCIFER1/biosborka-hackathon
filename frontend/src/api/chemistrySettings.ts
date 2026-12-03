import type { AnalysisSettings, MarkushSettings, RuleApproval } from './chemistry'

export const analysisFields = [
  ['similarity', 'Порог сходства', .65, .01, 1, .01],
  ['fingerprint_radius', 'Радиус отпечатка', 2, 1, 6, 1],
  ['fingerprint_bits', 'Размер отпечатка', 2048, 128, 8192, 1],
  ['min_core_atoms', 'Минимум атомов каркаса', 3, 1, 100000, 1],
  ['mcs_timeout_seconds', 'Лимит поиска каркаса, секунды', 10, 1, 30, 1],
  ['decomposition_timeout_seconds', 'Лимит разложения, секунды', 10, 1, 30, 1],
  ['max_core_candidates', 'Максимум кандидатов каркаса', 5, 1, 10, 1],
  ['max_subseries_mcs', 'Дополнительные поиски подсерий', 2, 0, 5, 1],
] as const
export function analysisSettings(form: FormData): AnalysisSettings {
  const values = Object.fromEntries(analysisFields.map(([key, , fallback]) => [key, form.has(key) ? Number(form.get(key)) : fallback]))
  const fraction = String(form.get('large_r_group_fraction') ?? '').trim()
  return { ...values, ...(fraction ? { large_r_group_fraction: Number(fraction) } : {}) }
}

export function cleanRules(value: MarkushSettings): MarkushSettings {
  const clean = (item: RuleApproval) => ({ ...item, reviewer_id: item.reviewer_id.trim(), rationale: item.rationale.trim(), evidence_ids: item.evidence_ids.map((s) => s.trim()).filter(Boolean) })
  return { ...value, classes: value.classes?.map((item) => ({ ...item, members: item.members.map((s) => s.trim()).filter(Boolean), approval: clean(item.approval) })),
    exclusions: value.exclusions?.map((item) => ({ ...item, approval: clean(item.approval) })) }
}
