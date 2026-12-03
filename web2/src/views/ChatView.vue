<template>
  <div class="chat-page">
    <header class="chat-topbar">
      <button type="button" class="icon-button menu-button" title="打开导航" @click="uiStore.toggleSidebar()">
        <el-icon :size="18"><Menu /></el-icon>
      </button>

      <div class="topbar-copy">
        <div class="topbar-title">
          <h1>{{ headerTitle }}</h1>
          <span
            v-if="currentCase"
            class="status-pill"
            :class="`is-${statusTone(currentCase.status)}`"
          >{{ statusLabel(currentCase.status) }}</span>
        </div>
        <p class="topbar-sub">{{ headerSubtitle }}</p>
      </div>

      <div class="topbar-actions">
        <button
          v-if="caseId"
          type="button"
          class="icon-button"
          title="刷新"
          @click="loadCase()"
        >
          <el-icon :size="16"><Refresh /></el-icon>
        </button>
        <button
          v-if="caseId"
          type="button"
          class="rules-toggle"
          title="历史档案与依据"
          @click="showRules"
        >
          <el-icon :size="15"><DataLine /></el-icon>
          <span>历史档案与依据</span>
        </button>
      </div>
    </header>

    <div class="chat-body">
      <section class="chat-main">
        <div ref="scrollEl" class="chat-scroll">
          <WelcomeView v-if="!caseId" :starting="starting" @start="startCase" />

          <template v-else>
            <div v-if="pageLoading && !currentCase" class="state-block">
              <div class="skeleton-line is-wide" />
              <div class="skeleton-line" />
              <div class="skeleton-line is-short" />
            </div>

            <div v-else-if="pageError" class="state-block error-block">
              <p class="state-title">暂时无法加载这个评估事项</p>
              <p class="state-message">{{ pageError }}</p>
              <button type="button" class="retry-button" @click="loadCase()">重新加载</button>
            </div>

            <div v-else class="chat-content">
              <ChatMessage
                v-if="!transcript.length"
                :message="introMessage"
                :collapsed="false"
              />

              <ChatMessage
                v-for="item in transcript"
                :key="item.key"
                :message="item"
                :collapsed="item.role !== 'user' && item.role !== 'selection' && item.key !== latestAssistantKey"
              />

              <ChatMessage
                v-if="pendingSelection"
                :message="pendingSelection"
                :collapsed="false"
              />

              <QuestionCard
                v-if="clarificationQuestion"
                :question="clarificationQuestion"
                :total="1"
                :busy="confirming || sending"
                @answer="answerClarification"
              />

              <QuestionCard
                v-else-if="currentQuestion"
                :question="currentQuestion"
                :total="pendingQuestions.length"
                :busy="confirming || sending"
                @answer="answerQuestion"
              />

              <ConclusionCard
                v-if="conclusion"
                :conclusion="conclusion"
                @show-rules="showRules"
              />

              <div v-if="sending || confirming" class="typing-row">
                <span class="avatar avatar-assistant">
                  <el-icon :size="15"><OfficeBuilding /></el-icon>
                </span>
                <span class="typing-dots"><i /><i /><i /></span>
                <span class="typing-text">{{ confirming ? '正在记录并更新规则结论…' : '正在核查…' }}</span>
              </div>
            </div>
          </template>
        </div>

        <ChatComposer
          v-if="caseId && currentCase && !pageError"
          :sending="sending || confirming"
          :has-question="Boolean(currentQuestion || clarificationQuestion)"
          @send="(text) => sendMessage(text)"
        />
      </section>

      <RulesPanel
        v-if="caseId && currentCase"
        class="rules-desk"
        :case-id="caseId"
        :facts="facts"
        :tracks="inferenceTracks"
        :neighbor-references="neighborReferences"
        :clauses="clauses"
        :plan-meta="planMeta"
        :question-basis="questionBasis"
        :history-items="historyItems"
        :history-events="historyEvents"
        :history-summary="historySummary"
        :has-pending-questions="Boolean(currentQuestion || clarificationQuestion)"
        :highlight="uiStore.rulesHighlight"
      />
    </div>

    <el-drawer
      v-model="uiStore.rulesOpen"
      direction="rtl"
      :size="drawerSize"
      :with-header="false"
      class="rules-drawer"
      append-to-body
    >
      <RulesPanel
        :case-id="caseId"
        :facts="facts"
        :tracks="inferenceTracks"
        :neighbor-references="neighborReferences"
        :clauses="clauses"
        :plan-meta="planMeta"
        :question-basis="questionBasis"
        :history-items="historyItems"
        :history-events="historyEvents"
        :history-summary="historySummary"
        :has-pending-questions="Boolean(currentQuestion || clarificationQuestion)"
        :highlight="false"
      />
    </el-drawer>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  DataLine,
  Menu,
  OfficeBuilding,
  Refresh
} from '@element-plus/icons-vue'
import { api, ApiError, newUuid } from '@/api/client'
import { createRequestScope, matchesCase } from '@/api/requestScope'
import { useAuthStore } from '@/stores/auth'
import { useUiStore } from '@/stores/ui'
import { useWorkspaceStore } from '@/stores/workspace'
import {
  cleanConclusionLines,
  dedupeStrings,
  statusLabel,
  statusTone,
  trackLabel
} from '@/utils/format'
import WelcomeView from '@/components/WelcomeView.vue'
import ChatMessage from '@/components/ChatMessage.vue'
import QuestionCard from '@/components/QuestionCard.vue'
import ConclusionCard from '@/components/ConclusionCard.vue'
import ChatComposer from '@/components/ChatComposer.vue'
import RulesPanel from '@/components/RulesPanel.vue'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const uiStore = useUiStore()
const workspaceStore = useWorkspaceStore()

