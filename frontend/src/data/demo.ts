import type { ChangeLogItem, Issue, Role } from '../types/project'

export const demoIssues: Issue[] = [
  { id: 'C-01', role: 'chemist', title: 'Несовпадение обозначений', source: 'Таблица результатов · C-08', priority: 'high' },
  { id: 'C-02', role: 'chemist', title: 'Отсутствуют данные исследования', source: 'Соединение C-12', priority: 'medium' },
  { id: 'C-03', role: 'chemist', title: 'Проверить описание заместителей', source: 'Формула Маркуша · блок R2', priority: 'medium' },
  { id: 'P-01', role: 'patent', title: 'Проверить объем притязаний', source: 'Claims · пункт 1', priority: 'high' },
  { id: 'P-02', role: 'patent', title: 'Уточнить терминологию', source: 'Detailed Description', priority: 'medium' },
]

export const roleContent: Record<Role, {
  heading: string
  description: string
  primaryAction: string
  secondaryAction: string
}> = {
  chemist: {
    heading: 'Химическая валидация',
    description: 'Загрузите научные материалы, выполните анализ и подготовьте данные для патентной заявки.',
    primaryAction: 'Загрузить документы',
    secondaryAction: 'Начать анализ',
  },
  patent: {
    heading: 'Патентная заявка',
    description: 'Проверьте притязания, согласованность черновика и подготовьте материалы к подаче.',
    primaryAction: 'Открыть задачи',
    secondaryAction: 'Открыть черновик',
  },
}

export const changeHistory: ChangeLogItem[] = [
  {
    id: 'H-01',
    title: 'Обновлены экспериментальные результаты',
    author: 'Химик',
    date: 'Сегодня · 12:40',
    description: 'Добавлены данные по соединению C-12 и обновлены обозначения в таблице результатов.',
  },
  {
    id: 'H-02',
    title: 'Скорректирован черновик заявки',
    author: 'Патентный поверенный',
    date: 'Сегодня · 11:15',
    description: 'Уточнены формулировки в разделе DESCRIPTION и подготовлены замечания по притязаниям.',
  },
  {
    id: 'H-03',
    title: 'Повторный запуск проверки ИИ',
    author: 'Система',
    date: 'Вчера · 18:05',
    description: 'Черновик заявки повторно отправлен на автоматический анализ после внесения правок.',
  },
]
