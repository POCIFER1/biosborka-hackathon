import { useEffect, useRef, useState } from 'react'
import { api, type ApplicationSummary } from '../api/client'

export function useApplications() {
  const [items, setItems] = useState<ApplicationSummary[]>([])
  const [activeId, setActiveId] = useState(() => localStorage.getItem('patentflow.projectId') ?? undefined)
  const [loading, setLoading] = useState(true)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const lock = useRef(false)
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      setLoading(true); setError('')
      try {
        const all: ApplicationSummary[] = []
        let page: ApplicationSummary[]
        do { page = await api.applications(all.length, controller.signal); all.push(...page) } while (page.length === 100)
        if (!controller.signal.aborted) setItems(all)
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Не удалось загрузить заявки.')
      } finally { if (!controller.signal.aborted) setLoading(false) }
    }
    void load()
    return () => controller.abort()
  }, [revision])
  function activate(id: string) {
    localStorage.setItem('patentflow.projectId', id)
    setActiveId(id)
  }
  async function create() {
    if (lock.current) return
    lock.current = true; setCreating(true); setError('')
    try {
      const project = await api.createProject()
      activate(project.id)
      setRevision((value) => value + 1)
      return project.id
    } catch (failure) { setError(failure instanceof Error ? failure.message : 'Не удалось создать заявку.') }
    finally { lock.current = false; setCreating(false) }
  }
  return { items, activeId, loading, creating, error, activate, create, refresh: () => setRevision((value) => value + 1) }
}
