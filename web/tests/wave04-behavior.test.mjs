import test from 'node:test'
import assert from 'node:assert/strict'
import { harness, deferred, settle, caseSnapshot } from './componentHarness.mjs'
import { ApiError, api } from '../src/api/client.js'
import { CASE_EVENT_NAMES } from '../src/api/caseEvents.js'
import { isCreatedRevisionReady, validateCreatedRevision } from './revisionAssertions.mjs'

function view(t, name, options) {
  const h = harness(`views/${name}.vue`, options)
  t.after(() => h.dispose())
  return h
}

test('R04-08: latest case request wins; older versions cannot roll back state or workspace', async (t) => {
  const h = view(t, 'CaseQaView')
  await settle()
  const old = deferred(), fresh = deferred()
  h.api.getCase = () => old.promise
  const first = h.state.refreshCaseState(true)
  h.api.getCase = () => fresh.promise
  const second = h.state.refreshCaseState(true)
  fresh.resolve(caseSnapshot(1, 5))
  await second
  old.resolve(caseSnapshot(1, 4, { conversation_id: 999 }))
  await first
  assert.equal(h.state.factVersion, 5)
  assert.equal(h.workspace.activeConversationId, '10')
  h.api.getCase = async () => caseSnapshot(1, 4)
  await h.state.refreshCaseState(true)
  assert.equal(h.state.factVersion, 5)
})

test('R04-08: rapid A/B/A route changes reject all prior generations and close old SSE', async (t) => {
  const h = view(t, 'CaseQaView')
  await settle()
  const oldSource = h.sources.at(-1)
  const lateA = deferred(), lateB = deferred()
  h.api.getCase = () => lateA.promise
  const pendingA = h.state.refreshAll()
  h.api.getCase = () => lateB.promise
  h.route.params.caseId = '2'
  assert.equal(h.state.caseData, null)
  assert.equal(h.state.conversationId, null)
  assert.equal(oldSource.closed, true)
  h.api.getCase = async () => caseSnapshot(1, 7)
  h.route.params.caseId = '1'
  await settle()
  lateA.resolve(caseSnapshot(1, 4, { conversation_id: 444 }))
  lateB.resolve(caseSnapshot(2, 9))
  await pendingA
  await settle()
  assert.equal(h.state.caseData.case_id, 1)
  assert.equal(h.state.factVersion, 7)
  assert.equal(h.workspace.activeCaseId, '1')
  assert.equal(h.workspace.activeConversationId, '10')
  const reads = h.calls.length
  oldSource.dispatch('turn_completed', { case_id: 1, fact_version: 99 }, '99')
  assert.equal(h.calls.length, reads)
})

test('R04-08: inference failure after correction never restores v3 is_current=true results', async (t) => {
  const old = { track: 'repair_fund', fact_version: 3, is_current: true, marker: 'OLD' }
  const h = view(t, 'CaseQaView', { api: {
    getCase: async () => caseSnapshot(1, 3, { inference: [old], ai_crosscheck: [old] }),
    getCaseInference: async () => ({ case_id: 1, fact_version: 3, tracks: [old], ai_crosscheck: [old] })
  } })
  await settle()
  assert.equal(h.state.inferenceTracks.length, 1)
  h.api.getCase = async () => caseSnapshot(1, 4, { inference: [old], ai_crosscheck: [old] })
  h.api.getCaseInference = async () => { throw new Error('offline') }
  await h.state.refreshAll()
  assert.equal(h.state.inferenceTracks.length, 0)
  assert.equal(h.state.aiCrosscheckList.length, 0)
})

