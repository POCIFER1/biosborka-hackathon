import { useRef, useState } from 'react'
import { ArrowRight, CheckCircle, FolderOpen, ListChecks, FileText, UploadCloud, Trash2, Plus } from 'lucide-react'
import AppHeader from './components/AppHeader'
import Sidebar, { pageTitle } from './components/Sidebar'
import ProjectWave from './components/ProjectWave'
import { demoIssues, roleContent } from './data/demo'
import type { Page, Role } from './types/project'
import './App.css'

export default function App() {
  const [role, setRole] = useState<Role>('chemist')
  const [page, setPage] = useState<Page>('overview')
  const [reviewed, setReviewed] = useState<string[]>([])
  const [files, setFiles] = useState<File[]>([])
  const content = roleContent[role]
  const issues = demoIssues.filter(issue => issue.role === role)
  const open = issues.filter(issue => !reviewed.includes(issue.id))
  const progress = issues.length ? Math.round((issues.length - open.length) / issues.length * 100) : 0

  function switchRole(next: Role) {
    setRole(next)
    setPage('overview')
  }
  function toggleIssue(id: string) {
    setReviewed(previous => previous.includes(id) ? previous.filter(item => item !== id) : [...previous, id])
  }

  return (
    <div className="patent-app" data-role={role}>
      <AppHeader role={role} onRoleChange={switchRole} onHome={() => setPage('overview')} />
      <div className="workspace">
        <Sidebar role={role} page={page} count={open.length} onNavigate={setPage} />
        <main className="main-content">
          {page === 'overview' ? <>
            <section className="project-hero">
              <ProjectWave role={role} />
              <div className="hero-content">
                <span className="eyebrow">ПРОЕКТ 01</span>
                <h1>{content.heading}</h1>
                <p>{role === 'chemist' ? 'Загрузите научные материалы, чтобы подготовить данные для будущей патентной заявки.' : content.description}</p>
                <button className="primary-button" onClick={() => setPage(role === 'chemist' ? 'materials' : 'issues')}>
                  {role === 'chemist' && <UploadCloud aria-hidden="true" />}
                  {role === 'chemist' ? (files.length ? 'Открыть материалы' : 'Загрузить документы') : content.action}
                  <ArrowRight aria-hidden="true" />
                </button>
              </div>
            </section>
            <div className="dashboard-grid">
              <section className="panel overview-card">
                <h2><ListChecks /> Мои задачи <span className="card-count">{open.length}</span></h2>
                <div className="card-body">
                  {open.length ? open.slice(0, 2).map(issue => (
                    <button className="task-preview" key={issue.id} onClick={() => setPage('issues')}>
                      <span className={`task-dot ${issue.priority}`} />
                      <span>{issue.title}</span>
                      <ArrowRight aria-hidden="true" />
                    </button>
                  )) : <p>Все демонстрационные задачи отмечены</p>}
                </div>
                <button className="text-button" onClick={() => setPage('issues')}>Все задачи <ArrowRight /></button>
              </section>
              <section className="panel overview-card">
                <h2>{role === 'chemist' ? <FolderOpen /> : <FileText />}{role === 'chemist' ? 'Исходные материалы' : 'Черновик заявки'}</h2>
                <div className="card-body">
                  {role === 'chemist' ? <>
                    <strong className="metric">{files.length}</strong>
                    <p>{files.length ? 'Файлов выбрано локально' : 'Добавьте научные материалы'}</p>
                  </> : <>
                    <strong className="metric">4</strong>
                    <p>Раздела в структуре заявки</p>
                    <p className="card-note">Генерация пока не подключена</p>
                  </>}
                </div>
                <button className="text-button" onClick={() => setPage(role === 'chemist' ? 'materials' : 'draft')}>{role === 'chemist' ? (files.length ? 'Открыть материалы' : 'Добавить файлы') : 'Открыть черновик'} <ArrowRight /></button>
              </section>
              <section className="panel overview-card">
                <h2><CheckCircle /> Прогресс проверки</h2>
                <div className="card-body">
                  <strong className="metric">{progress}%</strong>
                  <progress value={progress} max={100} aria-label="Доля отмеченных демонстрационных задач" />
                  <p>{issues.length - open.length} из {issues.length} задач отмечено</p>
                </div>
                <button className="text-button" onClick={() => setPage('issues')}>Посмотреть статус <ArrowRight /></button>
              </section>
            </div>
          </> : <section className="subpage">
            <button className="text-button" onClick={() => setPage('overview')}>← К обзору</button>
            <h1>{pageTitle(role, page)}</h1>
            {page === 'issues' ? <>
              <p className="muted">Тестовые задачи для текущего рабочего пространства. Отметка не является экспертным согласованием.</p>
              <div className="issue-list">{issues.map(issue => <article className="panel issue" key={issue.id}>
                <div><span className={`priority ${issue.priority}`}>{issue.priority === 'high' ? 'Высокий' : 'Средний'} приоритет</span><h2>{issue.title}</h2><p>{issue.source}</p></div>
                <button className="secondary-button" aria-pressed={reviewed.includes(issue.id)} onClick={() => toggleIssue(issue.id)}>{reviewed.includes(issue.id) ? 'Вернуть в список' : 'Отметить проверенной'}</button>
              </article>)}</div>
            </> : page === 'materials' ? <MaterialsUpload files={files} onFilesChange={setFiles} /> : <div className="panel"><h2>Раздел в разработке</h2><p>На этом этапе готова навигация. Функциональность добавим отдельно.</p></div>}
          </section>}
          <footer className="workspace-footer">PatentFlow · Прототип интерфейса · Без подключения к API</footer>
        </main>
      </div>
    </div>
  )
}

