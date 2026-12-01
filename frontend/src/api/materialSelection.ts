import type { SourceFile } from './client'
import { latestSourceIds } from './preparation'

export function selectedMaterials(files: SourceFile[], excludedNames: string[]): SourceFile[] {
  const latest = new Set(latestSourceIds(files))
  const excluded = new Set(excludedNames)
  return files.filter((file) => latest.has(file.id) && !excluded.has(file.original_name))
}

export function readMaterialSelection(projectId: string): string[] {
  const raw = localStorage.getItem(`patentflow.materialSelection.${projectId}`)
  if (!raw) return []
  let value: unknown
  try { value = JSON.parse(raw) }
  catch { throw new Error('Не удалось восстановить выбор материалов. Нажмите «Выбрать все», чтобы восстановить его.') }
  if (!Array.isArray(value) || value.some((name) => typeof name !== 'string')) {
    throw new Error('Не удалось восстановить выбор материалов. Нажмите «Выбрать все», чтобы восстановить его.')
  }
  return value
}

export function saveMaterialSelection(projectId: string, excludedNames: string[]): void {
  localStorage.setItem(`patentflow.materialSelection.${projectId}`, JSON.stringify(excludedNames))
}
