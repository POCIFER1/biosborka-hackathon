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

type Project = { id: string; name: string; status: string; config: Record<string, unknown> }

export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, init)
  } catch {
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
  return response.json() as Promise<T>
}

export const api = {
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