test('R04-08: inference requires exact case, version, request sequence and current row', async (t) => {
  const h = view(t, 'CaseQaView')
  await settle()
  const late = deferred()
  h.api.getCaseInference = () => late.promise
  const first = h.state.fetchInference()
  const fresh = { track: 'safety', fact_version: 1, is_current: true }
  h.api.getCaseInference = async () => ({ case_id: 1, fact_version: 1, tracks: [fresh,
    { ...fresh, fact_version: undefined }, { ...fresh, fact_version: 2 },
    { ...fresh, is_current: false }, { ...fresh, case_id: 2 }], ai_crosscheck: [] })
  await h.state.fetchInference()
  late.resolve({ case_id: 1, fact_version: 1, tracks: [{ ...fresh, marker: 'OLD' }] })
  await first
  assert.equal(h.state.inferenceTracks.length, 1)
  assert.equal(h.state.inferenceTracks[0].marker, undefined)
  for (const response of [{ case_id: 2, fact_version: 1 }, { case_id: 1, fact_version: 2 }]) {
    h.api.getCaseInference = async () => ({ ...response, tracks: [{ ...fresh, marker: 'WRONG' }] })
    await h.state.fetchInference()
    assert.equal(h.state.inferenceTracks[0].marker, undefined)
  }
})

test('R04-08: mutation completing after route change cannot clear drafts or update B', async (t) => {
  const late = deferred()
  const h = view(t, 'CaseQaView', { api: { sendMessage: () => late.promise } })
  await settle()
  h.state.draftText = 'A message'
  const pending = h.state.submitMessage()
  await settle()
  h.route.params.caseId = '2'
  await settle()
  h.state.draftText = 'B draft'
  late.resolve({ case_id: 1, fact_version: 90 })
  await pending
  assert.equal(h.state.draftText, 'B draft')
  assert.equal(h.state.caseData.case_id, 2)
  assert.equal(h.workspace.activeCaseId, '2')
})

test('R04-08: conversation creation cannot send an A message through B after switching', async (t) => {
  const late = deferred()
  const h = view(t, 'CaseQaView', { api: {
    getCase: async (id) => caseSnapshot(Number(id), 1, { conversation_id: null }),
    createConversation: () => late.promise
  } })
  await settle()
  h.state.draftText = 'A message'
  const pending = h.state.submitMessage()
  h.route.params.caseId = '2'
  await settle()
  late.resolve({ conversation_id: 111 })
  await pending
  assert.equal(h.calls.filter((c) => c.name === 'sendMessage').length, 0)
  assert.equal(h.workspace.activeConversationId, null)
})

test('R04-14: every server event name refreshes; duplicate and wrong-case events do not', async (t) => {
  const h = view(t, 'CaseQaView')
  await settle()
  const source = h.sources.at(-1)
  const serverEvents = ['case_created', 'conversation_created', 'case_extracting', 'turn_completed',
    'building_clarification_required', 'fact_confirmed', 'crosscheck_completed',
    'crosscheck_completed_stale_version', 'case_draft', 'case_confirming_facts', 'case_asking',
    'case_inferring', 'case_report_ready', 'case_exported', 'case_field_reviewed', 'case_emergency']
  for (const [index, name] of serverEvents.entries()) {
    assert.ok(CASE_EVENT_NAMES.includes(name), `Missing server event ${name}`)
    const before = h.calls.filter((c) => c.name === 'getCase').length
    source.dispatch(name, { case_id: 1, fact_version: 1 }, String(index + 1))
    await settle()
    assert.equal(h.calls.filter((c) => c.name === 'getCase').length, before + 1, name)
    source.dispatch(name, { case_id: 1, fact_version: 1 }, String(index + 1))
    source.dispatch(name, { case_id: 2, fact_version: 1 }, '9999')
    await settle()
    assert.equal(h.calls.filter((c) => c.name === 'getCase').length, before + 1, name)
  }
})

test('R04-14: native reopen and snapshot_resync fetch snapshots even without business events', async (t) => {
  const h = view(t, 'CaseQaView')
  await settle()
  const source = h.sources.at(-1)
  source.onopen()
  await settle()
  source.readyState = 0
  source.onerror()
  assert.equal(h.state.sseState, 'reconnecting')
  h.api.getCase = async () => caseSnapshot(1, 5)
  source.onopen()
  await settle()
  assert.equal(h.state.factVersion, 5)
  h.api.getCase = async () => caseSnapshot(1, 6)
  source.dispatch('snapshot_resync', { case_id: 1 })
  await settle()
  assert.equal(h.state.factVersion, 6)
})

