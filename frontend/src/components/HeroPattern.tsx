import type { Role } from '../types/project'

export default function HeroPattern({ role }: { role: Role }) {
  return (
    <div className={`hero-pattern hero-pattern--${role}`} aria-hidden="true">
      <span className="pattern pattern-a" />
      <span className="pattern pattern-b" />
      <span className="pattern pattern-c" />
    </div>
  )
}
