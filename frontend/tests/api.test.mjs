import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import ts from 'typescript'

// Test the actual TS API clients without adding a browser/test-runner dependency.
const modules = new Map()
async function moduleUrl(name) {
  if (modules.has(name)) return modules.get(name)
  const source = await readFile(new URL(`../src/api/${name}.ts`, import.meta.url), 'utf8')
  let code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
  for (const match of [...code.matchAll(/from ['"]\.\/([^'"]+)['"]/g)]) {
    code = code.replace(match[0], `from '${await moduleUrl(match[1])}'`)
  }
  const url = `data:text/javascript;base64,${Buffer.from(code).toString('base64')}`
  modules.set(name, url)
  return url
}
const { chemistry } = await import(await moduleUrl('chemistry'))
const { drafts } = await import(await moduleUrl('drafts'))
const { api } = await import(await moduleUrl('client'))
const { knowledge } = await import(await moduleUrl('knowledge'))
const { cleanRules, analysisSettings } = await import(await moduleUrl('chemistrySettings'))
const { buildPatentTasks } = await import(await moduleUrl('patentTasks'))
const { taskRole } = await import(await moduleUrl('taskRoles'))

async function capture(action) {
  const previous = globalThis.fetch
  const calls = []
  globalThis.fetch = async (path, init = {}) => {
    calls.push({ path, ...init, body: init.body ? JSON.parse(init.body) : undefined })
    return new Response('{}', { headers: { 'Content-Type': 'application/json' } })
  }
  try { await action(); return calls } finally { globalThis.fetch = previous }
}

test('generation sends advanced Markush settings without losing scientific values', async () => {
  const settings = { scaffold_source: 'variable_scaffold', expand_paired_groups: true, enumeration_limit: 37,
    activity_rules: [{ assay_id: 'a', endpoint: 'IC50', unit: 'uM', weak_when: 'at_or_above', threshold: '0.00000000000000000001' }] }
  const [call] = await capture(() => chemistry.generate('p', 'analysis', 'series', 'core', settings))
  assert.equal(call.path, '/api/projects/p/analyses/analysis/markush')
  assert.deepEqual(call.body, { ...settings, series_name: 'series', core_candidate_id: 'core' })
})

test('approval set preserves separate Description and Claims permissions', async () => {
  const body = { variant_ids: ['a', 'b'], expected_version: 4, validation_id: 'v', reviewer_id: 'expert', rationale: 'basis',
    formula_uses: { a: ['DESCRIPTION', 'CLAIMS'], b: ['DESCRIPTION'] }, formula_rationales: { a: 'a basis', b: 'b basis' } }
  const [call] = await capture(() => chemistry.approveSet('p', 'run', body))
  assert.equal(call.path, '/api/projects/p/markush-runs/run/approval-sets')
  assert.deepEqual(call.body, body)
})

test('draft generation keeps contexts, numbering and exact category boundaries', async () => {
  const body = { approval_id: 'approval', language: 'en', include_abstract: false, compound_order: ['b', 'a'],
    activity_profiles: [{ assay_id: 'a', endpoint: 'IC50', unit: 'uM', bands: [{ label: 'A', upper: '9.999999999999999999', upper_inclusive: true }] }],
    external_sections: { BACKGROUND: 'context' }, drafting_context_ids: ['regulation'], suggest_prose: true }
  const [call] = await capture(() => drafts.create('p', body))
  assert.deepEqual(call.body, body)
  assert.throws(() => drafts.create('p', { ...body, title: 'Русский заголовок' }))
})

test('restoring one block includes current version and escapes its identifier', async () => {
  const body = { expected_version: 3, editor_id: 'expert', rationale: 'restore' }
  const [call] = await capture(() => drafts.regenerate('p', 'draft', 'example/one', body))
  assert.equal(call.path, '/api/projects/p/drafts/draft/blocks/example%2Fone/regenerate')
  assert.deepEqual(call.body, body)
})

