import { useState } from 'react'
import { analysisFields } from '../api/chemistrySettings'
import type { AnalysisSettings, MarkushSettings, RuleApproval } from '../api/chemistry'
import { reviewerName } from '../api/profile'

export function ExpertSeriesOptions({ value, onChange }: { value: NonNullable<AnalysisSettings['series']>; onChange: (value: NonNullable<AnalysisSettings['series']>) => void }) {
  return <details><summary>Ручной состав химических серий</summary><div className="content-stack">
    <p>Добавленные серии задают состав анализа вручную. Поле общего каркаса ниже используется при автоматическом составе серий.</p>
    {value.map((series, index) => {
      const update = (patch: Partial<typeof series>) => onChange(value.map((item, i) => i === index ? { ...item, ...patch } : item))
      return <fieldset key={index}><legend>Химическая серия {index + 1}</legend>
        <label>Название серии<input required maxLength={200} value={series.name} onChange={(event) => update({ name: event.target.value })} /></label>
        <label>UUID соединений серии, по одному на строку<textarea required value={series.compound_ids.join('\n')} onChange={(event) => update({ compound_ids: event.target.value.split('\n') })} /></label>
        <label>Каркас серии SMARTS<input value={series.core_smarts} maxLength={4000} onChange={(event) => update({ core_smarts: event.target.value })} /></label>
        <label>Автор состава серии<input required maxLength={200} value={series.reviewer_id} onChange={(event) => update({ reviewer_id: event.target.value })} /></label>
        <label>Обоснование состава серии<textarea required maxLength={2000} value={series.rationale} onChange={(event) => update({ rationale: event.target.value })} /></label>
        <button type="button" className="text-button" onClick={() => onChange(value.filter((_, i) => i !== index))}>Удалить серию {index + 1}</button>
      </fieldset>
    })}
    <button type="button" className="text-button" onClick={() => onChange([...value, { name: '', compound_ids: [], core_smarts: '', reviewer_id: reviewerName(), rationale: '' }])}>Добавить химическую серию</button>
  </div></details>
}