test('R04-14: higher-version event hides stale results before snapshot returns', async (t) => {
  const h = view(t, 'CaseQaView', { api: { getCase: async () => caseSnapshot(1, 1, {
    inference: [{ fact_version: 1, is_current: true }]
  }) } })
  await settle()
  const late = deferred()
  h.api.getCase = () => late.promise
  h.sources.at(-1).dispatch('fact_confirmed', { case_id: 1, fact_version: 2 }, '1')
  assert.equal(h.state.factVersion, 2)
  assert.equal(h.state.inferenceTracks.length, 0)
  assert.equal(h.state.latestTurn, null)
  late.resolve(caseSnapshot(1, 1))
  await settle()
  assert.equal(h.state.factVersion, 2)
  assert.equal(h.state.currentCase, null)
})

test('R04-15: refreshed damage and era facts restore full server enum options and typed unknowns', async (t) => {
  const definitions = [
    { question_id: 'q_damage_part', options: [{ value: '外墙', label: '外墙' }, { value: '屋面', label: '屋面' }],
      unknown_options: [{ value: '无法现场测得', label: '无法现场测得' }] },
    { question_id: 'q_build_year_era', options: ['1980年前', '2000年后'], unknown_options: ['不知道'] }
  ]
  const h = view(t, 'CaseQaView', { api: {
    getCase: async () => caseSnapshot(1, 8, { fact_question_definitions: definitions,
      facts: definitions.map((d) => ({ question_id: d.question_id, value: 'old', evidence_id: 'old-token' })) }),
    confirmFact: async () => ({ case_id: 1, fact_version: 9 })
  } })
  await settle()
  for (const [i, expected] of [['0', '屋面'], ['1', '2000年后']]) {
    const choices = h.state.factEditOptions(h.state.allFacts[i])
    assert.ok(choices.some((o) => o.value === expected))
    assert.ok(!choices.some((o) => o.value === '是'))
  }
  assert.equal(h.state.factEditOptions({ question_id: 'undefined' }).length, 0)
  await h.state.answerQuestion('q_damage_part', '屋面')
  const sent = h.calls.find((c) => c.name === 'confirmFact').args[1]
  assert.equal(sent.expected_fact_version, 8)
  assert.equal(sent.value, '屋面')
  assert.equal('evidence_id' in sent, false)
})

test('R04-15: per-fact options work when no top-level definition is returned', async (t) => {
  const h = view(t, 'CaseQaView')
  await settle()
  const choices = h.state.factEditOptions({ question_id: 'q_damage_part', options: ['外墙', '屋面'], unknown_options: ['不适用'] })
  assert.equal(choices.map((o) => o.value).join(','), '外墙,屋面,不适用')
})

test('R04-15: API client never forwards legacy evidence_id during fact correction', async (t) => {
  const original = globalThis.fetch
  t.after(() => { globalThis.fetch = original })
  let sent
  globalThis.fetch = async (_url, options) => {
    sent = JSON.parse(options.body)
    return new Response('{}', { headers: { 'content-type': 'application/json' } })
  }
  await api.confirmFact(1, { question_id: 'q_damage_part', value: '屋面', expected_fact_version: 8, evidence_id: 'old' })
  assert.equal('evidence_id' in sent, false)
})

test('R04-16: new neighbor choice navigates to independent selection without writing A', async (t) => {
  const h = view(t, 'CaseQaView')
  await settle()
  await h.state.submitClarification('new_case', '新建独立评估事项')
  assert.equal(h.navigation.at(-1).name, 'buildings')
  assert.equal(h.navigation.at(-1).query.newCase, '1')
  assert.equal(h.navigation.at(-1).query.excludeBuildingId, '1')
  assert.equal(h.calls.some((c) => ['sendMessage', 'createCase', 'confirmFact'].includes(c.name)), false)
  assert.equal(h.notifications.length, 0)
})