const caseId = computed(() => (route.params.caseId ? String(route.params.caseId) : ''))
const requests = createRequestScope(() => caseId.value)

const caseData = ref(null)
const pageLoading = ref(false)
const pageError = ref('')
const sending = ref(false)
const confirming = ref(false)
const starting = ref(false)
const scrollEl = ref(null)
const answerRecords = ref([])
const pendingSelection = ref(null)
const timelineEvents = ref([])
const viewportWidth = ref(typeof window !== 'undefined' ? window.innerWidth : 1440)

const currentCase = computed(() =>
  caseData.value && matchesCase(caseData.value, caseId.value) ? caseData.value : null
)
const latestTurn = computed(() => currentCase.value?.latest_turn || null)
const messages = computed(() =>
  Array.isArray(currentCase.value?.messages) ? currentCase.value.messages : []
)
const pendingQuestions = computed(() => {
  const fromTurn = latestTurn.value?.questions
  if (Array.isArray(fromTurn) && fromTurn.length) return fromTurn
  const fallback = currentCase.value?.pending_questions
  return Array.isArray(fallback) ? fallback : []
})
const currentQuestion = computed(() => pendingQuestions.value[0] || null)
const pendingClarification = computed(() => {
  const value =
    latestTurn.value?.pending_building_clarification ||
    currentCase.value?.pending_building_clarification
  if (!value || typeof value !== 'object') return null
  if (value.status === 'resolved') return null
  return value
})
const clarificationQuestion = computed(() => {
  const value = pendingClarification.value
  if (!value) return null
  const options = (Array.isArray(value.options) ? value.options : []).map((option) => ({
    value: option.value ?? option.intent,
    label: option.label || option.value || option.intent
  }))
  return {
    question_id: '__building_clarification__',
    prompt: value.prompt || '请确认您提及的其他楼幢是作为对比参考，还是新建独立评估事项。',
    why_asked: '检测到提及其他楼幢；在您确认前，系统不会把该楼情况写入任一楼幢的事实表。',
    clause_ref: '评估对象隔离规则',
    options
  }
})
const facts = computed(() =>
  (Array.isArray(currentCase.value?.facts) ? currentCase.value.facts : [])
    .filter((fact) => fact.verify_status !== 'superseded')
)
const inferenceTracks = computed(() => {
  const fromCase = currentCase.value?.inference
  if (Array.isArray(fromCase) && fromCase.length) return fromCase
  return Array.isArray(latestTurn.value?.inference) ? latestTurn.value.inference : []
})
const neighborReferences = computed(() => {
  const fromCase = currentCase.value?.neighbor_references
  if (Array.isArray(fromCase) && fromCase.length) return fromCase
  return Array.isArray(latestTurn.value?.neighbor_references)
    ? latestTurn.value.neighbor_references
    : []
})
const clauses = computed(() =>
  (Array.isArray(latestTurn.value?.evidence) ? latestTurn.value.evidence : [])
    .filter((item) => item.kind === 'clause')
)
const planMeta = computed(() => latestTurn.value?.question_plan_meta || null)
const historySection = computed(() => latestTurn.value?.sections_preview?.history_playback || null)
const historyItems = computed(() =>
  Array.isArray(historySection.value?.items) ? historySection.value.items : []
)
const historyEvents = computed(() => {
  const fromTurn = historySection.value?.events
  if (Array.isArray(fromTurn) && fromTurn.length) return fromTurn
  return timelineEvents.value
})
const historySummary = computed(() => historySection.value?.summary || '')

