import { useEffect, useRef, useState } from 'react'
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
      if (projectId.current) {
        const sources = await api.files(projectId.current)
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
          }
          const source = await api.upload(projectId.current, file)
          setFiles((previous) => {
            const others = previous.filter((item) => item.id !== source.id)
            return [...others, source].sort((a, b) =>
              a.original_name.localeCompare(b.original_name) || a.version - b.version)
          })
          messages.push(`${file.name}: сохранён, версия ${source.version}.`)
        } catch (error) {
          messages.push(`${file.name}: ${error instanceof Error ? error.message : 'загрузка не удалась.'}`)
        }
      }
      setMessage(messages.join('\n'))
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Не удалось сохранить проект в браузере.')
    } finally {
      locked.current = false
      setBusy(false)
    }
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

  return {
    files, busy, message, loadError, selectionError, refresh, upload,
    selectedFiles: selectionError ? [] : selectedMaterials(files, excludedNames),
    selectAll: () => updateSelection([]),
    clearSelection: () => updateSelection([...new Set(files.map((file) => file.original_name))]),
    toggleSelection: (file: SourceFile, included: boolean) => updateSelection(
      included ? excludedNames.filter((name) => name !== file.original_name) :
        [...new Set([...excludedNames, file.original_name])],
    ),
  }
}