test('removal and restoration use scoped APIs and include archived sources on request', async () => {
  const calls = await capture(async () => { await api.files('p', true); await api.archive('p', 's'); await api.archive('p', 's', true) })
  assert.equal(calls[0].path, '/api/projects/p/files?include_archived=true')
  assert.equal(calls[1].method, 'DELETE')
  assert.equal(calls[2].path, '/api/projects/p/files/s/restore')
  assert.equal(calls[2].method, 'POST')
})

test('knowledge import pins its project and search preserves source filters', async () => {
  const body = { query: 'patent', purpose: 'PATENT_DRAFT', source: 'https://example.org/ref',
    corpus_version_id: 'corpus', jurisdiction: 'WO', limit: 3, semantic: false, extract_guidance: false }
  const calls = await capture(async () => { await knowledge.search('p', body); await knowledge.import('p', { name: 'Corpus', version: '1', excerpts: [] }) })
  assert.deepEqual(calls[0].body, body)
  assert.equal(calls[1].body.project_id, 'p')
})

test('rule normalization preserves source assignments and does not mutate the form', () => {
  const value = { classes: [{ name: 'halogen', site: 'R1', smarts: '[F,Cl]', members: [' F[*:1] ', ''],
    approval: { reviewer_id: ' expert ', rationale: ' basis ', evidence_ids: [' e ', ''] } }],
    activity_rules: [{ threshold: '0.00000000000000000001' }] }
  const result = cleanRules(value)
  assert.deepEqual(result.classes[0].members, ['F[*:1]'])
  assert.deepEqual(result.classes[0].approval.evidence_ids, ['e'])
  assert.equal(result.activity_rules[0].threshold, value.activity_rules[0].threshold)
  assert.deepEqual(value.classes[0].members, [' F[*:1] ', ''])
  const form = new FormData(); form.set('similarity', '.8')
  assert.equal(analysisSettings(form).similarity, .8)
  assert.equal(analysisSettings(form).fingerprint_radius, 2)
})

test('automatic application pins the uploaded source set and retries the saved workflow', async () => {
  const calls = await capture(async () => {
    await api.automaticStart('p', ['source-v1', 'source-v2'])
    await api.automatic('p', 'draft')
    await api.automaticRetry('p', 'draft')
  })
  assert.equal(calls[0].path, '/api/projects/p/automatic-applications')
  assert.deepEqual(calls[0].body, { source_ids: ['source-v1', 'source-v2'] })
  assert.equal(calls[1].path, '/api/projects/p/automatic-applications/draft')
  assert.equal(calls[2].path, '/api/projects/p/automatic-applications/draft/retry')
  assert.equal(calls[2].method, 'POST')
})

test('automatic draft download requests the exact version and rejects an unexpected file', async () => {
  const previous = globalThis.fetch
  const paths = []
  let valid = true
  globalThis.fetch = async (path) => {
    paths.push(path)
    return new Response('document bytes', { headers: { 'Content-Type': valid
      ? 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
      : 'text/html' } })
  }
  try {
    assert.ok((await drafts.previewDocument('p', 'draft', 3)).size > 0)
    assert.equal(paths[0], '/api/projects/p/drafts/draft/preview-document?version=3&format=docx')
    valid = false
    await assert.rejects(() => drafts.previewDocument('p', 'draft', 3), /формата/)
  } finally { globalThis.fetch = previous }
})

test('PDF downloads pin the same version and reject a DOCX response', async () => {
  const previous = globalThis.fetch
  const paths = []
  let type = 'application/pdf'
  globalThis.fetch = async (path) => {
    paths.push(path)
    return new Response('%PDF-test', { headers: { 'Content-Type': type } })
  }
  try {
    assert.ok((await drafts.previewDocument('p', 'draft', 7, 'pdf')).size > 0)
    assert.equal(paths[0], '/api/projects/p/drafts/draft/preview-document?version=7&format=pdf')
    const { exportsApi } = await import(await moduleUrl('exports'))
    assert.ok((await exportsApi.document('p', 'draft', 'checked', 'pdf')).size > 0)
    assert.equal(paths[1], '/api/projects/p/drafts/draft/exports/checked/document?format=pdf')
    type = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    await assert.rejects(() => drafts.previewDocument('p', 'draft', 7, 'pdf'), /формата/)
    await assert.rejects(() => exportsApi.document('p', 'draft', 'checked', 'pdf'), /формата/)
  } finally { globalThis.fetch = previous }
})

