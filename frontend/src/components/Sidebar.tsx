import type { Page, Role } from '../types/project'
import { navigation } from '../data/navigation'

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
