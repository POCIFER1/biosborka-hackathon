import { request, requestResponse, type Run } from './client'
import { documentMediaTypes, type DocumentFormat } from './documentFormats'

export type ExportSettings = {
  expected_version: number
  purpose: 'STRUCTURAL_DRAFT' | 'FILING_REVIEW'
  jurisdiction: 'PCT' | 'EPO' | 'US'
}
export type ExportReport = {
  validation_id: string
  job_status: Run['status']
  error: Run['error']
  report: {
    status: 'PASSED' | 'BLOCKED'
    draft_id: string
    draft_version: number
    purpose?: ExportSettings['purpose']
    jurisdiction?: ExportSettings['jurisdiction']
    issues: { code: string; remediation?: string; [key: string]: unknown }[]
    [key: string]: unknown
  } | null
  acceptance: {
    reviewer_id: string
    rationale: string
    created_at: string
    docx_sha256: string
  } | null
}
const path = (project: string, draft: string) => `/projects/${project}/drafts/${draft}/exports`
const post = (body: unknown) => ({
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})
export const exportsApi = {
  create: (project: string, draft: string, settings: ExportSettings) =>
    request<Run>(path(project, draft), post(settings)),
  report: (project: string, draft: string, validation: string, signal?: AbortSignal) =>
    request<ExportReport>(path(project, draft) + '/' + validation, { signal }),
  accept: (project: string, draft: string, validation: string, body: { reviewer_id: string; rationale: string }) =>
    request<ExportReport>(path(project, draft) + `/${validation}/acceptance`, post(body)),
  document: async (project: string, draft: string, validation: string, format: DocumentFormat = 'docx') => {
    const response = await requestResponse(path(project, draft) + `/${validation}/document?format=${format}`)
    const type = response.headers.get('content-type')?.split(';')[0]
    if (type !== documentMediaTypes[format]) {
      throw new Error('Сервер вернул файл неожиданного формата.')
    }
    const blob = await response.blob()
    if (!blob.size) throw new Error('Сервер вернул пустой документ.')
    return blob
  },
}

export function canAcceptExport(value: ExportReport | null, draftId: string, version: number): boolean {
  return value?.job_status === 'SUCCEEDED' && value.report?.status === 'PASSED' &&
    value.report.draft_id === draftId && value.report.draft_version === version
}
