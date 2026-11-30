import {
  FileText,
  FolderOpen,
  Hexagon,
  History,
  House,
  ListChecks,
  PenSquare,
  Scale,
} from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import type { Page, Role } from '../types/project'

type NavItem = { id: Page; label: string; icon: LucideIcon }

const commonOverview: NavItem = { id: 'overview', label: 'Обзор', icon: House }
const commonHistory: NavItem = { id: 'history', label: 'История изменений', icon: History }

const navigation: Record<Role, NavItem[]> = {
  chemist: [
    commonOverview,
    { id: 'materials', label: 'Материалы', icon: FolderOpen },
    { id: 'editor', label: 'Редактор заявки', icon: PenSquare },
    { id: 'issues', label: 'Мои задачи', icon: ListChecks },
    { id: 'markush', label: 'Формулы Маркуша', icon: Hexagon },
    commonHistory,
  ],
  patent: [
    commonOverview,
    { id: 'draft', label: 'Черновик заявки', icon: FileText },
    { id: 'claims', label: 'Притязания', icon: Scale },
    { id: 'issues', label: 'Мои задачи', icon: ListChecks },
    commonHistory,
  ],
}

export function pageTitle(role: Role, page: Page) {
  return navigation[role].find((item) => item.id === page)?.label ?? 'Обзор'
}

export default function Sidebar({
  role,
  page,
  count,
  onNavigate,
}: {
  role: Role
  page: Page
  count: number
  onNavigate: (page: Page) => void
}) {
  return (
    <aside className="sidebar">
      <nav aria-label="Разделы проекта">
        {navigation[role].map(({ id, label, icon: Icon }) => (
          <button
            type="button"
            key={id}
            aria-current={page === id ? 'page' : undefined}
            onClick={() => onNavigate(id)}
          >
            <Icon aria-hidden="true" />
            <span>{label}</span>
            {id === 'issues' && count > 0 && <small>{count}</small>}
          </button>
        ))}
      </nav>
    </aside>
  )
}
