export type SourceFile = {
  id: string
  project_id: string
  original_name: string
  version: number
  size: number
  sha256: string
  media_type: string
  parse_status: string
  archived?: boolean
}

export type Run = {
  id: string
  project_id: string
  stage: string
  status: 'QUEUED' | 'RUNNING' | 'SUCCEEDED' | 'FAILED'
  attempts: number
  result: Record<string, unknown> | null
  error: { code: string; message: string; stage: string } | null
}
export type AutomaticApplication = {
  id: string; project_id: string; version: number | null; document_ready: boolean; source_ids: string[]
  status: 'PROCESSING' | 'NEEDS_REVIEW' | 'FAILED' | 'READY_FOR_REVIEW' | 'SUPERSEDED'
  processing?: { state: 'RUNNING' | 'PAUSED' | 'QUEUED' | 'FINALIZING'; stage: string;
    progress: { total: number; processed: number; included: number; updated_at: string } | null } | null
  issue: { code: string; message: string } | null
  workflow: { phase: string; intake_id?: string; discovery_id?: string; parse_id?: string; match_id?: string;
    analysis_id?: string; markush_ids?: string[]; validation_ids?: string[]; render_id?: string }
}

export type Project = { id: string; name: string; status: string; config: Record<string, unknown>; config_hash: string }
export type ApplicationSummary = { id: string; name: string; status: string; created_at: string; automatic_application_id: string | null }

export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function requestResponse(path: string, init?: RequestInit): Promise<Response> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, init)
  } catch {
    if (init?.signal?.aborted) throw init.signal.reason
    throw new Error('Не удалось связаться с сервером. Проверьте подключение и повторите попытку.')
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const detail = body?.detail
    let message = `Ошибка сервера (${response.status})`
    if (typeof detail === 'string') message = detail
    if (detail?.message) message = detail.message
    if (Array.isArray(detail)) message = detail.map((item) => item.msg).join('. ')
    if (response.status === 403) message = 'Проверьте настройку токена API на сервере фронтенда.'
    throw new ApiError(response.status, message)
  }
  return response
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await requestResponse(path, init)
  return response.json() as Promise<T>
}

export const api = {
  applications: (offset = 0, signal?: AbortSignal) => request<ApplicationSummary[]>(`/projects?offset=${offset}&limit=100`, { signal }),
  automaticStart: (project: string, sourceIds: string[]) => request<AutomaticApplication>(`/projects/${project}/automatic-applications`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ source_ids: sourceIds }),
  }),
  automatic: (project: string, id: string, signal?: AbortSignal) => request<AutomaticApplication>(`/projects/${project}/automatic-applications/${id}`, { signal }),
  automaticRetry: (project: string, id: string) => request<AutomaticApplication>(`/projects/${project}/automatic-applications/${id}/retry`, { method: 'POST' }),
  startRun: (projectId: string, sourceIds: string[]) => request<Run>(`/projects/${projectId}/runs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_ids: sourceIds }),
  }),
  run: (runId: string, signal?: AbortSignal) => request<Run>(`/runs/${runId}`, { signal }),
  prepare: (runId: string, signal?: AbortSignal) =>
    request<Run>(`/runs/${runId}/prepare`, { method: 'POST', signal }),
  createProject: () => request<Project>('/projects', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: 'PatentFlow', config: {} }),
  }),
  project: (projectId: string, signal?: AbortSignal) => request<Project>(`/projects/${projectId}`, { signal }),
  updateProject: (projectId: string, body: { expected_config_hash: string; name: string; knowledge_enabled: boolean }) =>
    request<Project>(`/projects/${projectId}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  runs: (projectId: string, stage: string, offset = 0, signal?: AbortSignal) =>
    request<Run[]>(`/projects/${projectId}/runs?stage=${encodeURIComponent(stage)}&offset=${offset}&limit=100`, { signal }),
  files: (projectId: string, includeArchived = false) => request<SourceFile[]>(`/projects/${projectId}/files${includeArchived ? '?include_archived=true' : ''}`),
  archive: (projectId: string, sourceId: string, restore = false) =>
    request<SourceFile>(`/projects/${projectId}/files/${sourceId}${restore ? '/restore' : ''}`, { method: restore ? 'POST' : 'DELETE' }),
  upload: (projectId: string, file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<SourceFile>(`/projects/${projectId}/files`, { method: 'POST', body })
  },
}
