import { House, FolderOpen, Network, ListChecks, Hexagon, Database, FileText, Scale } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import type { Page, Role } from '../types/project'

const common = { id: 'overview' as const, label: 'Обзор', icon: House }
const navigation: Record<Role, { id: Page; label: string; icon: LucideIcon }[]> = {
  chemist: [common, { id: 'materials', label: 'Материалы', icon: FolderOpen }, { id: 'compounds', label: 'Соединения', icon: Network }, { id: 'issues', label: 'Мои задачи', icon: ListChecks }, { id: 'markush', label: 'Формулы Маркуша', icon: Hexagon }],
  patent: [common, { id: 'data', label: 'Проверенные данные', icon: Database }, { id: 'draft', label: 'Черновик заявки', icon: FileText }, { id: 'claims', label: 'Притязания', icon: Scale }, { id: 'issues', label: 'Мои задачи', icon: ListChecks }],
}
export function pageTitle(role: Role, page: Page) {
  return navigation[role].find(item => item.id === page)?.label ?? 'Обзор'
}
export default function Sidebar({ role, page, count, onNavigate }: { role: Role; page: Page; count: number; onNavigate: (page: Page) => void }) {
  return <aside className="sidebar"><nav aria-label="Разделы проекта">
    {navigation[role].map(({ id, label, icon: Icon }) => <button type="button" key={id} aria-current={page === id ? 'page' : undefined} onClick={() => onNavigate(id)}><Icon aria-hidden="true"/><span>{label}</span>{id === 'issues' && count > 0 && <small>{count}</small>}</button>)}
  </nav></aside>
}