const headerTitle = computed(() => {
  if (!caseId.value) return '新建评估'
  return currentCase.value?.display_name || currentCase.value?.short_alias || currentCase.value?.building_alias || '评估对话'
})
const headerSubtitle = computed(() => {
  if (!caseId.value) return '直接输入楼幢编号与现场情况'
  if (!currentCase.value) return '正在加载评估事项…'
  return currentCase.value.building_alias || currentCase.value.display_name || ''
})
const drawerSize = computed(() => (viewportWidth.value < 640 ? '92%' : '380px'))
const introMessage = {
  role: 'assistant',
  content: '评估事项已建立。请描述现场情况，或直接点击下方快捷问题开始；我会逐项确认关键事实，再给出评估结论。',
  created_at: null
}

const transcript = computed(() => {
  const byMessage = new Map()
  for (const answer of answerRecords.value) {
    const key = String(answer.beforeMessageId ?? '')
    if (!byMessage.has(key)) byMessage.set(key, [])
    byMessage.get(key).push(answer)
  }

  const used = new Set()
  const items = []
  for (const message of messages.value) {
    const key = String(message.message_id)
    for (const answer of byMessage.get(key) || []) {
      used.add(answer.id)
      items.push({
        role: 'selection',
        key: `answer-${answer.id}`,
        label: answer.label,
        at: answer.at
      })
    }
    items.push({ ...message, key: `message-${message.message_id}` })
  }
  for (const answer of answerRecords.value) {
    if (used.has(answer.id)) continue
    items.push({
      role: 'selection',
      key: `answer-${answer.id}`,
      label: answer.label,
      at: answer.at
    })
  }
  return items
})

const latestAssistantKey = computed(() => {
  for (let index = transcript.value.length - 1; index >= 0; index -= 1) {
    const role = transcript.value[index].role
    if (role === 'assistant' || role === 'system') return transcript.value[index].key
  }
  return null
})

const questionBasis = computed(() => {
  const seen = new Set()
  const basis = []
  const push = (clauseRef, prompt, whyAsked) => {
    const ref = String(clauseRef || '').trim()
    if (!ref || seen.has(ref)) return
    seen.add(ref)
    basis.push({
      key: ref,
      clauseRef: ref,
      prompt: prompt || '本轮追问依据',
      whyAsked: whyAsked || ''
    })
  }

  if (currentQuestion.value?.clause_ref) {
    push(
      currentQuestion.value.clause_ref,
      currentQuestion.value.prompt,
      currentQuestion.value.why_asked
    )
  }

  // 服务端事实定义可跨浏览器恢复追问依据，不依赖本机 localStorage。
  const definitions = Array.isArray(currentCase.value?.fact_question_definitions)
    ? currentCase.value.fact_question_definitions
    : []
  for (const fact of [...facts.value].reverse()) {
    if (!fact.question_id) continue
    const definition = definitions.find((item) => item.question_id === fact.question_id)
    if (!definition?.clause_ref) continue
    push(definition.clause_ref, definition.prompt || fact.label, definition.why_asked)
  }

  for (const answer of [...answerRecords.value].slice(-8).reverse()) {
    push(answer.clauseRef, answer.prompt, answer.whyAsked)
  }
  return basis.slice(0, 6)
})

