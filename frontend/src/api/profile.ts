export function reviewerName(): string {
  try { return localStorage.getItem('patentflow.reviewer') ?? '' } catch { return '' }
}
export function saveReviewer(name: string) {
  const value = name.trim()
  if (!value || value.length > 200) throw new Error('Укажите имя проверяющего длиной до 200 символов.')
  localStorage.setItem('patentflow.reviewer', value)
}
