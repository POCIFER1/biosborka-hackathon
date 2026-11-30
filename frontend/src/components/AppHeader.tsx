import { Bell, ChevronDown, FlaskConical, HelpCircle, Scale, UserCircle2 } from 'lucide-react'
import type { Role } from '../types/project'

type Props = {
  role: Role
  onRoleChange: (role: Role) => void
  onHome: () => void
}

export default function AppHeader({ role, onRoleChange, onHome }: Props) {
  return (
    <header className="app-header">
      <div className="header-left">
        <button type="button" className="brand" onClick={onHome} aria-label="PatentFlow — обзор">
          <span className="brand-mark" aria-hidden="true" />
          <span>PatentFlow</span>
        </button>

        <button type="button" className="project-chip">
          Проект 01
          <ChevronDown aria-hidden="true" />
        </button>
      </div>

      <div className="role-switch" role="group" aria-label="Рабочее пространство">
        <button type="button" aria-pressed={role === 'chemist'} onClick={() => onRoleChange('chemist')}>
          <FlaskConical aria-hidden="true" />
          Химик
        </button>
        <button type="button" aria-pressed={role === 'patent'} onClick={() => onRoleChange('patent')}>
          <Scale aria-hidden="true" />
          Патентный поверенный
        </button>
      </div>

      <div className="header-actions">
        <button type="button" className="icon-button" aria-label="Уведомления">
          <Bell aria-hidden="true" />
        </button>
        <button type="button" className="icon-button" aria-label="Помощь">
          <HelpCircle aria-hidden="true" />
        </button>
        <button type="button" className="avatar-button" aria-label="Профиль">
          <UserCircle2 aria-hidden="true" />
        </button>
      </div>
    </header>
  )
}
