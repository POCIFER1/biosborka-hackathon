export type Role = 'chemist' | 'patent'

export type Page =
  | 'overview'
  | 'materials'
  | 'editor'
  | 'issues'
  | 'markush'
  | 'history'
  | 'draft'
  | 'claims'

export type Issue = {
  id: string
  role: Role
  title: string
  source: string
  priority: 'high' | 'medium'
}

export type ChangeLogItem = {
  id: string
  title: string
  author: string
  date: string
  description: string
}
