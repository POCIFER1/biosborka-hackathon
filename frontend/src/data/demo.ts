import type { Issue, Role } from '../types/project'

// Только демонстрационные данные. Не являются результатом анализа ИИ.
export const demoIssues: Issue[] = [
  { id: 'C-01', role: 'chemist', title: 'Несовпадение обозначений', source: 'Таблица результатов · C-08', priority: 'high' },
  { id: 'C-02', role: 'chemist', title: 'Отсутствуют данные исследования', source: 'Соединение C-12', priority: 'medium' },
  { id: 'C-03', role: 'chemist', title: 'Противоречие в исходных данных', source: 'Два источника · C-18', priority: 'medium' },
  { id: 'P-01', role: 'patent', title: 'Проверить объём притязаний', source: 'Claims · пункт 1', priority: 'high' },
  { id: 'P-02', role: 'patent', title: 'Уточнить терминологию', source: 'Detailed Description', priority: 'medium' },
]

export const roleContent: Record<Role, { heading: string; description: string; action: string }> = {
  chemist: { heading: 'Химическая валидация', description: 'Проверяйте научные материалы и согласовывайте данные для патентной заявки.', action: 'Проверить данные' },
  patent: { heading: 'Патентная заявка', description: 'Работайте с проверенными данными, замечаниями и проектом патентной заявки.', action: 'Открыть задачи' },
}
