import { useEffect, useState } from 'react'
import { reviews, type DiscoveryState, type ReviewCase, type Diagnostic } from '../api/reviews'
import type { Preparation } from '../api/preparation'
import { taskRole } from '../api/taskRoles'

export function useExpertTasks(context: Preparation | null, preparationStatus: string) {
  const [discovery, setDiscovery] = useState<DiscoveryState | null>(null)
  const [cases, setCases] = useState<ReviewCase[]>([])
  const [diagnostics, setDiagnostics] = useState<Diagnostic[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      setLoading(true)
      setError('')
      setDiscovery(null)
      setCases([])
      setDiagnostics([])
      try {
        const projectId = context?.projectId ?? localStorage.getItem('patentflow.projectId')
        if (!projectId) return
        const diagnosticRows = await reviews.diagnostics(projectId, controller.signal)
        if (controller.signal.aborted) return
        setDiagnostics(diagnosticRows)
        if (!context || !['ready', 'needs_review'].includes(preparationStatus)) return
        if (context.discoveryRunId) {
          let current = await reviews.discovery(projectId, context.discoveryRunId, controller.signal)
          for (let attempt = 0; current.current_run_id !== current.run_id && attempt < 5; attempt++) {
            current = await reviews.discovery(projectId, current.current_run_id, controller.signal)
          }
          if (controller.signal.aborted) return
          if (current.current_run_id !== current.run_id) throw new Error('План изменяется. Обновите список задач.')
          setDiscovery(current)
          if (current.run_id !== context.discoveryRunId || !current.current) return
        }
        if (context.phase === 'match' && preparationStatus === 'ready') {
          const allCases: ReviewCase[] = []
          let page: ReviewCase[]
          do {
            page = await reviews.cases(projectId, context.runId, allCases.length, controller.signal)
            allCases.push(...page)
          } while (page.length === 100)
          if (!controller.signal.aborted) setCases(allCases)
        }
      } catch (error) {
        if (!controller.signal.aborted) setError(error instanceof Error ? error.message : 'Не удалось получить задачи.')
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }
    void load()
    return () => controller.abort()
  }, [context, preparationStatus, revision])

  const questions = discovery?.questions.filter((question) =>
    !discovery.answers[question.id] && question.status !== 'DEFERRED_TO_MATCH_REVIEW') ?? []
  const openCases = cases.filter((item) => !['CONFIRMED_EXPERT', 'REJECTED'].includes(item.status))
  const chemicalDiagnostics = diagnostics.filter((item) => taskRole(item) === 'chemist')
  return {
    discovery, questions, cases, diagnostics: chemicalDiagnostics,
    patentDiagnostics: diagnostics.filter((item) => taskRole(item) === 'patent'), loading, error, notice,
    count: questions.length + openCases.length + chemicalDiagnostics.length,
    progress: cases.length ? Math.round((cases.length - openCases.length) / cases.length * 100) : 0,
    refresh: (message = '') => {
      setNotice(message)
      setRevision((value) => value + 1)
    },
  }
}