const conclusion = computed(() => {
  const turn = latestTurn.value
  if (!turn) return null
  if (pendingQuestions.value.length || clarificationQuestion.value) return null
  if (turn.status === 'asking') return null
  if (sending.value || confirming.value) return null
  if (turn.intent === 'history_playback') return null
  if (['needs_clarification', 'out_of_scope', 'out_of_scope_old_standard'].includes(turn.status)) {
    return null
  }
  const emergency = Boolean(turn.emergency_active || currentCase.value?.emergency_active)
  if (!facts.value.length && !emergency) return null

  const risk = turn.sections_preview?.risk_and_gaps || {}
  const conclusionLines = cleanConclusionLines(risk.conclusions || [])
  const trackLines = inferenceTracks.value
    .map((track) => track.reason_detail)
    .filter(Boolean)
  const lines = dedupeStrings([...conclusionLines, ...trackLines])

  const excel = turn.sections_preview?.excel_conclusion || null
  let headline = excel?.conclusion_name || lines[0] || ''
  if (!headline) headline = '本轮问答已记录，请结合右侧历史档案与待核查清单继续研判。'

  const missing = Array.isArray(risk.missing_materials) ? risk.missing_materials : []
  const sampleCount = inferenceTracks.value.reduce(
    (sum, track) => sum + (Number(track.sample_count) || 0),
    0
  ) || neighborReferences.value.length
  const basisCount = clauses.value.length || questionBasis.value.length || historyItems.value.length

  return {
    headline,
    lines: excel ? lines.filter((line) => line !== headline) : lines.filter((line) => line !== headline),
    excel,
    missing,
    emergency: false,
    basis: `已确认事实 ${facts.value.length} 项 · 历史样本 ${sampleCount} 条 · 判断依据 ${basisCount} 条`,
    tracks: inferenceTracks.value.map((track) => track.track),
    statusText: turn.intent === 'history_playback'
      ? '基于历史档案回放'
      : excel
        ? `初步研判参考（${excel.severity_badge || '供现场复核'}）`
        : '基于已确认事实与规则核查'
  }
})

function answersStorageKey(id) {
  return `hskb-web2-answers:${id}`
}

function readAnswerRecords(id) {
  if (!id) return []
  try {
    const raw = localStorage.getItem(answersStorageKey(id))
    const parsed = JSON.parse(raw || '[]')
    return Array.isArray(parsed) ? parsed.filter((item) => item && item.id) : []
  } catch {
    return []
  }
}

function saveAnswerRecord(record, id) {
  answerRecords.value = [...answerRecords.value, record]
  try {
    localStorage.setItem(answersStorageKey(id), JSON.stringify(answerRecords.value))
  } catch {
    // 浏览器禁用存储时保持内存态即可
  }
}

function scrollToBottom(force = false) {
  const element = scrollEl.value
  if (!element) return
  const distance = element.scrollHeight - element.scrollTop - element.clientHeight
  if (!force && distance > 220) return
  element.scrollTo({ top: element.scrollHeight, behavior: force ? 'smooth' : 'auto' })
}

function handleApiError(error) {
  if (error instanceof ApiError && error.status === 409) {
    ElMessage.warning(error.message || '事实版本已更新，已刷新最新对话')
    loadCase({ silent: true })
    return
  }
  ElMessage.error(error?.message || '操作失败，请稍后重试')
}

