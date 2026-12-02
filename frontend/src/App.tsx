import { useEffect, useRef, useState } from 'react'
import {
  ArrowRight,
  CheckCircle2,
  FileText,
  FolderOpen,
  ListChecks,
  Play,
  Upload,
  Trash2,
  Plus,
  FilePlus2,
} from 'lucide-react'
import AppHeader from './components/AppHeader'
import WorkspaceTools from './components/WorkspaceTools'
import Sidebar from './components/Sidebar'
import { pageTitle } from './data/navigation'
import HeroPattern from './components/HeroPattern'
import { roleContent } from './data/demo'
import type { Page, Role } from './types/project'
import ExtractedRecords from './components/ExtractedRecords'
import PatentTasks from './components/PatentTasks'
import { usePatentTasks } from './hooks/usePatentTasks'
import ProjectHistory from './components/ProjectHistory'
import DraftWorkspace from './components/DraftWorkspace'
import MarkushWorkspace from './components/MarkushWorkspace'
import DraftFormulaPriorities from './components/DraftFormulaPriorities'
import ExpertTasks from './components/ExpertTasks'
import { useExpertTasks } from './hooks/useExpertTasks'
import { latestSourceIds, preparationMatchesFiles } from './api/preparation'
import { usePreparation } from './hooks/usePreparation'
import { useMaterials } from './hooks/useMaterials'
import { useAutomaticApplication } from './hooks/useAutomaticApplication'
import type { AutomaticApplication, SourceFile } from './api/client'
import MaterialDocument from './components/MaterialDocument'
import DraftDownloadButton from './components/DraftDownloadButton'
import { useDrafts } from './hooks/useDrafts'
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
  const { selectedFiles } = materials
  const projectId = materials.projectId
  const [tool, setTool] = useState<'profile' | 'notifications' | null>(null)
  const preparation = usePreparation()
  const { syncAutomatic } = preparation
  const preparationCurrent = preparationMatchesFiles(preparation.context, selectedFiles)
  const automatic = useAutomaticApplication(projectId, materials.automaticDraftId)
  const automaticApplication = automatic.application
  useEffect(() => {
    if (automaticApplication && selectedFiles.length === automaticApplication.source_ids.length && selectedFiles.every((file) => automaticApplication.source_ids.includes(file.id))) {
      syncAutomatic(automaticApplication)
    }
  }, [automaticApplication, selectedFiles, syncAutomatic])

  const content = roleContent[role]
  const tasks = useExpertTasks(preparation.context, preparationCurrent || preparation.busy ? preparation.status : 'idle')
  const patentTasks = usePatentTasks(projectId, page === 'issues' || (role === 'patent' && page === 'overview'))
  const openIssues = role === 'chemist' ? tasks.count : patentTasks.tasks.length
  const progress = role === 'chemist' ? tasks.progress : patentTasks.progress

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
      if (preparation.status === 'ready' && preparationCurrent) {
        setPage('markush')
        return
      }
      void preparation.start(selectedFiles)
      return
    }
    setPage('draft')
  }

  return (
    <div className="patent-app" data-role={role}>
      <AppHeader role={role} onRoleChange={switchRole} onHome={() => setPage('overview')}
        onNotifications={() => setTool('notifications')} onProfile={() => setTool('profile')} />
      {tool && <WorkspaceTools key={`${tool}-${projectId}`} mode={tool} projectId={projectId} onClose={() => setTool(null)} onTasks={() => { setTool(null); setPage('issues') }} />}

      <div className="workspace">
        <Sidebar role={role} page={page} count={openIssues} onNavigate={setPage} />

        <main className="main-content">
          {automatic.message && <p role="alert">{automatic.message} <button type="button" className="text-button" onClick={automatic.refresh}>Обновить автоматическую заявку</button></p>}
          {automaticApplication && page !== 'materials' && <section className="panel content-stack automatic-status" aria-live="polite">
            <p>{automaticApplication.status === 'SUPERSEDED' ? 'Сохранена предыдущая версия заявки.' : automaticApplication.processing?.state === 'PAUSED' ? 'Обработка приостановлена. Перезапустите локальное приложение; сохранённые этапы будут использованы повторно.' : !automaticApplication.document_ready ? 'Формируется итоговая заявка. Обработка может занять несколько минут.' : 'Заявка сформирована. Замечания и недостающие данные доступны в задачах.'}</p>
            <button type="button" className="text-button" disabled={!automaticApplication.document_ready} onClick={() => {
              localStorage.setItem(`patentflow.drafts.${projectId}`, JSON.stringify({ selected: automaticApplication.id }));
              window.dispatchEvent(new Event('patentflow:draft-selected')); setPage('draft')
            }}>Открыть сформированную заявку</button>
          </section>}
          {page === 'overview' ? (
            <OverviewScreen
              role={role}
              content={content}
              files={selectedFiles}
              openIssues={openIssues}
              progress={progress}
              patentWorkspace={patentTasks}
              preparation={preparation}
              preparationCurrent={preparationCurrent}
              materialsBusy={materials.busy || materials.loadError || materials.selectionError}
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

              {page === 'materials' && <MaterialsUpload materials={materials} application={automaticApplication} processing={preparation.busy} preparation={preparation.context} onTasks={() => setPage('issues')} />}
              {page === 'issues' && (
                role === 'chemist' ? <>{patentTasks.draft?.automatic && <PatentTasks workspace={patentTasks} onOpenDraft={() => setPage('materials')} />}<ExpertTasks tasks={tasks} preparation={preparation} preparationCurrent={preparationCurrent} /></> : <PatentTasks
                  workspace={patentTasks}
                  onOpenDraft={(draftId) => { patentTasks.select(draftId); setPage('draft') }}
                />
              )}
              {page === 'history' && (projectId ? <ProjectHistory
                key={projectId}
                projectId={projectId}
                matchRunId={preparation.context?.phase === 'match' ? preparation.context.runId : undefined}
                discoveryRunId={preparation.context?.discoveryRunId}
              /> : <p className="muted">Загрузите материалы проекта, чтобы открыть его историю.</p>)}
              {page === 'markush' && (
                <div className="content-stack">
                  {projectId && <DraftFormulaPriorities key={projectId} projectId={projectId} onOpenDraft={() => setPage('editor')} />}
                  {preparation.status === 'ready' && preparationCurrent && preparation.context?.phase === 'match' ? (
                    <MarkushWorkspace
                      key={preparation.context.runId}
                      projectId={preparation.context.projectId}
                      matchRunId={preparation.context.runId}
                    />
                  ) : (
                    <article className="panel">
                      <h2>Подготовьте материалы</h2>
                      <p>{!preparationCurrent && !preparation.busy ? 'Выберите материалы и запустите подготовку актуального набора на странице обзора.' : preparation.message}</p>
                      <button type="button" className="secondary-button" onClick={() => setPage('issues')}>Открыть задачи</button>
                    </article>
                  )}
                </div>
              )}
              {(page === 'draft' || page === 'editor' || page === 'claims') && (
                projectId ? <DraftWorkspace
                  key={projectId}
                  projectId={projectId}
                  matchRunId={preparation.status === 'ready' && preparationCurrent && preparation.context?.phase === 'match' ? preparation.context.runId : undefined}
                  mode={page}
                  onOpenTasks={() => setPage('issues')}
                /> : <article className="panel"><h2>Материалы проекта недоступны</h2><p>{materials.busy ? 'Загрузка проекта…' : materials.message || 'Сначала загрузите материалы проекта.'}</p></article>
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
  preparationCurrent: boolean
  materialsBusy: boolean
  openIssues: number
  progress: number
  patentWorkspace: ReturnType<typeof usePatentTasks>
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
  preparationCurrent,
  materialsBusy,
  openIssues,
  progress,
  patentWorkspace,
  onPrimaryAction,
  onSecondaryAction,
  onOpenIssues,
  onOpenMaterials,
}: OverviewProps) {
  const progressTotal = role === 'chemist' ? 4 : 2
  const displayedProgress = role === 'chemist' ? (preparationCurrent ? preparation.completed * 25 : 0) : progress
  const progressCount = role === 'chemist' ? (preparationCurrent ? preparation.completed : 0) : Math.round(progress / 100 * progressTotal)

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
              {role === 'chemist' && preparation.busy ? 'Обработка…' : role === 'chemist' && preparation.status === 'ready' && preparationCurrent ? 'К химическому анализу' : content.secondaryAction}
            </button>
          </div>
          {role === 'chemist' && preparation.message && (
            <p role="status">{!materialsBusy && preparation.context && !preparationCurrent && !preparation.busy ? 'Выбор материалов или их версии изменились. Запустите подготовку актуального набора.' : preparation.message}</p>
          )}
          {role === 'chemist' && preparation.canReconnect && (
            <button type="button" className="text-button" onClick={preparation.reconnect}>
              Продолжить отслеживание
            </button>
          )}
        </div>
      </section>

      {role === 'patent' && patentWorkspace.error && <p role="alert">{patentWorkspace.error}</p>}
      <div className="dashboard-grid">
        <article className="stat-card">
          <div className="stat-card__header">
            <span className="stat-icon"><ListChecks aria-hidden="true" /></span>
            <h2>Мои задачи</h2>
          </div>
          <strong className="metric">{role === 'patent' && (patentWorkspace.loading || patentWorkspace.error) ? '—' : openIssues}</strong>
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
          <strong className="metric">{role === 'chemist' ? `${files.length} файлов` : patentWorkspace.draft ? `Версия ${patentWorkspace.draft.version}` : '—'}</strong>
          <p>{role === 'chemist' ? 'Выбрано для обработки' : patentWorkspace.loading ? 'Загрузка черновика…' : patentWorkspace.draft?.document_title ?? 'Разделы, притязания и версии'}</p>
          <button type="button" className="text-button" onClick={onOpenMaterials}>
            {role === 'chemist' ? 'К материалам' : 'Открыть'} <ArrowRight aria-hidden="true" />
          </button>
        </article>

        <article className="stat-card">
          <div className="stat-card__header">
            <span className="stat-icon"><CheckCircle2 aria-hidden="true" /></span>
            <h2>{role === 'chemist' ? 'Подготовка материалов' : 'Проверка и принятие'}</h2>
          </div>
          <strong className="metric">{role === 'patent' && (patentWorkspace.loading || patentWorkspace.error) ? '—' : `${displayedProgress}%`}</strong>
          <progress value={displayedProgress} max={100} aria-label="Прогресс проверки" />
          <p>Выполнено {progressCount} из {progressTotal} этапов</p>
        </article>
      </div>
    </section>
  )
}

type MaterialsUploadProps = {
  materials: ReturnType<typeof useMaterials>; application: AutomaticApplication | null; processing: boolean; preparation: ReturnType<typeof usePreparation>['context']; onTasks: () => void
}

function MaterialsUpload(props: MaterialsUploadProps) {
  return props.materials.projectId
    ? <ProjectMaterialsUpload key={props.materials.projectId} {...props} projectId={props.materials.projectId} />
    : <MaterialsUploadView {...props} workspace={null} />
}

function ProjectMaterialsUpload(props: MaterialsUploadProps & { projectId: string }) {
  const workspace = useDrafts(props.projectId, props.materials.automaticDraftId ?? props.application?.id)
  return <MaterialsUploadView {...props} workspace={workspace} />
}

function MaterialsUploadView({ materials, application, processing, preparation, onTasks, workspace }: MaterialsUploadProps & {
  workspace: ReturnType<typeof useDrafts> | null
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [inspectedId, setInspectedId] = useState<string | null>(null)
  const { files, selectedFiles, busy, message, loadError, selectionError, upload, refresh } = materials
  const latest = new Set(latestSourceIds(files))
  const selectedIds = new Set(selectedFiles.map((file) => file.id))
  const selectionDisabled = busy || processing || loadError
  const inspected = files.find((file) => file.id === inspectedId)
  const generating = application ? (application.status !== 'SUPERSEDED' && !application.document_ready) || Boolean(materials.automaticDraftId && application.id !== materials.automaticDraftId)
    : Boolean(materials.automaticDraftId || materials.projectId && localStorage.getItem(`patentflow.automatic.${materials.projectId}`))
  const draft = workspace?.draft?.id === application?.id ? workspace?.draft ?? null : null
  const matchingSources = application && application.source_ids.length === selectedFiles.length
    && selectedFiles.every((file) => application.source_ids.includes(file.id))
  const canDownload = Boolean(draft?.automatic?.document_ready && application?.document_ready && matchingSources && !generating)

  return (
    <div className="content-stack materials-workspace button-system">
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
        <div className="material-actions">
          <button type="button" className="primary-button" disabled={busy || generating || loadError || selectionError || !selectedFiles.length} onClick={() => void materials.generateDocument()}>
            <FilePlus2 aria-hidden="true" />{busy || generating ? 'Обработка…' : 'Сформировать документ'}
          </button>
          <DraftDownloadButton projectId={materials.projectId} draft={draft} disabled={!canDownload || busy} />
        </div>
        {loadError && <button type="button" className="secondary-button" disabled={busy} onClick={() => void refresh()}>Повторить подключение</button>}
      </section>

      {materials.projectId && <MaterialDocument draft={draft} message={workspace?.busy ? 'Загрузка заявки…' : workspace?.message ?? ''} application={application} pending={generating} onTasks={onTasks} />}

      <section className="panel file-list-panel">
        <h2>Загруженные документы</h2>
        {!!files.length && <>
          <p className="muted">Отметьте файлы для обработки. Используются последние версии выбранных документов.</p>
          <p role="status">Выбрано {selectedFiles.length} из {latest.size} документов.</p>
          <div className="hero-actions">
            <button type="button" className="text-button" disabled={selectionDisabled} onClick={materials.selectAll}>Выбрать все</button>
            <button type="button" className="text-button" disabled={selectionDisabled || selectionError} onClick={materials.clearSelection}>Снять выбор</button>
          </div>
          {processing && <p className="muted">Обрабатывается закреплённый набор файлов. Выбор доступен после завершения.</p>}
        </>}
        {!files.length ? (
          <p className="muted">{busy ? 'Загрузка списка материалов…' : loadError ? 'Список материалов недоступен.' : 'Пока нет загруженных файлов.'}</p>
        ) : (
          <div className="file-list">
            {files.map((file) => (
              <div className="file-row" key={file.id}>
                <div>
                  {latest.has(file.id) ? <label>
                    <input type="checkbox" checked={selectedIds.has(file.id)}
                      disabled={selectionDisabled || selectionError}
                      onChange={(event) => materials.toggleSelection(file, event.target.checked)}
                      aria-label={`Обрабатывать ${file.original_name}, версия ${file.version}`} />
                    <strong>{file.original_name}</strong>
                  </label> : <strong>{file.original_name}</strong>}
                  <small>
                    {file.original_name.split('.').pop()?.toUpperCase()} · {formatSize(file.size)} · Версия {file.version}{latest.has(file.id) ? '' : ' · Предыдущая версия'}
                  </small>
                  <button type="button" className="text-button" disabled={!preparation}
                    onClick={() => setInspectedId(file.id)}
                    aria-label={`Открыть результаты разбора ${file.original_name}, версия ${file.version}`}>
                    Открыть результаты разбора
                  </button>
                </div>
                <button
                  type="button"
                  className="ghost-icon-button"
                  disabled={selectionDisabled}
                  onClick={() => void materials.archive(file)}
                  title="Удалить версию из материалов с возможностью восстановления"
                  aria-label={`Удалить ${file.original_name}`}
                >
                  <Trash2 aria-hidden="true" />
                </button>
              </div>
            ))}
          </div>
        )}
      </section>
      {!!materials.archivedFiles.length && <details className="panel content-stack"><summary>Удалённые версии документов · {materials.archivedFiles.length}</summary>
        <p>Оригиналы прошлых запусков сохранены. Восстановленная версия снова станет доступна для выбора.</p>
        {materials.archivedFiles.map((file) => <div key={file.id} className="file-row"><span>{file.original_name} · Версия {file.version}</span>
          <button type="button" className="text-button" disabled={selectionDisabled} onClick={() => void materials.archive(file, true)}>Восстановить {file.original_name}, версия {file.version}</button>
        </div>)}
      </details>}
      {inspected && preparation && <ExtractedRecords
        key={`${inspected.id}-${preparation.runId}`}
        file={inspected}
        context={preparation}
      />}
    </div>
  )
}