test('R04-16: independent selection never defaults to A and creates only the chosen B', async (t) => {
  const h = view(t, 'BuildingsView', { route: { query: { newCase: '1', excludeBuildingId: '1' } }, api: {
    listBuildings: async () => ({ items: [{ building_id: 1 }, { building_id: 2 }] }),
    getBuildingTimeline: async (id) => ({ building_id: id }),
    createCase: async () => ({ case_id: 20, conversation_id: 200, tracks: ['repair_fund'] })
  } })
  h.workspace.activeBuildingId = '1'
  await h.mount()
  assert.equal(h.state.selectedBuildingId, null)
  await h.state.startBuildingCase()
  assert.equal(h.calls.some((c) => c.name === 'createCase'), false)
  await h.state.selectBuilding({ building_id: 1 })
  assert.equal(h.state.selectedBuildingId, null)
  await h.state.selectBuilding({ building_id: 2, building_alias: 'B' })
  await h.state.startBuildingCase()
  assert.equal(h.calls.find((c) => c.name === 'createCase').args[0].building_id, 2)
  assert.equal(h.workspace.activeCaseId, '20')
  assert.equal(h.workspace.activeBuildingId, '2')
})

test('R04-08: building and track timeline requests cannot cross or roll back selection', async (t) => {
  const h = view(t, 'BuildingsView')
  const late = deferred()
  h.api.getBuildingTimeline = () => late.promise
  const a = h.state.selectBuilding({ building_id: 1 })
  h.api.getBuildingTimeline = async () => ({ building_id: 2, marker: 'B' })
  await h.state.selectBuilding({ building_id: 2 })
  late.resolve({ building_id: 1, marker: 'A' })
  await a
  assert.equal(h.state.timeline.marker, 'B')
  assert.equal(h.workspace.activeBuildingId, '2')
  const oldTrack = deferred()
  h.api.getBuildingTimeline = () => oldTrack.promise
  const repair = h.state.reloadTimeline()
  h.state.trackFilter = 'safety'
  h.api.getBuildingTimeline = async () => ({ building_id: 2, marker: 'safety' })
  await h.state.reloadTimeline()
  oldTrack.reject(new Error('late error'))
  await repair
  assert.equal(h.state.timeline.marker, 'safety')
  assert.equal(h.state.timelineError, '')
})

function revision(id, version = 8, status = 'ready', caseId = 1) {
  return { revision_id: id, revision_no: id, case_id: caseId, fact_version: version,
    job_status: status, report_json: { case_id: caseId, fact_version: version } }
}

test('R04-17: route turnId cannot enable freezing until current snapshot loads', async (t) => {
  const late = deferred()
  const h = view(t, 'ReportPreviewView', { route: { query: { turnId: '999' } }, api: { getCase: () => late.promise } })
  assert.equal(h.state.canFreezeRevision, false)
  assert.match(await h.render(), /<button[^>]*disabled[^>]*data-testid="freeze-revision-btn"/)
  await h.state.freezeNewRevision()
  assert.equal(h.calls.some((c) => c.name === 'createReportRevision'), false)
  late.resolve(caseSnapshot(1, 8))
  await settle()
  assert.equal(h.state.canFreezeRevision, true)
  assert.equal(h.state.activeTurnId, 108)
})

for (const mode of ['rule_only', 'rejected_unverified']) {
test(`R04-09 display: ${mode} retains catalog distribution with sample_count/note, never a formal tendency`, async (t) => {
  const h = view(t, 'CaseQaView', { api: {
    getCaseInference: async () => ({ case_id: 1, fact_version: 1, tracks: [{
      track: 'repair_fund', fact_version: 1, mode, sample_count: 12,
      sample_note: '目录记录，未经已评测检索链选取', n_eff: 999, tendency_grade: 'FORBIDDEN_GRADE',
      distribution: { eligible: 1 }
    }], ai_crosscheck: [] })
  } })
  await settle()
  const html = await h.render()
  assert.ok(html.includes('历史目录样本数：12'))
  assert.ok(html.includes('目录记录，未经已评测检索链选取'))
  assert.ok(html.includes('正式倾向未启用'))
  assert.ok(!html.includes('n_eff'))
  assert.ok(!html.includes('FORBIDDEN_GRADE'))
  assert.ok(html.includes('同机构历史目录样本分布（非正式倾向）'))
  assert.ok(html.includes('eligible'))
  assert.ok(html.includes('percentage="100"'))
})
}

