import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type SourceFile, type AutomaticApplication } from '../api/client'
import {
  advancePreparation, phaseLabels, latestSourceIds,
  type Preparation, type PreparationResult,
} from '../api/preparation'

const phases = ['intake', 'discovery', 'parse', 'match'] as const

function savedPreparation(projectId?: string): Preparation | null {
  if (!projectId) return null
  const scopedKey = `patentflow.preparation.${projectId}`
  const value = localStorage.getItem(scopedKey) ?? localStorage.getItem('patentflow.preparation')
  if (!value) return null
  const saved = JSON.parse(value)
  if (saved.projectId !== projectId) return null
  if (
    typeof saved.runId !== 'string' ||
    !phases.includes(saved.phase) ||
    typeof saved.needsReview !== 'boolean'
  ) throw new Error('Не удалось восстановить запуск. Запустите подготовку заново.')
  localStorage.setItem(scopedKey, value)
  return saved
}

export function usePreparation(activeProjectId?: string) {
  const storageKey = `patentflow.preparation.${activeProjectId}`
  const [restored] = useState(() => {
    try {
      return { session: savedPreparation(activeProjectId), error: '' }
    } catch (error) {
      return { session: null, error: error instanceof Error ? error.message : 'Не удалось восстановить запуск.' }
    }
  })
  const [context, setContext] = useState<Preparation | null>(restored.session)
  const [session, setSession] = useState<Preparation | null>(restored.session)
  const [status, setStatus] = useState<PreparationResult | 'idle' | 'running' | 'error'>(
    restored.error ? 'error' : restored.session ? 'running' : 'idle',
  )
  const [message, setMessage] = useState(restored.error)
  const [completed, setCompleted] = useState(0)
  const [retry, setRetry] = useState(0)
  const starting = useRef(false)
  const [startingRun, setStartingRun] = useState(false)

  useEffect(() => {
    if (!session) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    let current = session

    async function poll() {
      try {
        setStatus('running')
        setMessage(`${phaseLabels[current.phase]}…`)
        setCompleted(phases.indexOf(current.phase))
        const run = await api.run(current.runId, controller.signal)
        const next = await advancePreparation(current, run, controller.signal)
        if (controller.signal.aborted) return
        if (typeof next === 'string') {
          setStatus(next)
          if (next === 'ready') {
            setCompleted(4)
            setMessage('Материалы разобраны и сопоставлены. Подготовка данных завершена.')
          } else if (next === 'needs_review') {
            setCompleted(3)
            setMessage('Материалы разобраны. Требуются уточнения плана распознавания перед сопоставлением.')
          } else {
            setMessage(`${phaseLabels[current.phase]}: ${run.error?.message ?? 'обработка завершилась ошибкой.'}`)
          }
          return
        }
        localStorage.setItem(storageKey, JSON.stringify(next))
        const changed = next.runId !== current.runId
        if (changed) setContext(next)
        current = next
        timer = setTimeout(() => void poll(), changed ? 0 : 1500)
      } catch (error) {
        if (controller.signal.aborted) return
        setStatus('error')
        setMessage(error instanceof Error ? error.message : 'Не удалось проверить обработку.')
      }
    }

    void poll()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [session, retry, storageKey])

  async function start(files: SourceFile[]) {
    if (starting.current || status === 'running' || !files.length) return
    starting.current = true
    setStartingRun(true)
    setMessage('Запуск проверки оригиналов…')
    try {
      const projectId = activeProjectId
      if (!projectId) throw new Error('Сначала загрузите материалы проекта.')
      if (files.some((file) => file.project_id !== projectId)) {
        throw new Error('Обновите список материалов проекта.')
      }
      const sourceIds = latestSourceIds(files)
      const run = await api.startRun(projectId, sourceIds)
      const next: Preparation = {
        projectId, runId: run.id, phase: 'intake', needsReview: false, sourceIds,
      }
      localStorage.setItem(storageKey, JSON.stringify(next))
      setStatus('running')
      setCompleted(0)
      setContext(next)
      setSession(next)
    } catch (error) {
      setStatus('error')
      setMessage(error instanceof Error ? error.message : 'Не удалось запустить подготовку.')
    } finally {
      starting.current = false
      setStartingRun(false)
    }
  }
  const syncAutomatic = useCallback((application: AutomaticApplication) => {
    const flow = application.workflow
    const phase = flow.match_id ? 'match' : flow.parse_id && flow.phase !== 'discovery' ? 'parse' : flow.discovery_id ? 'discovery' : 'intake'
    const runId = phase === 'match' ? flow.match_id : phase === 'parse' ? flow.parse_id : phase === 'discovery' ? flow.discovery_id : flow.intake_id
    if (!runId) return
    const next: Preparation = { projectId: application.project_id, runId, phase,
      needsReview: application.status === 'NEEDS_REVIEW', sourceIds: application.source_ids,
      discoveryRunId: flow.discovery_id, parseRunId: flow.parse_id }
    localStorage.setItem(storageKey, JSON.stringify(next))
    setSession(null); setContext(next)
    setStatus(phase === 'match' ? 'ready' : application.status === 'NEEDS_REVIEW' ? 'needs_review' : application.status === 'FAILED' ? 'failed' : 'running')
    setCompleted(phase === 'match' ? 4 : phases.indexOf(phase))
    setMessage(phase === 'match' ? 'Материалы подготовлены автоматически.' : application.issue?.message ?? `${phaseLabels[phase]}…`)
  }, [storageKey])

  return {
    status, message, completed, context, syncAutomatic,
    continueDiscovery: (projectId: string, runId: string) => {
      const next: Preparation = {
        projectId, runId, discoveryRunId: runId, phase: 'discovery', needsReview: false,
        sourceIds: context?.projectId === projectId ? context.sourceIds : undefined,
      }
      localStorage.setItem(storageKey, JSON.stringify(next))
      setContext(next)
      setStatus('running')
      setSession(next)
    },
    busy: startingRun || status === 'running',
    start,
    reconnect: () => setRetry((previous) => previous + 1),
    canReconnect: session !== null && status === 'error',
  }
}