async function loadCase({ silent = false } = {}) {
  if (!caseId.value) {
    caseData.value = null
    return
  }
  const request = requests.begin('case')
  if (!silent) pageLoading.value = true
  pageError.value = ''
  try {
    await authStore.ensure()
    if (!authStore.isAuthenticated) {
      throw new Error(authStore.error || '未连接到后端服务')
    }
    const data = await api.getCase(caseId.value)
    if (!requests.current(request)) return
    if (!matchesCase(data, caseId.value)) return
    caseData.value = data
    answerRecords.value = readAnswerRecords(caseId.value)
    workspaceStore.rememberCase({
      caseId: data.case_id,
      conversationId: data.conversation_id,
      buildingId: data.building_id,
      buildingAlias: data.display_name || data.short_alias || data.building_alias,
      tracks: data.tracks,
      status: data.status,
      updatedAt: data.updated_at
    })
    if (data.capabilities) authStore.mergeCapabilities(data.capabilities)
    const turnEvents = data?.latest_turn?.sections_preview?.history_playback?.events
    if (data?.building_id && (!Array.isArray(turnEvents) || !turnEvents.length)) {
      try {
        const tl = await api.getBuildingTimeline(data.building_id)
        if (!requests.current(request)) return
        const all = [
          ...(Array.isArray(tl?.known_date_events) ? tl.known_date_events : []),
          ...(Array.isArray(tl?.unknown_date_events) ? tl.unknown_date_events : [])
        ]
        timelineEvents.value = all.map((ev) => {
          const cells = Object.fromEntries(
            (Array.isArray(ev.cell_citations) ? ev.cell_citations : []).map((c) => [c.col_letter, c])
          )
          const basisList = ev.editions_raw?.length ? ev.editions_raw : (ev.editions || [])
          return {
            event_key: ev.event_key,
            detection_date: ev.detection_date,
            date_label: ev.detection_date || '日期未知',
            date_unknown: Boolean(ev.date_unknown || !ev.detection_date),
            track: ev.track,
            damage_desc: ev.damage_desc || cells.AD?.value || '',
            project_type: ev.project_type || cells.AK?.value || '',
            appraisal_name: ev.appraisal_name || cells.M?.value || '',
            appraisal_type: ev.appraisal_type || cells.L?.value || '',
            basis_list: basisList,
            basis_text: basisList.join('、') || String(cells.H?.value || ''),
            conclusion_raw: ev.conclusion_raw || ev.grade_raw || '',
            conclusion_name: String(cells.AF?.value || cells.BH?.value || cells.BR?.value || ev.grade_raw || ''),
            grade_raw: ev.grade_raw || '',
            suggestion: ev.suggestion || String(cells.C?.value || ''),
            check_rating_result: String(cells.AH?.value || ''),
            cell_citations: ev.cell_citations || []
          }
        })
      } catch {
        timelineEvents.value = []
      }
    } else {
      timelineEvents.value = []
    }
    await nextTick()
    scrollToBottom(true)
  } catch (error) {
    if (!requests.current(request)) return
    pageError.value = error?.message || '无法加载评估事项'
  } finally {
    if (requests.current(request)) pageLoading.value = false
  }
}

async function sendMessage(text, { clarificationChoice = null } = {}) {
  const trimmed = String(text || '').trim()
  if (!trimmed || sending.value || confirming.value || !caseId.value) return
  const request = requests.capture()
  sending.value = true
  try {
    await authStore.ensure()
    const data = currentCase.value
    if (!data) return
    let conversationId = data.conversation_id
    if (!conversationId) {
      const conversation = await api.createConversation(caseId.value)
      if (!requests.matches(request)) return
      conversationId = conversation.conversation_id
      data.conversation_id = conversationId
    }
    await api.sendMessage(conversationId, {
      client_msg_id: newUuid(),
      intent: 'auto',
      text: trimmed,
      expected_fact_version: data.fact_version,
      ...(clarificationChoice ? { clarification_choice: clarificationChoice } : {})
    })
    if (!requests.matches(request)) return
    await loadCase({ silent: true })
    await nextTick()
    scrollToBottom(true)
  } catch (error) {
    handleApiError(error)
  } finally {
    if (requests.matches(request)) sending.value = false
  }
}

async function answerClarification(question, option) {
  if (!option?.value) return
  await sendMessage(option.label || option.value, { clarificationChoice: option.value })
}

async function answerQuestion(question, option) {
  if (!question || !option || confirming.value || sending.value || !currentCase.value) return
  const request = requests.capture()
  const data = currentCase.value
  const record = {
    id: newUuid(),
    questionId: question.question_id,
    prompt: question.prompt,
    label: option.label,
    clauseRef: question.clause_ref || '',
    whyAsked: question.why_asked || '',
    at: new Date().toISOString()
  }
  pendingSelection.value = {
    ...record,
    role: 'selection',
    key: `pending-${record.id}`
  }
  confirming.value = true
  try {
    const turn = await api.confirmFact(caseId.value, {
      question_id: question.question_id,
      value: option.value,
      expected_fact_version: data.fact_version,
      conversation_id: data.conversation_id || undefined
    })
    if (!requests.matches(request)) return
    pendingSelection.value = null
    saveAnswerRecord(
      { ...record, beforeMessageId: String(turn.message_id), factVersion: turn.fact_version },
      caseId.value
    )
    await loadCase({ silent: true })
    await nextTick()
    scrollToBottom(true)
  } catch (error) {
    handleApiError(error)
  } finally {
    pendingSelection.value = null
    if (requests.matches(request)) confirming.value = false
  }
}

