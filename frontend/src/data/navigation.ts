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
const commonHistory: NavItem = { id: 'history', label: 'История заявок', icon: History }

export const navigation: Record<Role, NavItem[]> = {
  chemist: [
    commonOverview,
    { id: 'materials', label: 'Материалы', icon: FolderOpen },
    { id: 'draft', label: 'Черновики заявок', icon: FileText },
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
  if (page === 'materials') return 'Материалы'
  return navigation[role].find((item) => item.id === page)?.label ?? 'Обзор'
}

