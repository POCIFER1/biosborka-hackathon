import { FlaskConical, Hexagon, Scale } from 'lucide-react'
import type { Role } from '../types/project'

type Props = { role: Role; onRoleChange: (role: Role) => void; onHome: () => void }

export default function AppHeader({ role, onRoleChange, onHome }: Props) {
  return (
    <header className="app-header">
      <button type="button" className="brand" onClick={onHome} aria-label="PatentFlow — обзор">
        <Hexagon aria-hidden="true" /> <span>PatentFlow</span>
      </button>
      <div className="role-switch" role="group" aria-label="Рабочее пространство">
        <button type="button" aria-pressed={role === 'chemist'} onClick={() => onRoleChange('chemist')}>
          <FlaskConical aria-hidden="true" /> Химик
        </button>
        <button type="button" aria-pressed={role === 'patent'} onClick={() => onRoleChange('patent')}>
          <Scale aria-hidden="true" /> Патентный поверенный
        </button>
      </div>
      <span className="demo-label">Демо · Проект 01</span>
    </header>
  )
}