export function AnalysisOptions() {
  return <details><summary>Расширенные настройки химического анализа</summary>
    <div className="content-stack">{analysisFields.map(([key, label, value, min, max, step]) => <label key={key}>{label}
      <input type="number" name={key} defaultValue={value} min={min} max={max} step={step} required />
    </label>)}
    <label>Порог крупного заместителя, доля атомов<input type="number" name="large_r_group_fraction" min="0.01" max="1" step="0.01" /></label></div>
  </details>
}
const approval = (): RuleApproval => ({ reviewer_id: '', rationale: '', evidence_ids: [] })
function ApprovalFields({ value, onChange }: { value: RuleApproval; onChange: (value: RuleApproval) => void }) {
  return <>
    <label>Автор правила<input required maxLength={200} value={value.reviewer_id} onChange={(event) => onChange({ ...value, reviewer_id: event.target.value })} /></label>
    <label>Обоснование правила<textarea required maxLength={2000} value={value.rationale} onChange={(event) => onChange({ ...value, rationale: event.target.value })} /></label>
    <label>UUID доказательств, по одному на строку<textarea value={value.evidence_ids.join('\n')} onChange={(event) => onChange({ ...value, evidence_ids: event.target.value.split('\n') })} /></label>
  </>
}
export function MarkushOptions({ value, onChange }: { value: MarkushSettings; onChange: (value: MarkushSettings) => void }) {
  const [assignments, setAssignments] = useState('')
  const [error, setError] = useState('')
  return <details><summary>Расширенные правила формул Маркуша</summary><div className="content-stack">
    <label>Источник каркаса<select value={value.scaffold_source ?? 'selected_core'} onChange={(event) => onChange({ ...value, scaffold_source: event.target.value as MarkushSettings['scaffold_source'] })}>
      <option value="selected_core">Выбранный каркас</option><option value="fragment_scaffold">Фрагментный каркас</option><option value="variable_scaffold">Переменный каркас</option>
    </select></label>
    <label><input type="checkbox" checked={!!value.expand_paired_groups} onChange={(event) => onChange({ ...value, expand_paired_groups: event.target.checked })} />Разрешить расширение парных групп</label>
    <label>Лимит перебора структур<input type="number" required min={1} max={5000} value={value.enumeration_limit ?? 1000} onChange={(event) => onChange({ ...value, enumeration_limit: Number(event.target.value) })} /></label>
    <label>Версия правил<input required maxLength={200} value={value.rule_version ?? 'default-v1'} onChange={(event) => onChange({ ...value, rule_version: event.target.value })} /></label>
    <h3>Исключения сочетаний заместителей</h3>
    <label>Сочетание, по одному присваиванию R1=SMILES на строку<textarea value={assignments} onChange={(event) => setAssignments(event.target.value)} /></label>
    <button type="button" className="text-button" onClick={() => {
      try {
        const groups = Object.fromEntries(assignments.split('\n').filter((s) => s.trim()).map((line) => {
          const i = line.indexOf('='); const key = line.slice(0, i).trim(); const fragment = line.slice(i + 1).trim()
          if (i < 1 || !/^(R\d+(\+R\d+)?|X\d+)$/.test(key) || !fragment) throw new Error('Укажите позицию и фрагмент, например R1=F[*:1].')
          return [key, fragment]
        }))
        if (!Object.keys(groups).length) throw new Error('Добавьте хотя бы одно присваивание.')
        onChange({ ...value, exclusions: [...(value.exclusions ?? []), { groups, approval: approval() }] }); setAssignments(''); setError('')
      } catch (e) { setError(e instanceof Error ? e.message : 'Проверьте сочетание.') }
    }}>Добавить исключение</button>
    {error && <p role="alert">{error}</p>}
    {value.exclusions?.map((item, index) => <fieldset key={index}><legend>Исключение {index + 1}</legend>
      <p>{Object.entries(item.groups).map(([key, fragment]) => `${key}=${fragment}`).join('; ')}</p>
      <ApprovalFields value={item.approval} onChange={(next) => onChange({ ...value, exclusions: value.exclusions!.map((row, i) => i === index ? { ...row, approval: next } : row) })} />
      <button type="button" className="text-button" onClick={() => onChange({ ...value, exclusions: value.exclusions!.filter((_, i) => i !== index) })}>Удалить исключение {index + 1}</button>
    </fieldset>)}
    <h3>Классы заместителей</h3>
    {value.classes?.map((item, index) => {
      const update = (patch: Partial<typeof item>) => onChange({ ...value, classes: value.classes!.map((row, i) => i === index ? { ...row, ...patch } : row) })
      return <fieldset key={index}><legend>Класс {index + 1}</legend>
        <label>Название класса<input required maxLength={200} value={item.name} onChange={(event) => update({ name: event.target.value })} /></label>
        <label>Позиция группы<input required pattern="R[1-9][0-9]*" value={item.site} onChange={(event) => update({ site: event.target.value })} /></label>
        <label>Шаблон SMARTS<input required value={item.smarts} onChange={(event) => update({ smarts: event.target.value })} /></label>
        <label>Фрагменты класса, SMILES по одному на строку<textarea required value={item.members.join('\n')} onChange={(event) => update({ members: event.target.value.split('\n') })} /></label>
        <label>Химический класс<select value={item.chemical_class ?? ''} onChange={(event) => update({ chemical_class: (event.target.value || null) as typeof item.chemical_class })}>
          <option value="">Явный список фрагментов</option>{['HALOGEN', 'ALKYL', 'ARYL', 'HETEROARYL'].map((name) => <option key={name}>{name}</option>)}
        </select></label>
        <label>Минимум атомов углерода<input type="number" min={1} max={30} required value={item.carbon_bounds[0]} onChange={(event) => update({ carbon_bounds: [Number(event.target.value), item.carbon_bounds[1]] })} /></label>
        <label>Максимум атомов углерода<input type="number" min={item.carbon_bounds[0]} max={30} required value={item.carbon_bounds[1]} onChange={(event) => update({ carbon_bounds: [item.carbon_bounds[0], Number(event.target.value)] })} /></label>
        <ApprovalFields value={item.approval} onChange={(next) => update({ approval: next })} />
        <button type="button" className="text-button" onClick={() => onChange({ ...value, classes: value.classes!.filter((_, i) => i !== index) })}>Удалить класс {index + 1}</button>
      </fieldset>
    })}
    <button type="button" className="text-button" onClick={() => onChange({ ...value, classes: [...(value.classes ?? []), { name: '', site: 'R1', smarts: '', members: [], approval: approval(), carbon_bounds: [1, 6] }] })}>Добавить класс заместителей</button>
    <h3>Пороги слабой активности</h3>
    {value.activity_rules?.map((item, index) => {
      const update = (patch: Partial<typeof item>) => onChange({ ...value, activity_rules: value.activity_rules!.map((row, i) => i === index ? { ...row, ...patch } : row) })
      return <fieldset key={index}><legend>Порог {index + 1}</legend>
        {(['assay_id', 'endpoint', 'unit', 'threshold'] as const).map((key) => <label key={key}>{{ assay_id: 'Исследование', endpoint: 'Показатель', unit: 'Единица', threshold: 'Порог' }[key]}<input required value={item[key]} onChange={(event) => update({ [key]: event.target.value })} /></label>)}
        <label>Слабая активность<select value={item.weak_when} onChange={(event) => update({ weak_when: event.target.value as typeof item.weak_when })}><option value="at_or_above">Не ниже порога</option><option value="at_or_below">Не выше порога</option></select></label>
        <button type="button" className="text-button" onClick={() => onChange({ ...value, activity_rules: value.activity_rules!.filter((_, i) => i !== index) })}>Удалить порог {index + 1}</button>
      </fieldset>
    })}
    <button type="button" className="text-button" onClick={() => onChange({ ...value, activity_rules: [...(value.activity_rules ?? []), { assay_id: '', endpoint: '', unit: '', threshold: '', weak_when: 'at_or_above' }] })}>Добавить порог активности</button>
  </div></details>
}
