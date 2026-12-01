import { useRef, useState, type ReactNode } from 'react'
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
} from 'lucide-react'
import AppHeader from './components/AppHeader'
import Sidebar, { pageTitle } from './components/Sidebar'
import HeroPattern from './components/HeroPattern'
import { changeHistory, roleContent } from './data/demo'
import type { Page, Role } from './types/project'
import MarkushWorkspace from './components/MarkushWorkspace'
import ExpertTasks from './components/ExpertTasks'
import { useExpertTasks } from './hooks/useExpertTasks'
import { usePreparation } from './hooks/usePreparation'
import { useMaterials } from './hooks/useMaterials'
import type { SourceFile } from './api/client'
import './App.css'

const acceptFiles = '.sdf,.csv,.xlsx,.docx,.pdf,.txt'

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} Б`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} КБ`
  return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`
}

export default function App() {
  const [role, setRole] = useState<Role>('chemist')
  const [page, setPage] = useState<Page>('overview')
  const materials = useMaterials()
  const { files } = materials
  const preparation = usePreparation()

  const content = roleContent[role]
  const tasks = useExpertTasks(preparation.context, preparation.status)
  const openIssues = role === 'chemist' ? tasks.count : 0
  const progress = role === 'chemist' ? tasks.progress : 0

  function switchRole(next: Role) {
    setRole(next)
    setPage('overview')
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
      if (preparation.status === 'ready') {
        setPage('markush')
        return
      }
      void preparation.start(files)
      return
    }
    setPage('draft')
  }

  return (
    <div className="patent-app" data-role={role}>
      <AppHeader role={role} onRoleChange={switchRole} onHome={() => setPage('overview')} />

      <div className="workspace">
        <Sidebar role={role} page={page} count={openIssues} onNavigate={setPage} />

        <main className="main-content">
          {page === 'overview' ? (
            <OverviewScreen
              role={role}
              content={content}
              files={files}
              openIssues={openIssues}
              progress={progress}
              preparation={preparation}
              materialsBusy={materials.busy || materials.loadError}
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

              {page === 'materials' && <MaterialsUpload materials={materials} />}
              {page === 'issues' && (
                <ExpertTasks role={role} tasks={tasks} preparation={preparation} />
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
                preparation.status === 'ready' && preparation.context?.phase === 'match' ? (
                  <MarkushWorkspace
                    key={preparation.context.runId}
                    projectId={preparation.context.projectId}
                    matchRunId={preparation.context.runId}
                  />
                ) : (
                  <article className="panel">
                    <h2>Подготовьте материалы</h2>
                    <p>{preparation.message || 'Загрузите материалы и запустите их обработку на странице обзора.'}</p>
                    <button type="button" className="secondary-button" onClick={() => setPage('issues')}>Открыть задачи</button>
                  </article>
                )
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
  files: SourceFile[]
  preparation: ReturnType<typeof usePreparation>
  materialsBusy: boolean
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
  preparation,
  materialsBusy,
  openIssues,
  progress,
  onPrimaryAction,
  onSecondaryAction,
  onOpenIssues,
  onOpenMaterials,
}: OverviewProps) {
  const progressTotal = role === 'chemist' ? 4 : 2
  const displayedProgress = role === 'chemist' ? preparation.completed * 25 : progress
  const progressCount = role === 'chemist' ? preparation.completed : Math.round(progress / 100 * progressTotal)

  return (
    <section className="overview-screen">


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
            <button
              type="button"
              className="secondary-button"
              disabled={role === 'chemist' && (preparation.busy || materialsBusy || !files.length)}
              onClick={onSecondaryAction}
            >
              {role === 'chemist' ? <Play aria-hidden="true" /> : <FileText aria-hidden="true" />}
              {role === 'chemist' && preparation.busy ? 'Обработка…' : role === 'chemist' && preparation.status === 'ready' ? 'К химическому анализу' : content.secondaryAction}
            </button>
          </div>
          {role === 'chemist' && preparation.message && (
            <p role="status">{preparation.message}</p>
          )}
          {role === 'chemist' && preparation.canReconnect && (
            <button type="button" className="text-button" onClick={preparation.reconnect}>
              Продолжить отслеживание
            </button>
          )}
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
            <h2>{role === 'chemist' ? 'Подготовка материалов' : 'Прогресс проверки'}</h2>
          </div>
          <strong className="metric">{displayedProgress}%</strong>
          <progress value={displayedProgress} max={100} aria-label="Прогресс проверки" />
          <p>Выполнено {progressCount} из {progressTotal} {role === 'chemist' ? 'этапов' : 'задач'}</p>
        </article>
      </div>
    </section>
  )
}

function MaterialsUpload({ materials }: { materials: ReturnType<typeof useMaterials> }) {
  const inputRef = useRef<HTMLInputElement>(null)
  const { files, busy, message, loadError, upload, refresh } = materials

  return (
    <div className="content-stack">
      <section className="panel upload-panel">
        <h2>Загрузка материалов</h2>
        <p className="muted">
          Добавьте структуры соединений, таблицы результатов и сопроводительные документы.
        </p>
        <div
          className="upload-box"
          aria-busy={busy}
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => {
            event.preventDefault()
            void upload(Array.from(event.dataTransfer.files))
          }}
        >
          <div className="upload-box__icon">
            <Upload aria-hidden="true" />
          </div>
          <h3>Перетащите документы сюда</h3>
          <p>Или выберите файлы вручную</p>
          <button type="button" className="primary-button" disabled={busy || loadError} onClick={() => inputRef.current?.click()}>
            <Plus aria-hidden="true" />
            {busy ? 'Загрузка…' : 'Выбрать файлы'}
          </button>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept={acceptFiles}
            hidden
            onChange={(event) => {
              void upload(Array.from(event.target.files ?? []))
              event.target.value = ''
            }}
          />
          <small>SDF · CSV · XLSX · DOCX · PDF · TXT</small>
        </div>
        {message && <p className="upload-message" role="status" style={{ whiteSpace: 'pre-line' }}>{message}</p>}
        {loadError && <button type="button" className="secondary-button" disabled={busy} onClick={() => void refresh()}>Повторить подключение</button>}
      </section>

      <section className="panel file-list-panel">
        <h2>Загруженные документы</h2>
        {!files.length ? (
          <p className="muted">{busy ? 'Загрузка списка материалов…' : loadError ? 'Список материалов недоступен.' : 'Пока нет загруженных файлов.'}</p>
        ) : (
          <div className="file-list">
            {files.map((file) => (
              <div className="file-row" key={file.id}>
                <div>
                  <strong>{file.original_name}</strong>
                  <small>
                    {file.original_name.split('.').pop()?.toUpperCase()} · {formatSize(file.size)} · Версия {file.version}
                  </small>
                </div>
                <button
                  type="button"
                  className="ghost-icon-button"
                  disabled
                  title="Удаление загруженных оригиналов пока недоступно"
                  aria-label={`Удалить ${file.original_name}`}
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