async function startCase(payload) {
  if (starting.value) return
  starting.value = true
  const tracks = Array.isArray(payload?.tracks) && payload.tracks.length
    ? payload.tracks
    : ['repair_fund']
  const description = String(payload?.description || '').trim()
  const firstIntent = payload?.intent || 'new_case'
  try {
    await authStore.ensure()
    if (!authStore.isAuthenticated) {
      throw new Error(authStore.error || '未连接到后端服务')
    }
    const created = await api.createCase({
      building_id: payload?.building?.building_id ?? null,
      tracks,
      case_mode: firstIntent === 'history_playback' ? 'history_playback' : 'new_case',
      initial_description: description,
      purpose_ambiguous: Boolean(payload?.purposeAmbiguous),
      initial_purpose: payload?.initialPurpose || null
    })
    workspaceStore.rememberCase({
      caseId: created.case_id,
      buildingId: created.building_id,
      buildingAlias: created.display_name || created.short_alias || created.building_alias,
      tracks: created.tracks,
      status: created.status
    })

    try {
      const conversation = await api.createConversation(created.case_id)
      const firstText = description ||
        `请开始本次房屋安全评估（${tracks.map(trackLabel).join(' / ')}），并按必核问题逐项确认。`
      await api.sendMessage(conversation.conversation_id, {
        client_msg_id: newUuid(),
        intent: firstIntent,
        text: firstText,
        expected_fact_version: conversation.fact_version
      })
    } catch (error) {
      ElMessage.warning(error?.message || '评估已建立，可在对话中继续首轮问答')
    }

    await router.push({ name: 'case-chat', params: { caseId: String(created.case_id) } })
  } catch (error) {
    ElMessage.error(error?.message || '建立评估失败')
  } finally {
    starting.value = false
  }
}

function showRules() {
  if (uiStore.rulesOpen) {
    uiStore.closeRules()
    return
  }
  uiStore.openRules()
}

function onResize() {
  viewportWidth.value = window.innerWidth
}

watch(
  [
    () => transcript.value.length,
    () => currentQuestion.value?.question_id || '',
    () => conclusion.value?.headline || ''
  ],
  async () => {
    await nextTick()
    scrollToBottom(true)
  }
)

watch(
  () => route.params.caseId,
  () => {
    requests.invalidate()
    caseData.value = null
    pageError.value = ''
    answerRecords.value = []
    timelineEvents.value = []
    pendingSelection.value = null
    sending.value = false
    confirming.value = false
    if (caseId.value) loadCase()
  },
  { immediate: true }
)

onMounted(() => {
  window.addEventListener('resize', onResize)
  authStore.ensure()
})

onBeforeUnmount(() => {
  requests.invalidate()
  window.removeEventListener('resize', onResize)
})
</script>

<style scoped>
.chat-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: #ffffff;
}

.chat-topbar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
  height: 64px;
  padding: 0 20px;
  border-bottom: 1px solid var(--border-color);
  background: rgba(255, 255, 255, 0.94);
  backdrop-filter: blur(10px);
}

.menu-button {
  display: none;
}

.icon-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  flex-shrink: 0;
  border-radius: 8px;
  color: var(--text-muted);
  transition: background 0.15s ease, color 0.15s ease;
}

.icon-button:hover {
  background: var(--bg-subtle);
  color: var(--text-primary);
}

.topbar-copy {
  flex: 1;
  min-width: 0;
}

