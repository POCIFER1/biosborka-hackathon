import { Bell, FlaskConical, Scale, UserCircle2 } from 'lucide-react'
import type { Role } from '../types/project'

type Props = {
  role: Role
  onRoleChange: (role: Role) => void
  onHome: () => void
  onNotifications: () => void
  onProfile: () => void
}

export default function AppHeader({ role, onRoleChange, onHome, onNotifications, onProfile }: Props) {
  return (
    <header className="app-header">
      <div className="header-left">
        <button type="button" className="brand" onClick={onHome} aria-label="PatentFlow — обзор">
          <span className="brand-mark" aria-hidden="true" />
          <span>PatentFlow</span>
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
        <button type="button" className="icon-button" aria-label="Уведомления" onClick={onNotifications}>
          <Bell aria-hidden="true" />
        </button>
        <button type="button" className="avatar-button" aria-label="Профиль" onClick={onProfile}>
          <UserCircle2 aria-hidden="true" />
        </button>
      </div>
    </header>
  )
}
