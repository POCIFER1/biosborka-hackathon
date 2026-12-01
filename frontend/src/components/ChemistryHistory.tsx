import { useState } from 'react'
import { api, type Run } from '../api/client'
import { chemistry, type AnalysisSummary } from '../api/chemistry'

export default function ChemistryHistory({ projectId, disabled, onSelect }: {
  projectId: string; disabled: boolean; onSelect: (analysis: string, run?: string) => void
}) {
  const [analyses, setAnalyses] = useState<AnalysisSummary[]>([])
  const [runs, setRuns] = useState<Run[]>([])
  const [analysis, setAnalysis] = useState('')
  const [run, setRun] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  async function load() {
    setBusy(true)
    try {
      const all: AnalysisSummary[] = [], jobs: Run[] = []
      let page: AnalysisSummary[], batch: Run[]
      do { page = await chemistry.analyses(projectId, all.length); all.push(...page) } while (page.length === 100)
      do { batch = await api.runs(projectId, 'markush', jobs.length); jobs.push(...batch) } while (batch.length === 100)
      setAnalyses(all); setRuns(jobs); setMessage(all.length ? 'Выберите опубликованный анализ и, при необходимости, генерацию формул.' : 'Опубликованных анализов пока нет.')
    } catch (error) { setMessage(error instanceof Error ? error.message : 'История недоступна.') }
    finally { setBusy(false) }
  }
  return <details className="panel content-stack"><summary>Открыть ранее выполненный химический анализ</summary>
    <button type="button" className="text-button" disabled={disabled || busy} onClick={() => void load()}>Загрузить анализы и формулы проекта</button>
    {message && <p role="status">{message}</p>}
    <label>Опубликованный анализ<select disabled={disabled || busy} value={analysis} onChange={(event) => { setAnalysis(event.target.value); setRun('') }}>
      <option value="">Выберите анализ</option>{analyses.map((item) => <option key={item.id} value={item.id}>{new Date(item.created_at).toLocaleString('ru-RU')} · {item.id} · Серий {item.series_count}</option>)}
    </select></label>
    <label>Ранее сформированные формулы<select disabled={disabled || busy} value={run} onChange={(event) => setRun(event.target.value)}>
      <option value="">Только химический анализ</option>{runs.filter((item) => item.status === 'SUCCEEDED' && item.result?.analysis_id === analysis).map((item) => <option key={item.id} value={item.id}>{item.id}</option>)}
    </select></label>
    <button type="button" className="secondary-button" disabled={disabled || busy || !analysis} onClick={() => onSelect(analysis, run || undefined)}>Открыть выбранные результаты</button>
  </details>
}