test('R04-09 display: old diagnostics without sample_count and mismatched versions cannot supply distributions', async (t) => {
  const h = view(t, 'CaseQaView', { api: {
    getCaseInference: async () => ({ case_id: 1, fact_version: 1, tracks: [
      { track: 'repair_fund', fact_version: 1, mode: 'rule_only', n_eff: 99,
        distribution: { OLD_UNCOUNTED: 1 } },
      { track: 'safety', fact_version: 2, mode: 'rule_only', sample_count: 12,
        distribution: { WRONG_VERSION: 1 }, is_current: true }
    ], ai_crosscheck: [] })
  } })
  await settle()
  const html = await h.render()
  assert.ok(html.includes('历史目录样本数：未记录'))
  assert.ok(!html.includes('OLD_UNCOUNTED'))
  assert.ok(!html.includes('WRONG_VERSION'))
  assert.ok(!html.includes('data-testid="inference-distribution-'))
})

test('R04-17: initial load failure keeps freeze disabled', async (t) => {
  const h = view(t, 'ReportPreviewView', { api: { getCase: async () => { throw new Error('offline') } } })
  await settle()
  await h.state.freezeNewRevision()
  assert.equal(h.state.canFreezeRevision, false)
  assert.equal(h.calls.some((c) => c.name === 'createReportRevision'), false)
})

for (const mode of ['rule_only', 'rejected_unverified']) {
  test(`Report catalog: ${mode} preserves counted historical distribution without presenting a formal tendency`, async (t) => {
    const frozen = { case_id: 1, fact_version: 8, track_sections: [{
      track: 'repair_fund', diagnostic_mode: mode, sample_count: 12,
      sample_note: '合成目录样本，未经已评测检索链筛选', n_eff: 0, distribution: { eligible: 1 }
    }] }
    const h = view(t, 'ReportPreviewView', { api: {
      getCase: async () => caseSnapshot(1, 8, { report_revisions: [revision(1)] }),
      getReportRevision: async () => ({ ...revision(1), report_json: frozen })
    } })
    await settle()
    const html = await h.render()
    assert.ok(html.includes('历史目录样本数：12'))
    assert.ok(html.includes('合成目录样本，未经已评测检索链筛选'))
    assert.ok(html.includes('正式倾向未启用'))
    assert.ok(!html.includes('n_eff'))
    assert.ok(html.includes('同机构历史目录样本分布（非正式倾向）'))
    assert.ok(html.includes('eligible：100%'))
    assert.equal(frozen.track_sections[0].distribution.eligible, 1)
  })
}

test('Report catalog: old frozen report without sample_count is unknown, never inferred from n_eff', async (t) => {
  const h = view(t, 'ReportPreviewView', { api: {
    getCase: async () => caseSnapshot(1, 8, { report_revisions: [revision(1)] }),
    getReportRevision: async () => ({ ...revision(1), report_json: {
      track_sections: [{ track: 'repair_fund', n_eff: 77, distribution: { eligible: 1 } }]
    } })
  } })
  await settle()
  const html = await h.render()
  assert.ok(html.includes('历史目录样本数：未记录'))
  assert.ok(!html.includes('n_eff'))
  assert.ok(!html.includes('eligible'))
})

test('Report catalog: version belongs to the selected frozen revision; mismatched track versions are hidden', async (t) => {
  const h = view(t, 'ReportPreviewView', { api: {
    getCase: async () => caseSnapshot(1, 9, { report_revisions: [revision(1, 8)] }),
    getReportRevision: async () => ({ ...revision(1, 8), report_json: {
      case_id: 1, fact_version: 8, track_sections: [
        { track: 'repair_fund', fact_version: 8, diagnostic_mode: 'rule_only', sample_count: 12,
          distribution: { FROZEN_VERSION: 1 } },
        { track: 'safety', fact_version: 9, diagnostic_mode: 'rule_only', sample_count: 12,
          distribution: { WRONG_VERSION: 1 } }
      ]
    } })
  } })
  await settle()
  const html = await h.render()
  assert.ok(html.includes('FROZEN_VERSION：100%'))
  assert.ok(!html.includes('WRONG_VERSION'))
  assert.ok(!html.includes('data-testid="report-track-safety"'))
})

