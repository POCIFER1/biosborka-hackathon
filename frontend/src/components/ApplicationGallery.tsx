import { FileText, Plus, ArrowRight, RefreshCw } from 'lucide-react'
import type { useApplications } from '../hooks/useApplications'
import ProjectHistory from './ProjectHistory'

export default function ApplicationGallery({ catalog, history = false, onCreate, onOpen }: {
  catalog: ReturnType<typeof useApplications>; history?: boolean; onCreate: () => void; onOpen: (id: string) => void
}) {
  return <section className="content-stack application-gallery button-system">
    <div className="section-heading">
      <p className="muted">{history ? 'У каждой заявки свои документы, версии и история изменений.' : 'Выберите заявку, с которой хотите работать.'}</p>
      <button type="button" className="secondary-button button--compact" disabled={catalog.loading} onClick={catalog.refresh}><RefreshCw aria-hidden="true" />Обновить список</button>
    </div>
    {catalog.error && <p role="alert">{catalog.error}</p>}
    {catalog.loading && <p role="status">Загрузка заявок…</p>}
    <div className="application-gallery__layout">
      <div className="application-create">
        <button type="button" aria-label="Создать новую заявку" title="Создать новую заявку" disabled={catalog.creating || catalog.loading}
          onClick={onCreate}><Plus aria-hidden="true" /></button>
        <span>{catalog.creating ? 'Создаём…' : 'Новая заявка'}</span>
      </div>
      <div className="application-grid">
        {!catalog.loading && !catalog.items.length && <div className="panel application-empty"><FileText aria-hidden="true" /><h2>Заявок пока нет</h2><p>Нажмите на плюс, чтобы создать первую заявку и загрузить документы.</p></div>}
        {catalog.items.map((item, index) => <article className={`panel application-card${catalog.activeId === item.id ? ' application-card--active' : ''}`} key={item.id}>
          <div className="application-card__header"><span className="stat-icon"><FileText aria-hidden="true" /></span>
            <div><h2>Заявка №{index + 1}</h2><time dateTime={item.created_at}>{new Date(item.created_at).toLocaleDateString('ru-RU')}</time></div>
          </div>
          {item.name !== 'PatentFlow' && <p className="application-card__name">{item.name}</p>}
          {history ? <ProjectHistory projectId={item.id} compact createdAt={item.created_at} />
            : <p className="muted">Документы, черновики и результаты проверки этой заявки.</p>}
          <button type="button" className="primary-button" aria-label={`Открыть заявку №${index + 1}`} onClick={() => onOpen(item.id)}>
            Открыть заявку<ArrowRight aria-hidden="true" />
          </button>
        </article>)}
      </div>
    </div>
  </section>
}
