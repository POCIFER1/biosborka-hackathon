import type { ActivityProfile, DraftSettings } from '../api/drafts'
import type { Context } from '../api/knowledge'

export default function DraftOptions({ value, onChange, contexts }: {
  value: DraftSettings; onChange: (value: DraftSettings) => void; contexts: Context[]
}) {
  const profiles = value.activity_profiles ?? []
  const setProfiles = (activity_profiles: ActivityProfile[]) => onChange({ ...value, activity_profiles })
  return <details><summary>Расширенные настройки заявки</summary><div className="content-stack">
    <label><input type="checkbox" checked={value.include_abstract !== false} onChange={(event) => onChange({ ...value, include_abstract: event.target.checked })} />Включить реферат</label>
    <label><input type="checkbox" checked={!!value.suggest_prose} onChange={(event) => onChange({ ...value, suggest_prose: event.target.checked })} />Подготовить предложения текста локальной моделью для проверки</label>
    <label>Порядок соединений, UUID по одному на строку<textarea value={value.compound_order?.join('\n') ?? ''} onChange={(event) => {
      const order = event.target.value.split('\n'); onChange({ ...value, compound_order: event.target.value ? order : undefined })
    }} /></label>
    <p className="muted">Оставьте порядок пустым для автоматической нумерации. UUID соединений доступны в результатах разбора материалов.</p>
    {(['TECHNICAL FIELD', 'BACKGROUND'] as const).map((section) => <label key={section}>Источник раздела {section}
      <select value={value.external_sections?.[section] ?? ''} onChange={(event) => {
        const external = { ...value.external_sections }; if (event.target.value) external[section] = event.target.value; else delete external[section]
        onChange({ ...value, external_sections: external })
      }}><option value="">Не добавлять внешний раздел</option>{contexts.filter((item) => item.citations.every((citation) => citation.kind !== 'REGULATION')).map((item) => <option key={item.run_id} value={item.run_id}>{item.corpus?.name} · {item.run_id}</option>)}</select>
    </label>)}
    <label>Дополнительные проверенные источники<select multiple value={value.drafting_context_ids ?? []} onChange={(event) => onChange({ ...value, drafting_context_ids: Array.from(event.target.selectedOptions, (option) => option.value) })}>
      {contexts.map((item) => <option key={item.run_id} value={item.run_id}>{item.corpus?.name} · {item.run_id}</option>)}
    </select></label>
    <h3>Категории активности</h3>
    {profiles.map((profile, index) => {
      const update = (patch: Partial<ActivityProfile>) => setProfiles(profiles.map((item, i) => i === index ? { ...item, ...patch } : item))
      return <fieldset key={index}><legend>Исследование {index + 1}</legend>
        {(['assay_id', 'endpoint', 'unit'] as const).map((key) => <label key={key}>{{ assay_id: 'Идентификатор исследования', endpoint: 'Показатель активности', unit: 'Единица измерения' }[key]}<input required maxLength={200} value={profile[key]} onChange={(event) => update({ [key]: event.target.value })} /></label>)}
        {profile.bands.map((band, j) => {
          const change = (patch: Partial<typeof band>) => update({ bands: profile.bands.map((item, i) => i === j ? { ...item, ...patch } : item) })
          return <fieldset key={j}><legend>Категория {j + 1}</legend>
            <label>Обозначение категории<input required maxLength={200} value={band.label} onChange={(event) => change({ label: event.target.value })} /></label>
            <label>Нижняя граница<input value={band.lower ?? ''} onChange={(event) => change({ lower: event.target.value || undefined, ...(event.target.value ? {} : { lower_inclusive: false }) })} /></label>
            <label><input type="checkbox" disabled={!band.lower} checked={band.lower_inclusive} onChange={(event) => change({ lower_inclusive: event.target.checked })} />Включить нижнюю границу</label>
            <label>Верхняя граница<input value={band.upper ?? ''} onChange={(event) => change({ upper: event.target.value || undefined, ...(event.target.value ? {} : { upper_inclusive: false }) })} /></label>
            <label><input type="checkbox" disabled={!band.upper} checked={band.upper_inclusive} onChange={(event) => change({ upper_inclusive: event.target.checked })} />Включить верхнюю границу</label>
            <button type="button" className="text-button" onClick={() => update({ bands: profile.bands.filter((_, i) => i !== j) })}>Удалить категорию {j + 1}</button>
          </fieldset>
        })}
        <button type="button" className="text-button" onClick={() => update({ bands: [...profile.bands, { label: '', lower_inclusive: false, upper_inclusive: false }] })}>Добавить категорию</button>
        <button type="button" className="text-button" onClick={() => setProfiles(profiles.filter((_, i) => i !== index))}>Удалить исследование {index + 1}</button>
      </fieldset>
    })}
    <button type="button" className="text-button" onClick={() => setProfiles([...profiles, { assay_id: '', endpoint: '', unit: '', bands: [] }])}>Добавить исследование</button>
  </div></details>
}
