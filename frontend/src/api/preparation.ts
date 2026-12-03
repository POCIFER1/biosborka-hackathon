import { api, type Run, type SourceFile } from './client'

export type Phase = 'intake' | 'discovery' | 'parse' | 'match'
export type Preparation = {
  projectId: string
  runId: string
  phase: Phase
  needsReview: boolean
  parseRunId?: string
  discoveryRunId?: string
  sourceIds?: string[]
}

export const phaseLabels: Record<Phase, string> = {
  intake: 'Проверка оригиналов',
  discovery: 'Распознавание материалов',
  parse: 'Разбор материалов',
  match: 'Сопоставление данных',
}

export type PreparationResult = 'ready' | 'needs_review' | 'failed'

export async function advancePreparation(
  state: Preparation,
  run: Run,
  signal: AbortSignal,
): Promise<Preparation | PreparationResult> {
  if (run.id !== state.runId) throw new Error('Сервер вернул другой запуск.')
  if (run.project_id !== state.projectId) throw new Error('Запуск относится к другому проекту.')
  if (run.status === 'FAILED') return 'failed'
  if (run.status !== 'SUCCEEDED') return state

  if (state.phase === 'intake') {
    const next = await api.prepare(run.id, signal)
    return { ...state, runId: next.id, discoveryRunId: next.id, phase: 'discovery' }
  }
  if (state.phase === 'discovery') {
    const parseId = run.result?.parse_run_id
    if (typeof parseId !== 'string') throw new Error('Сервер не вернул запуск разбора материалов.')
    return {
      ...state, runId: parseId, parseRunId: parseId, phase: 'parse',
      needsReview: run.result?.status === 'NEEDS_REVIEW',
    }
  }
  if (state.phase === 'parse') {
    if (state.needsReview) return 'needs_review'
    if (run.result?.interpretation_status === 'STALE') {
      throw new Error('План распознавания устарел. Запустите подготовку актуальных материалов.')
    }
    const matchId = run.result?.match_run_id
    if (typeof matchId !== 'string') throw new Error('Сервер не вернул запуск сопоставления данных.')
    return { ...state, runId: matchId, phase: 'match' }
  }
  return 'ready'
}

export function latestSourceIds(files: SourceFile[]): string[] {
  const latest = new Map<string, SourceFile>()
  for (const file of files) {
    const previous = latest.get(file.original_name)
    if (!previous || previous.version < file.version) latest.set(file.original_name, file)
  }
  return [...latest.values()].map((file) => file.id).sort()
}

export function preparationMatchesFiles(context: Preparation | null, files: SourceFile[]): boolean {
  const ids = latestSourceIds(files)
  return !!context?.sourceIds && ids.length > 0 && ids.length === context.sourceIds.length &&
    ids.every((id) => context.sourceIds?.includes(id))
}
