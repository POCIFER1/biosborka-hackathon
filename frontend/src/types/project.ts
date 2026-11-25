export type Role = 'chemist' | 'patent'
export type Page = 'overview' | 'materials' | 'compounds' | 'issues' | 'markush' | 'data' | 'draft' | 'claims'
export type Issue = {
  id: string
  role: Role
  title: string
  source: string
  priority: 'high' | 'medium'
}