const allowedExtensions = new Set(['sdf', 'csv', 'xlsx', 'xls', 'docx', 'pdf', 'txt'])
const acceptFiles = '.sdf,.csv,.xlsx,.xls,.docx,.pdf,.txt'

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} Б`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} КБ`
  return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`
}

function fileKey(file: File) {
  return JSON.stringify([file.name, file.size, file.lastModified])
}

function MaterialsUpload({ files, onFilesChange }: {
  files: File[]
  onFilesChange: (update: (previous: File[]) => File[]) => void
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const [message, setMessage] = useState('')

  function addFiles(incoming: File[]) {
    const valid = incoming.filter(file => allowedExtensions.has(file.name.split('.').pop()?.toLowerCase() ?? ''))
    const invalid = incoming.filter(file => !valid.includes(file))
    const existing = new Set(files.map(fileKey))
    let duplicates = 0
    const additions = valid.filter(file => {
      const key = fileKey(file)
      if (existing.has(key)) { duplicates++; return false }
      existing.add(key)
      return true
    })
    onFilesChange(previous => {
      const keys = new Set(previous.map(fileKey))
      return [...previous, ...additions.filter(file => !keys.has(fileKey(file)))]
    })
    const notices = []
    if (invalid.length) notices.push(`Не добавлено (неподдерживаемый формат): ${invalid.map(file => file.name).join(', ')}`)
    if (duplicates) notices.push(`Повторных файлов пропущено: ${duplicates}`)
    setMessage(notices.join('. '))
  }

  return (
    <div className="materials-workspace">
      <p className="muted materials-intro">Добавьте структуры соединений, таблицы результатов и текстовые материалы исследования.</p>
      <div className={`panel materials-dropzone${dragging ? ' is-dragging' : ''}`}
        onDragOver={event => { event.preventDefault(); event.dataTransfer.dropEffect = 'copy'; setDragging(true) }}
        onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false) }}
        onDrop={event => { event.preventDefault(); setDragging(false); addFiles(Array.from(event.dataTransfer.files)) }}>
        <div className="upload-symbol"><UploadCloud aria-hidden="true" /></div>
        <h2>Перетащите документы сюда</h2>
        <p>Или выберите несколько файлов на компьютере</p>
        <button type="button" className="primary-button" onClick={() => inputRef.current?.click()}><Plus aria-hidden="true" /> Выбрать файлы</button>
        <input ref={inputRef} type="file" multiple accept={acceptFiles} hidden onChange={event => { addFiles(Array.from(event.target.files ?? [])); event.target.value = '' }} />
        <p className="formats-note">SDF · XLSX · XLS · CSV · DOCX · PDF · TXT</p>
      </div>
      {message && <p className="upload-message" role="status">{message}</p>}
      <section className="panel materials-list">
        <h2><FolderOpen aria-hidden="true" /> Выбранные документы <span className="card-count">{files.length}</span></h2>
        {!files.length ? <p>Пока нет документов. Добавьте файлы, чтобы собрать материалы проекта.</p> : files.map(file => (
          <div className="material-row" key={fileKey(file)}>
            <div className="material-icon"><FileText aria-hidden="true" /></div>
            <div className="material-info"><strong>{file.name}</strong><small>{file.name.split('.').pop()?.toUpperCase()} · {formatSize(file.size)}</small></div>
            <button type="button" className="remove-file" title="Удалить файл" aria-label={`Удалить ${file.name}`} onClick={() => onFilesChange(previous => previous.filter(item => fileKey(item) !== fileKey(file)))}><Trash2 aria-hidden="true" /></button>
          </div>
        ))}
      </section>
      <div className="materials-actions">
        <p>Файлы выбраны локально и хранятся до обновления страницы. Анализ и отправка на сервер пока не подключены.</p>
        <button type="button" className="primary-button" disabled>Начать анализ <ArrowRight aria-hidden="true" /></button>
      </div>
    </div>
  )
}