test('Report catalog: formal historical distributions retain their own n_eff presentation', async (t) => {
  const h = view(t, 'ReportPreviewView', { api: {
    getCase: async () => caseSnapshot(1, 8, { report_revisions: [revision(1)] }),
    getReportRevision: async () => ({ ...revision(1), report_json: {
      track_sections: [{ track: 'safety', diagnostic_mode: 'formal_backtest', backtest_status: 'verified',
        n_eff: 6, distribution: { historical_category: 0.75 } }]
    } })
  } })
  await settle()
  const html = await h.render()
  assert.ok(html.includes('n_eff=6'))
  assert.ok(html.includes('historical_category：75%'))
  assert.ok(!html.includes('历史目录样本数'))
})

test('Report rendering notice: no revision is not pending; actual pending revision still shows progress', async (t) => {
  const h = view(t, 'ReportPreviewView')
  assert.ok(!(await h.render()).includes('data-testid="render-pending-alert"'))
  await settle()
  const emptyHtml = await h.render()
  assert.ok(!emptyHtml.includes('data-testid="render-pending-alert"'))
  assert.ok(emptyHtml.includes('尚未生成冻结报告修订'))
  h.api.getCase = async () => caseSnapshot(1, 8, { report_revisions: [revision(1, 8, 'pending')] })
  h.api.getReportRevision = async () => revision(1, 8, 'pending')
  await h.state.loadCaseAndRevisions()
  assert.ok((await h.render()).includes('data-testid="render-pending-alert"'))
  h.api.getReportRevision = async () => revision(1, 8, 'ready')
  await h.state.fetchRevisionDetail(1)
  assert.ok(!(await h.render()).includes('data-testid="render-pending-alert"'))
})

test('G3: legacy S3 frozen JSON uses persisted revision metadata to verify its version', async (t) => {
  const legacy = { revision_id: 1, revision_no: 1, status: 'pending', template_version: 's3_repair_fund_v1',
    report_json: { case_id: 1, schema_version: 's3-report-v1' } }
  const h = view(t, 'ReportPreviewView', { api: {
    getCase: async () => caseSnapshot(1, 8),
    createReportRevision: async () => legacy,
    getReportRevision: async () => ({ ...revision(1), report_json: legacy.report_json })
  } })
  await settle()
  await h.state.freezeNewRevision()
  assert.equal(h.state.activeRevision.revision_id, 1)
  assert.equal(h.state.activeRevision.fact_version, 8)
  assert.equal(h.state.jobStatus, 'ready')
  validateCreatedRevision({ status: 202, request: { expected_fact_version: 8 },
    revision: legacy, caseId: 1, detail: revision(1) })
  assert.throws(() => validateCreatedRevision({ status: 202, request: { expected_fact_version: 8 },
    revision: legacy, caseId: 1, detail: revision(1, 7) }), /version/)
  h.api.getReportRevision = async () => revision(2, 7)
  h.api.createReportRevision = async () => ({ ...legacy, revision_id: 2, revision_no: 2 })
  await h.state.freezeNewRevision()
  assert.equal(h.state.activeRevision.revision_id, 1)
  assert.match(h.state.actionError, /不匹配/)
})

