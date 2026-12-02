import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { chemistry, type Analysis, type AnalysisSettings, type MarkushSettings, type Variants, type Validation } from '../api/chemistry'

type Kind = 'analysis' | 'markush' | 'validation'
type Workflow = {
  analysisId?: string
  markushRunId?: string
  pending?: { id: string; kind: Kind }
}
const labels: Record<Kind, string> = {
  analysis: 'Химический анализ', markush: 'Генерация формул', validation: 'Проверка формул',
}
export function useChemistry(projectId: string, matchRunId: string) {
  const key = `patentflow.chemistry.${projectId}.${matchRunId}`
  const [restored] = useState(() => {
    try {
      const raw = localStorage.getItem(key)
      const value: Workflow = raw ? JSON.parse(raw) : {}
      if (!value || typeof value !== 'object' ||
        (value.analysisId !== undefined && typeof value.analysisId !== 'string') ||
        (value.markushRunId !== undefined && typeof value.markushRunId !== 'string') ||
        (value.pending && (typeof value.pending.id !== 'string' || !(value.pending.kind in labels)))) {
        throw new Error('Не удалось восстановить химический анализ.')
      }
      return { value, error: '' }
    } catch (error) {
      return { value: {} as Workflow, error: error instanceof Error ? error.message : 'Не удалось восстановить обработку.' }
    }
  })
  const [workflow, setWorkflow] = useState(restored.value)
  const [analysis, setAnalysis] = useState<Analysis | null>(null)
  const [variants, setVariants] = useState<Variants | null>(null)
  const [validation, setValidation] = useState<Validation | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(restored.error)
  const [revision, setRevision] = useState(0)
  const locked = useRef(false)

  const save = useCallback((next: Workflow) => {
    localStorage.setItem(key, JSON.stringify(next))
    setWorkflow(next)
  }, [key])
  useEffect(() => {
    function sync() {
      try {
        const next = JSON.parse(localStorage.getItem(key) ?? '{}')
        if (typeof next.analysisId === 'string') setWorkflow(next)
      } catch { setMessage('Не удалось получить автоматически подготовленные формулы.') }
    }
    window.addEventListener('patentflow:chemistry-ready', sync)
    return () => window.removeEventListener('patentflow:chemistry-ready', sync)
  }, [key])

  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      setBusy(true)
      try {
        if (workflow.pending) {
          const pending = workflow.pending
          setMessage(`${labels[pending.kind]}…`)
          const run = await api.run(pending.id, controller.signal)
          if (controller.signal.aborted) return
          if (run.project_id !== projectId || run.id !== pending.id) throw new Error('Запуск относится к другому проекту.')
          if (run.status === 'FAILED') throw new Error(run.error?.message ?? 'Обработка завершилась ошибкой.')
          if (run.status !== 'SUCCEEDED') {
            timer = setTimeout(() => void load(), 1500)
            return
          }
          if (pending.kind === 'markush') {
            const validationRun = await chemistry.validate(projectId, pending.id, controller.signal)
            if (controller.signal.aborted) return
            save({ ...workflow, pending: { id: validationRun.id, kind: 'validation' } })
          } else {
            save({ ...workflow, pending: undefined })
          }
          return
        }
        const results = await Promise.allSettled([
          workflow.analysisId ? chemistry.analysis(projectId, workflow.analysisId, controller.signal) : Promise.resolve(null),
          workflow.markushRunId ? chemistry.variants(projectId, workflow.markushRunId, controller.signal) : Promise.resolve(null),
          workflow.markushRunId ? chemistry.validation(projectId, workflow.markushRunId, controller.signal) : Promise.resolve(null),
        ])
        if (controller.signal.aborted) return
        const [analysisResult, variantsResult, validationResult] = results
        if (analysisResult.status === 'fulfilled') setAnalysis(analysisResult.value)
        if (variantsResult.status === 'fulfilled') setVariants(variantsResult.value)
        if (validationResult.status === 'fulfilled') setValidation(validationResult.value)
        const failure = results.find((result) => result.status === 'rejected')
        if (failure?.status === 'rejected') throw failure.reason
        setMessage(workflow.analysisId ? 'Результаты обновлены.' : restored.error)
        setBusy(false)
      } catch (error) {
        if (!controller.signal.aborted) {
          setMessage(error instanceof Error ? error.message : 'Не удалось получить результаты.')
          setBusy(false)
        }
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [workflow, revision, projectId, save, restored.error])

  async function start(kind: 'analysis' | 'markush', series = '', core = '', settings?: AnalysisSettings, rules?: MarkushSettings) {
    if (busy || locked.current) return
    locked.current = true
    setBusy(true)
    setMessage('Запуск обработки…')
    try {
      if (kind === 'markush' && !workflow.analysisId) throw new Error('Сначала выполните химический анализ.')
      const run = kind === 'analysis'
        ? await chemistry.analyze(projectId, matchRunId, settings)
        : await chemistry.generate(projectId, workflow.analysisId!, series, core, rules)
      const next = kind === 'analysis'
        ? { analysisId: run.id, pending: { id: run.id, kind } }
        : { ...workflow, markushRunId: run.id, pending: { id: run.id, kind } }
      save(next)
      setVariants(null)
      setValidation(null)
      if (kind === 'analysis') setAnalysis(null)
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Не удалось запустить обработку.')
      setBusy(false)
    } finally {
      locked.current = false
    }
  }
  return {
    workflow, analysis, variants, validation, busy, message, start,
    validate: async () => {
      if (busy || !workflow.markushRunId) return
      setBusy(true)
      try {
        const run = await chemistry.validate(projectId, workflow.markushRunId)
        save({ ...workflow, pending: { id: run.id, kind: 'validation' } })
      } catch (error) { setMessage(error instanceof Error ? error.message : 'Проверка не запущена.'); setBusy(false) }
    },
    restore: (analysisId: string, markushRunId?: string) => {
      if (!busy) { setAnalysis(null); setVariants(null); setValidation(null); save({ analysisId, markushRunId }) }
    },
    refresh: () => { setValidation(null); setRevision((value) => value + 1) },
  }
}
