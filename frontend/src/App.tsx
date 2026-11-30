import { useRef, useState, type Dispatch, type SetStateAction, type ReactNode } from 'react'
import {
  ArrowRight,
  CheckCircle2,
  FileText,
  FolderOpen,
  ListChecks,
  PenSquare,
  Play,
  Upload,
  Trash2,
  Plus,
  History,
  Scale,
  Hexagon,
} from 'lucide-react'
import AppHeader from './components/AppHeader'
import Sidebar, { pageTitle } from './components/Sidebar'
import HeroPattern from './components/HeroPattern'
import { changeHistory, demoIssues, roleContent } from './data/demo'
import type { Page, Role } from './types/project'
import './App.css'

const allowedExtensions = new Set(['sdf', 'csv', 'xlsx', 'xls', 'docx', 'pdf', 'txt'])
const acceptFiles = '.sdf,.csv,.xlsx,.xls,.docx,.pdf,.txt'

function fileKey(file: File) {
  return `${file.name}_${file.size}_${file.lastModified}`
}

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} Б`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} КБ`
  return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`
}

export default function App() {
  const [role, setRole] = useState<Role>('chemist')
  const [page, setPage] = useState<Page>('overview')
  const [reviewed, setReviewed] = useState<string[]>([])
  const [files, setFiles] = useState<File[]>([])

  const content = roleContent[role]
  const issues = demoIssues.filter((issue) => issue.role === role)
  const openIssues = issues.filter((issue) => !reviewed.includes(issue.id))
  const progress = issues.length ? Math.round(((issues.length - openIssues.length) / issues.length) * 100) : 0

  function switchRole(next: Role) {
    setRole(next)
    setPage('overview')
  }

  function toggleIssue(id: string) {
    setReviewed((previous) =>
      previous.includes(id) ? previous.filter((item) => item !== id) : [...previous, id],
    )
  }

  function openPrimaryAction() {
    if (role === 'chemist') {
      setPage('materials')
      return
    }
    setPage('issues')
  }

  function openSecondaryAction() {
    if (role === 'chemist') {
      setPage('editor')
      return
    }
    setPage('draft')
  }

  return (
    <div className="patent-app" data-role={role}>
      <AppHeader role={role} onRoleChange={switchRole} onHome={() => setPage('overview')} />

      <div className="workspace">
        <Sidebar role={role} page={page} count={openIssues.length} onNavigate={setPage} />

        <main className="main-content">
          {page === 'overview' ? (
            <OverviewScreen
              role={role}
              content={content}
              files={files}
              openIssues={openIssues.length}
              progress={progress}
              onPrimaryAction={openPrimaryAction}
              onSecondaryAction={openSecondaryAction}
              onOpenIssues={() => setPage('issues')}
              onOpenMaterials={() => setPage(role === 'chemist' ? 'materials' : 'draft')}
            />
          ) : (
            <section className="subpage">
              <button type="button" className="back-link" onClick={() => setPage('overview')}>
                ← К обзору
              </button>
              <h1 className="subpage-title">{pageTitle(role, page)}</h1>

              {page === 'materials' && <MaterialsUpload files={files} setFiles={setFiles} />}
              {page === 'issues' && (
                <IssuesPage role={role} reviewed={reviewed} onToggleIssue={toggleIssue} />
              )}
              {page === 'history' && <HistoryPage />}
              {page === 'editor' && (
                <PlaceholderPage
                  icon={<PenSquare aria-hidden="true" />}
                  title="Редактор заявки"
                  description="Здесь можно разместить рабочий редактор текста заявки, быстрые правки и комментарии по структуре документа."
                />
              )}
              {page === 'markush' && (
                <PlaceholderPage
                  icon={<Hexagon aria-hidden="true" />}
                  title="Формулы Маркуша"
                  description="Раздел для просмотра и проверки формул Маркуша, описания заместителей и связанных замечаний ИИ."
                />
              )}
              {page === 'draft' && (
                <PlaceholderPage
                  icon={<FileText aria-hidden="true" />}
                  title="Черновик заявки"
                  description="Здесь можно показать структуру заявки, основные разделы и переход к полному редактору документа."
                />
              )}
              {page === 'claims' && (
                <PlaceholderPage
                  icon={<Scale aria-hidden="true" />}
                  title="Притязания"
                  description="Раздел для проверки объема правовой охраны, формулировок независимых и зависимых притязаний."
                />
              )}
            </section>
          )}

        </main>
      </div>
    </div>
  )
}

type OverviewProps = {
  role: Role
  content: {
    heading: string
    description: string
    primaryAction: string
    secondaryAction: string
  }
  files: File[]
  openIssues: number
  progress: number
  onPrimaryAction: () => void
  onSecondaryAction: () => void
  onOpenIssues: () => void
  onOpenMaterials: () => void
}

function OverviewScreen({
  role,
  content,
  files,
  openIssues,
  progress,
  onPrimaryAction,
  onSecondaryAction,
  onOpenIssues,
  onOpenMaterials,
}: OverviewProps) {
  const progressTotal = role === 'chemist' ? 3 : 2

  return (
    <section className="overview-screen">
      <div className="breadcrumbs">‹ Проект 01</div>

      <section className="hero-card">
        <HeroPattern role={role} />

        <div className="hero-copy">
          <h1>{content.heading}</h1>
          <p>{content.description}</p>

          <div className="hero-actions">
            <button type="button" className="primary-button" onClick={onPrimaryAction}>
              {role === 'chemist' ? <Upload aria-hidden="true" /> : <ListChecks aria-hidden="true" />}
              {content.primaryAction}
            </button>
            <button type="button" className="secondary-button" onClick={onSecondaryAction}>
              {role === 'chemist' ? <Play aria-hidden="true" /> : <FileText aria-hidden="true" />}
              {content.secondaryAction}
            </button>
          </div>
        </div>
      </section>

      <div className="dashboard-grid">
        <article className="stat-card">
          <div className="stat-card__header">
            <span className="stat-icon"><ListChecks aria-hidden="true" /></span>
            <h2>Мои задачи</h2>
          </div>
          <strong className="metric">{openIssues}</strong>
          <p>Требуют внимания</p>
          <button type="button" className="text-button" onClick={onOpenIssues}>
            Открыть задачи <ArrowRight aria-hidden="true" />
          </button>
        </article>

        <article className="stat-card">
          <div className="stat-card__header">
            <span className="stat-icon">
              {role === 'chemist' ? <FolderOpen aria-hidden="true" /> : <FileText aria-hidden="true" />}
            </span>
            <h2>{role === 'chemist' ? 'Исходные материалы' : 'Черновик заявки'}</h2>
          </div>
          <strong className="metric">{role === 'chemist' ? `${files.length} файлов` : '—'}</strong>
          <p>{role === 'chemist' ? 'Загружено в проект' : 'Генерация пока не подключена'}</p>
          <button type="button" className="text-button" onClick={onOpenMaterials}>
            {role === 'chemist' ? 'К материалам' : 'Открыть'} <ArrowRight aria-hidden="true" />
          </button>
        </article>

        <article className="stat-card">
          <div className="stat-card__header">
            <span className="stat-icon"><CheckCircle2 aria-hidden="true" /></span>
            <h2>Прогресс проверки</h2>
          </div>
          <strong className="metric">{progress}%</strong>
          <progress value={progress} max={100} aria-label="Прогресс проверки" />
          <p>Выполнено {Math.round((progress / 100) * progressTotal)} из {progressTotal} задач</p>
        </article>
      </div>
    </section>
  )
}

function MaterialsUpload({
  files,
  setFiles,
}: {
  files: File[]
  setFiles: Dispatch<SetStateAction<File[]>>
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [message, setMessage] = useState('')

  function addFiles(incoming: File[]) {
    const valid = incoming.filter((file) =>
      allowedExtensions.has(file.name.split('.').pop()?.toLowerCase() ?? ''),
    )
    const invalid = incoming.filter((file) => !valid.includes(file))

    setFiles((previous) => {
      const used = new Set(previous.map(fileKey))
      const additions = valid.filter((file) => {
        const key = fileKey(file)
        if (used.has(key)) return false
        used.add(key)
        return true
      })
      return [...previous, ...additions]
    })

    if (invalid.length) {
      setMessage(`Не добавлено: ${invalid.map((file) => file.name).join(', ')}`)
    } else {
      setMessage('')
    }
  }

  return (
    <div className="content-stack">
      <section className="panel upload-panel">
        <h2>Загрузка материалов</h2>
        <p className="muted">
          Добавьте структуры соединений, таблицы результатов и сопроводительные документы.
        </p>
        <div className="upload-box">
          <div className="upload-box__icon">
            <Upload aria-hidden="true" />
          </div>
          <h3>Перетащите документы сюда</h3>
          <p>Или выберите файлы вручную</p>
          <button type="button" className="primary-button" onClick={() => inputRef.current?.click()}>
            <Plus aria-hidden="true" />
            Выбрать файлы
          </button>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept={acceptFiles}
            hidden
            onChange={(event) => {
              addFiles(Array.from(event.target.files ?? []))
              event.target.value = ''
            }}
          />
          <small>SDF · CSV · XLSX · XLS · DOCX · PDF · TXT</small>
        </div>
        {message && <p className="upload-message">{message}</p>}
      </section>

      <section className="panel file-list-panel">
        <h2>Выбранные документы</h2>
        {!files.length ? (
          <p className="muted">Пока нет загруженных файлов.</p>
        ) : (
          <div className="file-list">
            {files.map((file) => (
              <div className="file-row" key={fileKey(file)}>
                <div>
                  <strong>{file.name}</strong>
                  <small>
                    {file.name.split('.').pop()?.toUpperCase()} · {formatSize(file.size)}
                  </small>
                </div>
                <button
                  type="button"
                  className="ghost-icon-button"
                  onClick={() => setFiles((previous) => previous.filter((item) => fileKey(item) !== fileKey(file)))}
                  aria-label={`Удалить ${file.name}`}
                >
                  <Trash2 aria-hidden="true" />
                </button>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}

function IssuesPage({
  role,
  reviewed,
  onToggleIssue,
}: {
  role: Role
  reviewed: string[]
  onToggleIssue: (id: string) => void
}) {
  const items = demoIssues.filter((issue) => issue.role === role)

  return (
    <section className="content-stack">
      <p className="muted">
        Здесь отображаются замечания ИИ, которые нужно проверить и обработать в рамках текущей роли.
      </p>

      <div className="issue-list">
        {items.map((issue) => {
          const done = reviewed.includes(issue.id)
          return (
            <article className="panel issue-card" key={issue.id}>
              <div>
                <span className={`priority priority--${issue.priority}`}>
                  {issue.priority === 'high' ? 'Высокий приоритет' : 'Средний приоритет'}
                </span>
                <h2>{issue.title}</h2>
                <p>{issue.source}</p>
              </div>
              <button
                type="button"
                className="secondary-button"
                aria-pressed={done}
                onClick={() => onToggleIssue(issue.id)}
              >
                {done ? 'Вернуть в список' : 'Отметить выполненной'}
              </button>
            </article>
          )
        })}
      </div>
    </section>
  )
}

function HistoryPage() {
  return (
    <section className="content-stack">
      <p className="muted">История правок и действий по проекту. Здесь можно показывать версии и изменения после повторного анализа ИИ.</p>
      <div className="history-list">
        {changeHistory.map((item) => (
          <article className="panel history-card" key={item.id}>
            <div className="history-card__icon">
              <History aria-hidden="true" />
            </div>
            <div className="history-card__body">
              <div className="history-card__meta">
                <strong>{item.title}</strong>
                <span>{item.date}</span>
              </div>
              <p>
                <b>{item.author}:</b> {item.description}
              </p>
            </div>
          </article>
        ))}
      </div>
    </section>
  )
}

function PlaceholderPage({
  icon,
  title,
  description,
}: {
  icon: ReactNode
  title: string
  description: string
}) {
  return (
    <article className="panel placeholder-panel">
      <div className="placeholder-icon">{icon}</div>
      <h2>{title}</h2>
      <p>{description}</p>
    </article>
  )
}