test('R04-17: freeze uses v8 and binds new revision while old ready poll arrives late', async (t) => {
  const h = view(t, 'ReportPreviewView', { api: {
    getCase: async () => caseSnapshot(1, 8, { report_revisions: [revision(1)] }),
    getReportRevision: async (id) => revision(id),
    createReportRevision: async () => ({ revision_id: 2, revision_no: 2, status: 'pending',
      report_json: { case_id: 1, fact_version: 8 } })
  } })
  await settle()
  const oldPoll = deferred(), newPoll = deferred()
  h.api.getReportRevision = (id) => id === 1 ? oldPoll.promise : newPoll.promise
  const old = h.state.fetchRevisionDetail(1)
  const freeze = h.state.freezeNewRevision()
  await settle()
  assert.equal(h.calls.find((c) => c.name === 'createReportRevision').args[1].expected_fact_version, 8)
  assert.equal(h.state.selectedRevisionId, 2)
  assert.equal(h.state.jobStatus, 'pending')
  oldPoll.resolve(revision(1))
  await old
  assert.equal(h.state.activeRevision.revision_id, 2)
  assert.equal(h.state.jobStatus, 'pending')
  newPoll.resolve(revision(2))
  await freeze
  assert.equal(h.state.activeRevision.revision_id, 2)
  assert.equal(h.state.jobStatus, 'ready')
})

test('R04-17: 409 freeze exposes error even when an existing revision is ready', async (t) => {
  const h = view(t, 'ReportPreviewView', { api: {
    getCase: async () => caseSnapshot(1, 8, { report_revisions: [revision(1)] }),
    getReportRevision: async () => revision(1),
    createReportRevision: async () => { throw new ApiError(409, 'version conflict') }
  } })
  await settle()
  await h.state.freezeNewRevision()
  assert.equal(h.state.actionError, 'version conflict')
  assert.equal(h.state.selectedRevisionId, 1)
  assert.equal(h.notifications.some((n) => n.kind === 'success'), false)
})

test('R04-17 E2E binding: 409 and reused revision fail; old ready never satisfies a new POST', (t) => {
  const original = globalThis.document
  t.after(() => { globalThis.document = original })
  const tag = { textContent: '已就绪 (ready)', dataset: { revisionId: '1', revisionNo: '1' } }
  const button = { disabled: false }
  globalThis.document = { querySelector: (selector) => selector.includes('render-status') ? tag : button }
  const request = { expected_fact_version: 8 }
  const fresh = { revision_id: 2, revision_no: 2, report_json: { case_id: 1, fact_version: 8 } }
  const previous = { revision_id: 1, revision_no: 1 }
  assert.throws(() => validateCreatedRevision({ status: 409, request, revision: fresh, caseId: 1, previous }), /202/)
  assert.throws(() => validateCreatedRevision({ status: 202, request, revision: { ...fresh, revision_id: 1 },
    caseId: 1, previous }), /reused/)
  validateCreatedRevision({ status: 202, request, revision: fresh, caseId: 1, previous })
  const identity = { revisionId: fresh.revision_id, revisionNo: fresh.revision_no }
  assert.equal(isCreatedRevisionReady(identity), false)
  tag.dataset = { revisionId: '2', revisionNo: '2' }
  button.disabled = true
  assert.equal(isCreatedRevisionReady(identity), false)
  button.disabled = false
  assert.equal(isCreatedRevisionReady(identity), true)
})

test('R04-17: report route changes discard prior case snapshot and revision detail', async (t) => {
  const late = deferred()
  const h = view(t, 'ReportPreviewView', { api: {
    getCase: async (id) => caseSnapshot(Number(id), 8, { report_revisions: id === '1' ? [revision(1)] : [] }),
    getReportRevision: () => late.promise
  } })
  await settle()
  h.route.params.caseId = '2'
  await settle()
  late.resolve(revision(1))
  await settle()
  assert.equal(h.state.caseData.case_id, 2)
  assert.equal(h.state.activeRevision, null)
  assert.equal(h.workspace.activeCaseId, '2')
})

test('R04-08: closed evidence drawer cannot be repopulated by late evidence', async (t) => {
  const late = deferred()
  const h = harness('components/EvidenceDrawer.vue', { props: { modelValue: true, caseId: 1, evidenceId: 'A' },
    api: { getEvidence: () => late.promise } })
  t.after(() => h.dispose())
  h.props.modelValue = false
  h.props.caseId = 2
  late.resolve({ evidence_id: 'A', kind: 'case_fact' })
  await settle()
  assert.equal(h.state.evidence, null)
})
