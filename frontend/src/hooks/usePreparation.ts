import { useEffect, useRef, useState } from 'react'
import { api, type SourceFile } from '../api/client'
import {
  advancePreparation, phaseLabels,
  type Preparation, type PreparationResult,
} from '../api/preparation'

const storageKey = 'patentflow.preparation'
const phases = ['intake', 'discovery', 'parse', 'match'] as const

function savedPreparation(): Preparation | null {
  const value = localStorage.getItem(storageKey)
  if (!value) return null
  const saved = JSON.parse(value)
  if (
    saved.projectId !== localStorage.getItem('patentflow.projectId') ||
    typeof saved.runId !== 'string' ||
    !phases.includes(saved.phase) ||
    typeof saved.needsReview !== 'boolean'
  ) throw new Error('Не удалось восстановить запуск. Запустите подготовку заново.')
  return saved
}

export function usePreparation() {
  const [restored] = useState(() => {
    try {
      return { session: savedPreparation(), error: '' }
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
  }, [session, retry])

  async function start(files: SourceFile[]) {
    if (starting.current || status === 'running' || !files.length) return
    starting.current = true
    setStartingRun(true)
    setMessage('Запуск проверки оригиналов…')
    try {
      const projectId = localStorage.getItem('patentflow.projectId')
      if (!projectId) throw new Error('Сначала загрузите материалы проекта.')
      // Pin the latest registered version of each original for this preparation.
      const latest = new Map<string, SourceFile>()
      for (const file of files) {
        if (file.project_id !== projectId) throw new Error('Обновите список материалов проекта.')
        const previous = latest.get(file.original_name)
        if (!previous || previous.version < file.version) latest.set(file.original_name, file)
      }
      const run = await api.startRun(projectId, Array.from(latest.values(), (file) => file.id))
      const next: Preparation = { projectId, runId: run.id, phase: 'intake', needsReview: false }
      localStorage.setItem(storageKey, JSON.stringify(next))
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

  return {
    status, message, completed, context,
    continueDiscovery: (projectId: string, runId: string) => {
      const next: Preparation = {
        projectId, runId, discoveryRunId: runId, phase: 'discovery', needsReview: false,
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
