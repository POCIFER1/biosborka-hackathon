import { useEffect, useState } from 'react'
import { api, type AutomaticApplication } from '../api/client'

export function useAutomaticApplication(projectId?: string, createdId?: string) {
  const [application, setApplication] = useState<AutomaticApplication | null>(null)
  const [message, setMessage] = useState('')
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const refresh = () => setRevision((value) => value + 1)
    window.addEventListener('patentflow:automatic-updated', refresh)
    return () => window.removeEventListener('patentflow:automatic-updated', refresh)
  }, [])
  useEffect(() => {
    if (!projectId) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      try {
        const id = createdId ?? localStorage.getItem(`patentflow.automatic.${projectId}`)
        if (!id) return
        const next = await api.automatic(projectId!, id, controller.signal)
        if (controller.signal.aborted) return
        if (next.workflow.match_id && next.workflow.analysis_id) {
          const key = `patentflow.chemistry.${projectId}.${next.workflow.match_id}`
          let existing
          try { existing = JSON.parse(localStorage.getItem(key) ?? 'null') } catch { existing = null }
          if (!existing || existing.automaticId === next.id) {
            const value = JSON.stringify({ automaticId: next.id, analysisId: next.workflow.analysis_id, markushRunId: next.workflow.markush_ids?.[0] })
            if (value !== localStorage.getItem(key)) {
              localStorage.setItem(key, value); window.dispatchEvent(new Event('patentflow:chemistry-ready'))
            }
          }
        }
        setApplication(next); setMessage('')
        if (next.status !== 'SUPERSEDED' && (!next.document_ready || next.status === 'PROCESSING' || next.status === 'NEEDS_REVIEW')) timer = setTimeout(() => void load(), !next.document_ready ? 1500 : 4000)
      } catch (error) {
        if (!controller.signal.aborted) {
          setMessage(error instanceof Error ? error.message : 'Не удалось обновить автоматическую заявку.')
          timer = setTimeout(() => void load(), 4000)
        }
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [projectId, createdId, revision])
  return { application, message, refresh: () => setRevision((value) => value + 1) }
}
