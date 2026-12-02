import { useEffect, useMemo, useRef, useState } from 'react'
import { readMaterialSelection, saveMaterialSelection, selectedMaterials } from '../api/materialSelection'
import { api, type SourceFile } from '../api/client'

const projectKey = 'patentflow.projectId'
const allowedExtensions = new Set(['sdf', 'csv', 'xlsx', 'docx', 'pdf', 'txt'])

export function useMaterials() {
  const [files, setFiles] = useState<SourceFile[]>([])
  const [excludedNames, setExcludedNames] = useState<string[]>([])
  const [selectionError, setSelectionError] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [loadError, setLoadError] = useState(false)
  const [activeProjectId, setActiveProjectId] = useState<string>()
  const [automaticDraftId, setAutomaticDraftId] = useState<string>()
  const projectId = useRef<string | null>(null)
  const locked = useRef(false)

  async function refresh() {
    if (locked.current) return
    locked.current = true
    setBusy(true)
    setMessage('')
    setLoadError(false)
    try {
      projectId.current = localStorage.getItem(projectKey)
      setActiveProjectId(projectId.current ?? undefined)
      if (projectId.current) {
        const sources = await api.files(projectId.current, true)
        setFiles(sources)
        try {
          setExcludedNames(readMaterialSelection(projectId.current))
          setSelectionError(false)
        } catch (error) {
          setSelectionError(true)
          setMessage(error instanceof Error ? error.message : 'Не удалось восстановить выбор материалов.')
        }
      }
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Не удалось получить материалы.')
      setLoadError(true)
    } finally {
      locked.current = false
      setBusy(false)
    }
  }

  useEffect(() => { void refresh() }, [])

  async function upload(incoming: File[]) {
    if (locked.current || loadError || !incoming.length) return
    locked.current = true
    setBusy(true)
    setMessage('')
    const messages: string[] = []
    const uploadedNames: string[] = []
    try {
      // Check persistence before creating a project so uploads can be restored.
      projectId.current = localStorage.getItem(projectKey)
      for (const file of incoming) {
        const extension = file.name.split('.').pop()?.toLowerCase() ?? ''
        if (!allowedExtensions.has(extension)) {
          messages.push(`${file.name}: ${extension === 'xls' ? 'преобразуйте XLS в XLSX.' : 'формат не поддерживается.'}`)
          continue
        }
        try {
          if (!projectId.current) {
            const project = await api.createProject()
            localStorage.setItem(projectKey, project.id)
            projectId.current = project.id
            setActiveProjectId(project.id)
          }
          const source = await api.upload(projectId.current, file)
          setFiles((previous) => {
            const others = previous.filter((item) => item.id !== source.id)
            return [...others, source].sort((a, b) =>
              a.original_name.localeCompare(b.original_name) || a.version - b.version)
          })
          messages.push(`${file.name}: сохранён, версия ${source.version}.`)
          uploadedNames.push(source.original_name)
        } catch (error) {
          messages.push(`${file.name}: ${error instanceof Error ? error.message : 'загрузка не удалась.'}`)
        }
      }
      if (projectId.current && uploadedNames.length) {
        const sources = await api.files(projectId.current, true)
        const excluded = readMaterialSelection(projectId.current).filter((name) => !uploadedNames.includes(name))
        saveMaterialSelection(projectId.current, excluded)
        setFiles(sources); setExcludedNames(excluded); setSelectionError(false)
        messages.push('Документы загружены. Нажмите «Сформировать документ».')
      }
      setMessage(messages.join('\n'))
    } catch (error) {
      setMessage(`${messages.join('\n')}\n${error instanceof Error ? error.message : 'Не удалось автоматически создать черновик. Повторите запуск.'}`)
    } finally {
      locked.current = false
      setBusy(false)
    }
  }

  async function generateDocument() {
    if (locked.current || !projectId.current || selectionError || loadError) return
    locked.current = true; setBusy(true); setMessage('Формирование документа…')
    try {
      const selected = selectedMaterials(files.filter((file) => !file.archived), excludedNames)
      if (!selected.length) throw new Error('Выберите документы для формирования заявки.')
      const application = await api.automaticStart(projectId.current, selected.map((file) => file.id))
      localStorage.setItem(`patentflow.automatic.${projectId.current}`, application.id)
      localStorage.setItem(`patentflow.drafts.${projectId.current}`, JSON.stringify({ selected: application.id }))
      setAutomaticDraftId(application.id)
      window.dispatchEvent(new Event('patentflow:draft-selected'))
      window.dispatchEvent(new Event('patentflow:automatic-updated'))
      setMessage(application.document_ready ? 'Заявка готова. Замечания доступны в задачах.' : 'Обработка запущена. Готовая заявка появится после завершения всех этапов.')
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось сформировать документ.') }
    finally { locked.current = false; setBusy(false) }
  }

  function updateSelection(next: string[]) {
    if (locked.current || !projectId.current) return
    try {
      saveMaterialSelection(projectId.current, next)
      setExcludedNames(next)
      setSelectionError(false)
      setMessage('')
    } catch (error) {
      setSelectionError(true)
      setMessage(error instanceof Error ? error.message : 'Не удалось сохранить выбор материалов.')
    }
  }

  async function archive(file: SourceFile, restore = false) {
    if (locked.current || !projectId.current) return
    locked.current = true; setBusy(true)
    try {
      const source = await api.archive(projectId.current, file.id, restore)
      setFiles((items) => items.map((item) => item.id === source.id ? source : item))
      setMessage(restore ? 'Версия документа восстановлена.' : 'Версия документа удалена из материалов. Её можно восстановить ниже. Источники прошлых запусков сохранены.')
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Не удалось изменить документ.') }
    finally { locked.current = false; setBusy(false) }
  }
  const active = useMemo(() => files.filter((file) => !file.archived), [files])
  const selectedFiles = useMemo(() => selectionError ? [] : selectedMaterials(active, excludedNames), [selectionError, active, excludedNames])

  return {
    files: active, archivedFiles: files.filter((file) => file.archived), projectId: activeProjectId,
    automaticDraftId,
    busy, message, loadError, selectionError, refresh, upload, archive, generateDocument,
    selectedFiles,
    selectAll: () => updateSelection([]),
    clearSelection: () => updateSelection([...new Set(files.map((file) => file.original_name))]),
    toggleSelection: (file: SourceFile, included: boolean) => updateSelection(
      included ? excludedNames.filter((name) => name !== file.original_name) :
        [...new Set([...excludedNames, file.original_name])],
    ),
  }
}