test('one application assigns scientific gaps and patent review to separate roles without losing issues', () => {
  const draft = { id: 'd', version: 2, status: 'REVIEW_REQUIRED', automatic: {}, issues: [
    { code: 'PREPARATION_NOT_DESCRIBED', compound_id: 'compound-1' },
    { code: 'RESULT_LINK_REVIEW_REQUIRED', record_id: 'result-1' },
    { code: 'NO_MARKUSH_VARIANTS' },
    { code: 'SOURCE_TRANSLATION_REQUIRED' },
    { code: 'COVERAGE_MISMATCH', stage: 'markush_validation' },
    { code: 'FORMULA_CRITERIA_NOT_SUPPORTED', stage: 'markush_validation' },
    { code: 'COMMON_CLAIM_SCOPE_REVIEW_REQUIRED' },
    { code: 'AUTOMATIC_DRAFT_REVIEW_REQUIRED' },
    { code: 'ROUNDTRIP_MISMATCH' },
    { code: 'NEW_UNCLASSIFIED_DOCUMENT_ISSUE' },
  ] }
  const all = buildPatentTasks(draft)
  assert.deepEqual(all.filter((item) => item.role === 'chemist').map((item) => item.code), [
    'PREPARATION_NOT_DESCRIBED', 'RESULT_LINK_REVIEW_REQUIRED', 'NO_MARKUSH_VARIANTS',
    'SOURCE_TRANSLATION_REQUIRED', 'COVERAGE_MISMATCH',
  ])
  assert.deepEqual(all.filter((item) => item.role === 'patent').map((item) => item.code), [
    'FORMULA_CRITERIA_NOT_SUPPORTED', 'COMMON_CLAIM_SCOPE_REVIEW_REQUIRED',
    'AUTOMATIC_DRAFT_REVIEW_REQUIRED', 'ROUNDTRIP_MISMATCH', 'NEW_UNCLASSIFIED_DOCUMENT_ISSUE',
  ])
  assert.equal(all.length, draft.issues.length)
})

test('application catalog is paginated and each workspace uses its own document routes', async () => {
  const calls = await capture(async () => {
    await api.applications(100)
    await api.createProject()
    await api.files('application-one', true)
    await api.files('application-two', true)
    await drafts.list('application-two', 0)
  })
  assert.equal(calls[0].path, '/api/projects?offset=100&limit=100')
  assert.equal(calls[1].method, 'POST')
  assert.equal(calls[2].path, '/api/projects/application-one/files?include_archived=true')
  assert.equal(calls[3].path, '/api/projects/application-two/files?include_archived=true')
  assert.equal(calls[4].path, '/api/projects/application-two/drafts?offset=0&limit=100')
})

test('export findings preserve scientific ownership while document validation stays with the patent reviewer', () => {
  const draft = { id: 'd', version: 3, status: 'REVIEW_REQUIRED', english_content: [], issues: [] }
  const report = { job_status: 'SUCCEEDED', report: { draft_id: 'd', draft_version: 3, issues: [
    { code: 'NO_CONFIRMED_ACTIVITY', severity: 'CRITICAL' },
    { code: 'SYNTHESIS_COMPLETENESS_LOSS', remediation_stage: 'annotation', compound_id: 'c1' },
    { code: 'SYNTHESIS_COMPLETENESS_LOSS', remediation_stage: 'docx', compound_id: 'c2' },
  ] } }
  const tasks = buildPatentTasks(draft, report)
  assert.deepEqual(tasks.map((item) => item.role), ['chemist', 'chemist', 'patent'])
  assert.ok(tasks.every((item) => item.action === 'report'))
  assert.equal(buildPatentTasks(draft, null).find((item) => item.code === 'EXPORT_VALIDATION_REQUIRED').role, 'patent')
  assert.equal(taskRole({ code: 'FAILED_JOB', stage: 'parsing' }), 'chemist')
  assert.equal(taskRole({ code: 'FAILED_JOB', stage: 'patent_draft' }), 'patent')
})
