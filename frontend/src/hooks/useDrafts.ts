import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { drafts, type Draft, type DraftSummary, type DraftPlan, type DraftSettings } from '../api/drafts'

type Generation = { id: string }
export function useDrafts(projectId: string, preferredId?: string) {
  const key = `patentflow.drafts.${projectId}`
  const [restored] = useState(() => {
    try {
      const raw = localStorage.getItem(key)
      const value = raw ? JSON.parse(raw) : {}
      if (!value || typeof value !== 'object' ||
        (value.selected !== undefined && typeof value.selected !== 'string') ||
        (value.generation && typeof value.generation.id !== 'string')) throw new Error('Не удалось восстановить черновик.')
      return { selected: value.selected as string | undefined, generation: value.generation as Generation | undefined, error: '' }
    } catch (error) {
      return { selected: undefined, generation: undefined, error: error instanceof Error ? error.message : 'Не удалось восстановить черновик.' }
    }
  })
  const [selected, setSelected] = useState(restored.selected)
  const [generation, setGeneration] = useState(restored.generation)
  const [items, setItems] = useState<DraftSummary[]>([])
  const [draft, setDraft] = useState<Draft | null>(null)
  const [plan, setPlan] = useState<DraftPlan | null>(null)
  const [generationStatus, setGenerationStatus] = useState('')
  const [busy, setBusy] = useState(false)
  const [creating, setCreating] = useState(false)
  const [message, setMessage] = useState(restored.error)
  const [revision, setRevision] = useState(0)
  const lock = useRef(false)

  const persist = useCallback((selection?: string, pending?: Generation) => {
    localStorage.setItem(key, JSON.stringify({ selected: selection, generation: pending }))
  }, [key])
  useEffect(() => {
    function selectSaved() {
      try {
        const saved = JSON.parse(localStorage.getItem(key) ?? '{}')
        if (typeof saved.selected === 'string') { setDraft(null); setSelected(saved.selected); setGeneration(undefined); setRevision((n) => n + 1) }
      } catch { setMessage('Не удалось открыть выбранный черновик.') }
    }
    window.addEventListener('patentflow:draft-selected', selectSaved)
    return () => window.removeEventListener('patentflow:draft-selected', selectSaved)
  }, [key])

  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      setBusy(true)
      try {
        if (generation) {
          const [jobResult, planResult] = await Promise.allSettled([
            api.run(generation.id, controller.signal),
            drafts.plan(projectId, generation.id, controller.signal),
          ])
          if (controller.signal.aborted) return
          if (planResult.status === 'fulfilled') setPlan(planResult.value)
          if (jobResult.status === 'rejected') throw jobResult.reason
          const job = jobResult.value
          if (job.project_id !== projectId || job.stage !== 'patent_draft') throw new Error('Выбран другой запуск генерации.')
          setGenerationStatus(job.status)
          if (job.status === 'FAILED') throw new Error(job.error?.message ?? 'Генерация завершилась ошибкой.')
          if (job.status !== 'SUCCEEDED') {
            setMessage('Генерация черновика…')
            timer = setTimeout(() => void load(), 1500)
            return
          }
          const draftId = job.result?.draft_id
          if (typeof draftId !== 'string') throw new Error('Сервер не вернул готовый черновик.')
          persist(draftId)
          setSelected(draftId)
          setGeneration(undefined)
          window.dispatchEvent(new Event('patentflow:draft-updated'))
          return
        }
        const all: DraftSummary[] = []
        let page: DraftSummary[]
        do {
          page = await drafts.list(projectId, all.length, controller.signal)
          all.push(...page)
        } while (page.length === 100)
        const id = preferredId ?? selected ?? all[0]?.id
        if (id && localStorage.getItem(`patentflow.automatic.${projectId}`) === id) {
          const application = await api.automatic(projectId, id, controller.signal)
          if (controller.signal.aborted) return
          if (!application.document_ready) {
            setItems(all); setDraft(null)
            if (application.status === 'SUPERSEDED') {
              setBusy(false); setMessage('Этот запуск заменён новым набором материалов. Выберите готовую заявку из списка.')
              return
            }
            setMessage('Формируется итоговая заявка. Обработка научных документов может занять несколько минут.')
            timer = setTimeout(() => void load(), 1500)
            return
          }
        }
        const current = id ? await drafts.get(projectId, id, undefined, controller.signal) : null
        if (controller.signal.aborted) return
        setItems(all)
        setDraft(current)
        if (!selected && id) {
          persist(id)
          setSelected(id)
        }
        setMessage(current ? 'Черновик загружен.' : restored.error || 'Черновиков пока нет.')
        setBusy(false)
        if (current?.automatic?.status === 'PROCESSING' || current?.automatic?.status === 'NEEDS_REVIEW') timer = setTimeout(() => void load(), 2000)
      } catch (error) {
        if (!controller.signal.aborted) {
          setMessage(error instanceof Error ? error.message : 'Не удалось загрузить черновик.')
          setBusy(false)
        }
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [projectId, generation, selected, preferredId, revision, persist, restored.error])

  async function create(settings: DraftSettings) {
    if (busy || lock.current) return
    lock.current = true
    setCreating(true)
    try {
      const job = await drafts.create(projectId, settings)
      const pending = { id: job.id }
      persist(selected, pending)
      setDraft(null)
      setPlan(null)
      setGenerationStatus(job.status)
      setGeneration(pending)
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Не удалось запустить генерацию.')
    } finally {
      lock.current = false
      setCreating(false)
    }
  }

  async function resume() {
    if (!generation || lock.current || busy) return
    lock.current = true
    setCreating(true)
    try {
      await drafts.resume(projectId, generation.id)
      setGenerationStatus('QUEUED')
      setRevision((value) => value + 1)
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Не удалось возобновить генерацию.')
    } finally {
      lock.current = false
      setCreating(false)
    }
  }
  return {
    items, draft, plan, selected, generation, generationStatus,
    busy: busy || creating, message, create, resume,
    select: (id: string) => {
      persist(id)
      setDraft(null)
      setSelected(id)
      setGeneration(undefined)
      setGenerationStatus('')
      setPlan(null)
      window.dispatchEvent(new Event('patentflow:draft-selected'))
    },
    refresh: () => { setDraft(null); setRevision((value) => value + 1) },
    updated: (next: Draft) => {
      setDraft(next)
      setItems((previous) => previous.map((item) => item.id === next.id ? next : item))
      window.dispatchEvent(new Event('patentflow:draft-updated'))
    },
  }
}
