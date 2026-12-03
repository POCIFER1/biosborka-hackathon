import { useEffect, useState } from 'react'
import { drafts, type Draft, type DraftSummary } from '../api/drafts'
import { exportsApi, canAcceptExport, type ExportReport } from '../api/exports'
import { buildPatentTasks, type PatentTask } from '../api/patentTasks'
import type { Role } from '../types/project'

export function usePatentTasks(projectId: string | undefined, active: boolean, role: Role, publicationKey?: string) {
  const [items, setItems] = useState<DraftSummary[]>([])
  const [draft, setDraft] = useState<Draft | null>(null)
  const [report, setReport] = useState<ExportReport | null>(null)
  const [tasks, setTasks] = useState<PatentTask[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const refresh = () => setRevision((value) => value + 1)
    window.addEventListener('patentflow:draft-selected', refresh)
    window.addEventListener('patentflow:draft-updated', refresh)
    return () => {
      window.removeEventListener('patentflow:draft-selected', refresh)
      window.removeEventListener('patentflow:draft-updated', refresh)
    }
  }, [])

  useEffect(() => {
    if (!active || !projectId) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      setLoading(true)
      setError('')
      setDraft(null)
      setReport(null)
      setTasks([])
      try {
        const all: DraftSummary[] = []
        let page: DraftSummary[]
        do {
          page = await drafts.list(projectId!, all.length, controller.signal)
          all.push(...page)
        } while (page.length === 100)
        const raw = localStorage.getItem(`patentflow.drafts.${projectId}`)
        const selected = raw ? JSON.parse(raw)?.selected : undefined
        const currentId = all.find((item) => item.id === selected)?.id ?? all[0]?.id
        const current = currentId ? await drafts.get(projectId!, currentId, undefined, controller.signal) : null
        if (controller.signal.aborted) return
        setItems(all)
        setDraft(current)
        setReport(null)
        setTasks(current ? buildPatentTasks(current) : [])
        if (current) {
          if (current.automatic) {
            if (current.automatic.status === 'PROCESSING' || current.automatic.status === 'NEEDS_REVIEW') timer = setTimeout(() => void load(), 2000)
            return
          }
          const validationId = localStorage.getItem(`patentflow.export.${projectId}.${current.id}.${current.version}`)
          if (validationId) {
            const validation = await exportsApi.report(projectId!, current.id, validationId, controller.signal)
            if (controller.signal.aborted) return
            if (validation.report && (validation.report.draft_id !== current.id ||
              validation.report.draft_version !== current.version)) {
              throw new Error('Отчёт относится к другой версии. Откройте черновик и выполните актуальную проверку.')
            }
            setReport(validation)
            setTasks(buildPatentTasks(current, validation))
            if (validation.job_status === 'RUNNING' || validation.job_status === 'QUEUED') {
              timer = setTimeout(() => void load(), 1500)
            }
          } else {
            setTasks(buildPatentTasks(current, null))
          }
        }
      } catch (error) {
        if (!controller.signal.aborted) setError(error instanceof Error ? error.message : 'Не удалось получить патентные задачи.')
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [projectId, active, revision, publicationKey])

  const passed = !!draft && draft.status !== 'STALE' && canAcceptExport(report, draft.id, draft.version)
  const completed = passed ? report?.acceptance ? 2 : 1 : 0
  return {
    items, draft, report, tasks: tasks.filter((task) => task.role === role), role, loading, error, completed,
    progress: completed * 50,
    refresh: () => setRevision((value) => value + 1),
    select: (id: string) => {
      if (!projectId) return
      localStorage.setItem(`patentflow.drafts.${projectId}`, JSON.stringify({ selected: id }))
      setDraft(null)
      setReport(null)
      setTasks([])
      setRevision((value) => value + 1)
    },
  }
}