.topbar-title {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.topbar-title h1 {
  margin: 0;
  overflow: hidden;
  color: var(--text-primary);
  font-size: 15px;
  font-weight: 700;
  letter-spacing: -0.005em;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-pill {
  flex-shrink: 0;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 10px;
  font-weight: 600;
  line-height: 1.6;
}

.status-pill.is-active {
  background: #eaf1ff;
  color: #3659c9;
}

.status-pill.is-pending {
  background: #fff6e8;
  color: #a96c12;
}

.status-pill.is-done {
  background: #eaf8ef;
  color: #26804a;
}

.status-pill.is-danger {
  background: #fdecec;
  color: #b53232;
}

.status-pill.is-muted {
  background: #f0f1f4;
  color: #7f8591;
}

.topbar-sub {
  margin: 1px 0 0;
  overflow: hidden;
  color: var(--text-muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.topbar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.rules-toggle {
  display: none;
  align-items: center;
  gap: 5px;
  padding: 6px 10px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  color: var(--text-secondary);
  font-size: 11.5px;
  white-space: nowrap;
}

.rules-toggle:hover {
  border-color: #c9d3f2;
  background: #fbfcff;
  color: var(--brand-primary);
}

.chat-body {
  display: flex;
  flex: 1;
  min-height: 0;
}

.chat-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.chat-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scroll-behavior: smooth;
}

.chat-content {
  width: 100%;
  max-width: 860px;
  margin: 0 auto;
  padding: 26px 24px 6px;
}

.rules-desk {
  height: 100%;
}

.state-block {
  width: 100%;
  max-width: 860px;
  margin: 0 auto;
  padding: 48px 24px;
}

.skeleton-line {
  height: 13px;
  margin: 12px 0;
  border-radius: 999px;
  background: linear-gradient(90deg, #f1f2f5 25%, #e8e9ee 37%, #f1f2f5 63%);
  background-size: 400% 100%;
  animation: shimmer 1.4s ease infinite;
}

.skeleton-line.is-wide {
  width: 78%;
}

.skeleton-line.is-short {
  width: 44%;
}

@keyframes shimmer {
  0% { background-position: 100% 50%; }
  100% { background-position: 0 50%; }
}

.error-block {
  padding-top: 64px;
  text-align: center;
}

.state-title {
  margin: 0 0 4px;
  color: var(--text-primary);
  font-size: 15px;
  font-weight: 600;
}

.state-message {
  margin: 0 0 14px;
  color: var(--text-muted);
  font-size: 12.5px;
}

.retry-button {
  padding: 7px 16px;
  border: 1px solid #d7dae3;
  border-radius: 9px;
  background: #ffffff;
  color: var(--text-secondary);
  font-size: 12.5px;
}

.retry-button:hover {
  border-color: var(--brand-primary);
  color: var(--brand-primary);
}

.typing-row {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 10px 0 18px;
}

.avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  flex-shrink: 0;
  border-radius: 9px;
}

.avatar-assistant {
  background: linear-gradient(145deg, #5b78ff, #3d5bf0);
  color: #ffffff;
  box-shadow: 0 4px 10px rgba(77, 107, 254, 0.18);
}

.typing-dots {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.typing-dots i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #aebad9;
  animation: blink 1.2s infinite ease-in-out;
}

.typing-dots i:nth-child(2) {
  animation-delay: 0.16s;
}

.typing-dots i:nth-child(3) {
  animation-delay: 0.32s;
}

@keyframes blink {
  0%, 80%, 100% { opacity: 0.35; transform: translateY(0); }
  40% { opacity: 1; transform: translateY(-2px); }
}

.typing-text {
  color: var(--text-muted);
  font-size: 11.5px;
}

@media (max-width: 1199px) {
  .rules-desk {
    display: none;
  }

  .rules-toggle {
    display: inline-flex;
  }
}

@media (max-width: 900px) {
  .menu-button {
    display: inline-flex;
  }

  .chat-topbar {
    height: 58px;
    padding: 0 12px;
  }

  .topbar-actions {
    gap: 2px;
  }
}

@media (max-width: 640px) {
  .chat-content {
    padding: 18px 14px 4px;
  }

  .topbar-title h1 {
    font-size: 14px;
  }

  .topbar-sub {
    font-size: 10.5px;
  }

  .rules-toggle span {
    display: none;
  }

  .state-block {
    padding: 32px 16px;
  }
}
</style>
