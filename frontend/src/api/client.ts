export type SourceFile = {
  id: string
  project_id: string
  original_name: string
  version: number
  size: number
  sha256: string
  media_type: string
  parse_status: string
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

type Project = { id: string; name: string; status: string; config: Record<string, unknown> }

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
  files: (projectId: string) => request<SourceFile[]>(`/projects/${projectId}/files`),
  upload: (projectId: string, file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<SourceFile>(`/projects/${projectId}/files`, { method: 'POST', body })
  },
}
