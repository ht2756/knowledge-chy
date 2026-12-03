<template>
  <div class="welcome">
    <div v-if="!pendingText" class="welcome-head">
      <div class="welcome-mark">
        <el-icon :size="26"><OfficeBuilding /></el-icon>
      </div>
      <h1>直接描述楼幢编号与现场情况</h1>
      <p>自动匹配楼幢与历史档案，在对话中逐步确认后给出研判参考。</p>
    </div>

    <div v-if="pendingText" class="welcome-thread">
      <div class="user-row">
        <div class="user-bubble">{{ pendingText }}</div>
        <span class="avatar avatar-user">你</span>
      </div>

      <div class="assistant-row">
        <span class="avatar avatar-assistant">
          <el-icon :size="15"><OfficeBuilding /></el-icon>
        </span>
        <div class="assistant-body">
          <div class="assistant-meta">
            <span class="author">评估助手</span>
            <span class="time">正在处理</span>
          </div>

          <template v-if="state === 'resolving'">
            <div class="typing-line">
              <span class="typing-dots"><i /><i /><i /></span>
              <span>正在匹配楼幢并准备评估…</span>
            </div>
          </template>

          <template v-else-if="state === 'choose'">
            <p class="assistant-text">
              找到 {{ matches.length }} 栋可能的楼幢，请选择本次评估对象：
            </p>
            <div class="building-options">
              <button
                v-for="building in matches"
                :key="building.building_id"
                type="button"
                class="building-option"
                @click="startWith(building)"
              >
                <span class="option-main">
                  <strong>{{ shortAlias(building) }}</strong>
                  <span class="option-meta">{{ buildingMeta(building) }}</span>
                </span>
                <el-icon :size="13"><ArrowRight /></el-icon>
              </button>
            </div>
            <div class="assistant-actions">
              <button type="button" class="ghost-button" @click="startUnmatched">
                按未绑定楼幢继续
              </button>
              <button type="button" class="link-button" @click="openManual">
                都不是，手动搜索
              </button>
            </div>
          </template>

          <template v-else-if="state === 'nomatch'">
            <p class="assistant-text">
              没有直接匹配到楼幢。请从下方选择，或按未绑定楼幢继续评估。
            </p>

            <div class="manual-search">
              <el-icon :size="14" class="search-icon"><Search /></el-icon>
              <input
                v-model="manualQuery"
                type="text"
                placeholder="输入楼幢编号或关键词搜索"
                autocomplete="off"
                @input="scheduleManualSearch"
                @keydown.enter.prevent="manualSearch(manualQuery)"
              />
              <span v-if="manualLoading" class="manual-loading">搜索中…</span>
            </div>

            <div class="manual-list">
              <button
                v-for="building in manualResults"
                :key="building.building_id"
                type="button"
                class="building-option"
                @click="startWith(building)"
              >
                <span class="option-main">
                  <strong>{{ shortAlias(building) }}</strong>
                  <span class="option-meta">{{ buildingMeta(building) }}</span>
                </span>
                <el-icon :size="13"><ArrowRight /></el-icon>
              </button>
              <div v-if="!manualLoading && !manualResults.length" class="manual-empty">
                没有匹配的楼幢。
              </div>
            </div>

            <div class="assistant-actions">
              <button type="button" class="ghost-button" @click="startUnmatched">
                按未绑定楼幢继续
              </button>
              <button type="button" class="link-button" @click="reset">重新描述</button>
            </div>
          </template>

          <template v-else-if="state === 'error'">
            <p class="error-text">{{ error }}</p>
            <button type="button" class="link-button" @click="reset">重新描述</button>
          </template>
        </div>
      </div>
    </div>

    <div class="welcome-composer">
      <ChatComposer
        :sending="resolving || starting"
        :has-question="false"
        :show-quick-prompts="true"
        placeholder="输入楼幢编号与现场情况，例如：110103006198X0038000002 墙体出现裂缝…"
        :prompts="examplePrompts"
        @send="handleSubmit"
      />
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowRight, OfficeBuilding, Search } from '@element-plus/icons-vue'
import { api } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import ChatComposer from '@/components/ChatComposer.vue'

const props = defineProps({
  starting: { type: Boolean, default: false }
})

const emit = defineEmits(['start'])
const authStore = useAuthStore()

const state = ref('idle')
const pendingText = ref('')
const matches = ref([])
const candidateBuildings = ref([])
const defaultBuildings = ref([])
const manualQuery = ref('')
const manualResults = ref([])
const manualLoading = ref(false)
const error = ref('')
const startRequested = ref(false)

let manualTimer = null
let manualSequence = 0

const resolving = computed(() => state.value === 'resolving')
const examplePrompts = [
  {
    label: '查历史档案',
    text: '请帮我查询历史检测档案和当时引用依据。'
  },
  {
    label: '房屋安全鉴定',
    text: '墙体出现裂缝，需要做房屋安全鉴定。'
  }
]

function shortAlias(building) {
  return (
    building?.display_name ||
    building?.short_alias ||
    (building?.building_code ? `编号 ${building.building_code}` : '') ||
    building?.building_alias ||
    `编号 #${building?.building_id ?? ''}`
  )
}

function buildingMeta(building) {
  if (!building) return ''
  return [
    building.structure_type,
    building.build_year ? `${building.build_year} 年建` : '',
    building.floors_count ? `${building.floors_count} 层` : '',
    building.event_count ? `${building.event_count} 条历史档案` : '',
    building.latest_detection_date ? `最近 ${building.latest_detection_date}` : ''
  ].filter(Boolean).join(' · ') || '暂无结构与年代信息'
}

function normalize(value) {
  return String(value || '')
    .toLowerCase()
    .replace(/[\s｜|·,，。.!！?？、:：;；"'“”‘’()（）\[\]【】]/g, '')
}

function buildingVariants(building) {
  const variants = new Set([
    normalize(building?.zhuang_id),
    normalize(building?.unique_code),
    normalize(building?.building_code),
    normalize(building?.address),
    normalize(building?.display_name),
    normalize(building?.short_alias)
  ])
  const code = normalize(building?.building_code || building?.zhuang_id)
  if (code) {
    variants.add(code)
    variants.add(`编号${code}`)
  }
  const id = building?.building_id != null ? String(building.building_id) : ''
  if (id) {
    variants.add(`#${id}`)
    variants.add(`编号${id}`)
  }
  return [...variants].filter((value) =>
    value.length >= 2 && value !== '号楼' && value !== '楼幢' && value !== '编号'
  )
}

function matchBuildings(text, buildings) {
  const normalizedText = normalize(text)
  return buildings
    .map((building) => {
      let score = 0
      for (const variant of buildingVariants(building)) {
        if (normalizedText.includes(variant)) {
          score = Math.max(score, variant.length)
        }
      }
      return { building, score }
    })
    .filter((item) => item.score > 0)
    .sort((left, right) => right.score - left.score)
    .map((item) => item.building)
}

function extractMention(text) {
  const raw = String(text || '').trim()
  const codeMatch = raw.match(/[A-Za-z0-9]{6,32}/)
  if (codeMatch) return codeMatch[0]
  const compact = raw.replace(/\s+/g, '')
  const match = compact.match(
    /([一-龥A-Za-z0-9#＃\-]{1,20}?(?:号楼|楼|幢|小区|大厦|公寓|花园|家园|路|街|巷))/
  )
  return match ? match[1] : ''
}

async function fetchCandidates(text) {
  const map = new Map()
  const addItems = (items) => {
    for (const building of Array.isArray(items) ? items : []) {
      map.set(String(building.building_id), building)
    }
  }

  const requests = [api.listBuildings()]
  const mention = extractMention(text)
  if (mention) requests.push(api.listBuildings(mention))
  const results = await Promise.allSettled(requests)
  let anySuccess = false
  for (const result of results) {
    if (result.status === 'fulfilled') {
      anySuccess = true
      addItems(result.value?.items)
    }
  }
  if (!anySuccess) {
    if (defaultBuildings.value.length) return defaultBuildings.value
    throw new Error('楼幢列表加载失败，请稍后重试')
  }
  return [...map.values()]
}

const EXPLICIT_REPAIR_HINTS = [
  '维修资金', '维修基金', '专项维修', '公维', '符合维修条件',
  '修后复发', '复发', '保修期', '共用部位'
]
const EXPLICIT_SAFETY_HINTS = [
  '安全鉴定', '安全性鉴定', '结构安全', '危房', '抗震',
  '安全等级', 'asu', 'bsu', 'csu', 'dsu'
]
const EXPLICIT_DAILY_HINTS = ['日常', '巡检', '一般修缮']

function inferIntent(text) {
  if (/正在掉块|现在掉块|持续往下掉|往下掉|倾斜加剧|承重.*断裂|地基.*下沉/.test(text)) {
    return 'emergency_report'
  }
  if (/历史|档案|回放|当年|台账/.test(text) && !/复发|又.*脱|再次|修后|维修资金|安全鉴定/.test(text)) {
    return 'history_playback'
  }
  if (/复发|又.*脱|再次|修后/.test(text)) {
    return 'recurrence_check'
  }
  return 'new_case'
}

function inferTracksAndPurpose(text, building) {
  const available = authStore.availableTracks
  const lower = String(text || '').toLowerCase()
  const intent = inferIntent(text)

  const repairExplicit = EXPLICIT_REPAIR_HINTS.some((kw) => lower.includes(kw))
  const safetyExplicit = EXPLICIT_SAFETY_HINTS.some((kw) => lower.includes(kw))
  const dailyExplicit = EXPLICIT_DAILY_HINTS.some((kw) => lower.includes(kw))

  if (intent === 'history_playback') {
    const bTracks = (building?.tracks || []).filter((track) => available.includes(track))
    return {
      tracks: bTracks.length ? [...new Set(bTracks)] : [available[0] || 'repair_fund'],
      purposeAmbiguous: false,
      initialPurpose: '仅查历史档案',
      intent
    }
  }

  if (repairExplicit && safetyExplicit && available.includes('repair_fund') && available.includes('safety')) {
    return {
      tracks: ['repair_fund', 'safety'],
      purposeAmbiguous: false,
      initialPurpose: '维修资金+安全鉴定',
      intent
    }
  }
  if (repairExplicit && !safetyExplicit && !dailyExplicit && available.includes('repair_fund')) {
    return {
      tracks: ['repair_fund'],
      purposeAmbiguous: false,
      initialPurpose: '专项维修资金使用',
      intent
    }
  }
  if (safetyExplicit && !repairExplicit && available.includes('safety')) {
    return {
      tracks: ['safety'],
      purposeAmbiguous: false,
      initialPurpose: '房屋安全鉴定',
      intent
    }
  }
  if (dailyExplicit && !repairExplicit && available.includes('safety')) {
    return {
      tracks: ['safety'],
      purposeAmbiguous: false,
      initialPurpose: '日常巡检/一般修缮',
      intent
    }
  }

  if (intent === 'emergency_report') {
    const bTracks = (building?.tracks || []).filter((track) => available.includes(track))
    return {
      tracks: bTracks.length ? [...new Set(bTracks)] : [available[0] || 'repair_fund'],
      purposeAmbiguous: available.length > 1,
      initialPurpose: null,
      intent
    }
  }

  // 语义不明确时：不硬猜结论，进对话后由助手自然反问一次目的（可问可选）
  const bTracks = (building?.tracks || []).filter((track) => available.includes(track))
  const fallbackTracks = bTracks.length
    ? [bTracks[0]]
    : (available.includes('repair_fund') ? ['repair_fund'] : [available[0] || 'repair_fund'])
  return {
    tracks: fallbackTracks,
    purposeAmbiguous: available.length > 1,
    initialPurpose: null,
    intent
  }
}

function startWith(building) {
  if (startRequested.value || props.starting) return
  startRequested.value = true
  const text = pendingText.value
  const plan = inferTracksAndPurpose(text, building)
  state.value = 'resolving'
  emit('start', {
    building,
    tracks: plan.tracks,
    purposeAmbiguous: plan.purposeAmbiguous,
    initialPurpose: plan.initialPurpose,
    description: text,
    intent: plan.intent
  })
}

function startUnmatched() {
  if (startRequested.value || props.starting) return
  startRequested.value = true
  const text = pendingText.value
  const plan = inferTracksAndPurpose(text, null)
  state.value = 'resolving'
  emit('start', {
    building: null,
    tracks: plan.tracks,
    purposeAmbiguous: plan.purposeAmbiguous,
    initialPurpose: plan.initialPurpose,
    description: text,
    intent: plan.intent
  })
}

async function handleSubmit(text) {
  const value = String(text || '').trim()
  if (!value || resolving.value || props.starting) return

  pendingText.value = value
  matches.value = []
  candidateBuildings.value = []
  error.value = ''
  startRequested.value = false
  state.value = 'resolving'

  try {
    await authStore.ensure()
    if (!authStore.isAuthenticated) {
      throw new Error(authStore.error || '未连接到后端服务')
    }
    const buildings = await fetchCandidates(value)
    candidateBuildings.value = buildings
    const matched = matchBuildings(value, buildings)
    if (matched.length === 1) {
      startWith(matched[0])
      return
    }
    if (matched.length > 1) {
      matches.value = matched.slice(0, 6)
      state.value = 'choose'
      return
    }
    // 未提及楼幢或未匹配到台账楼幢时，直接按未绑定楼幢进入对话（不强制卡在选楼页）
    startUnmatched()
    return
  } catch (requestError) {
    error.value = requestError?.message || '暂时无法匹配楼幢，请稍后重试'
    state.value = 'error'
  }
}

function openManual() {
  state.value = 'nomatch'
  manualQuery.value = ''
  manualResults.value = (candidateBuildings.value.length
    ? candidateBuildings.value
    : defaultBuildings.value
  ).slice(0, 8)
  if (!manualResults.value.length) manualSearch('')
}

function reset() {
  state.value = 'idle'
  startRequested.value = false
  pendingText.value = ''
  matches.value = []
  candidateBuildings.value = []
  manualQuery.value = ''
  manualResults.value = []
  error.value = ''
}

async function manualSearch(query) {
  const sequence = ++manualSequence
  manualLoading.value = true
  try {
    await authStore.ensure()
    const response = await api.listBuildings(String(query || '').trim())
    if (sequence !== manualSequence) return
    manualResults.value = (response?.items || []).slice(0, 8)
  } catch {
    if (sequence === manualSequence) manualResults.value = []
  } finally {
    if (sequence === manualSequence) manualLoading.value = false
  }
}

function scheduleManualSearch() {
  window.clearTimeout(manualTimer)
  manualTimer = window.setTimeout(() => {
    manualSearch(manualQuery.value)
  }, 240)
}

watch(
  () => props.starting,
  (value, oldValue) => {
    if (oldValue && !value && state.value === 'resolving') {
      startRequested.value = false
      state.value = 'error'
      error.value = '没能建立评估，请稍后重试或换一种描述。'
    }
  }
)

onMounted(async () => {
  await authStore.ensure()
  if (!authStore.isAuthenticated) return
  try {
    const response = await api.listBuildings()
    defaultBuildings.value = response?.items || []
  } catch {
    // 首次提交时还会再拉取一次
  }
})

onBeforeUnmount(() => {
  window.clearTimeout(manualTimer)
  manualSequence += 1
})
</script>

<style scoped>
.welcome {
  display: flex;
  flex-direction: column;
  justify-content: center;
  width: 100%;
  max-width: 760px;
  min-height: 100%;
  margin: 0 auto;
  padding: 4vh 24px 8vh;
}

.welcome-head {
  text-align: center;
  margin-bottom: 26px;
}

.welcome-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 54px;
  height: 54px;
  margin-bottom: 14px;
  border-radius: 16px;
  background: linear-gradient(145deg, #5b78ff, #3d5bf0);
  color: #ffffff;
  box-shadow: 0 10px 24px rgba(77, 107, 254, 0.26);
}

.welcome-head h1 {
  margin: 0 0 8px;
  color: var(--text-primary);
  font-size: 23px;
  font-weight: 700;
  letter-spacing: -0.01em;
}

.welcome-head p {
  max-width: 580px;
  margin: 0 auto;
  color: var(--text-muted);
  font-size: 13.5px;
  line-height: 1.7;
  text-wrap: balance;
}

.flow-hints {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-top: 13px;
  padding: 4px 12px;
  border: 1px solid #e6e8ef;
  border-radius: 999px;
  background: #fbfbfc;
  color: #8f95a1;
  font-size: 10.5px;
}

.flow-hints em {
  color: #c3c7cf;
  font-style: normal;
}

.welcome-thread {
  padding: 6px 0 14px;
}

.user-row {
  display: flex;
  align-items: flex-start;
  justify-content: flex-end;
  gap: 10px;
  padding-left: 15%;
}

.user-bubble {
  max-width: 100%;
  padding: 10px 14px;
  border-radius: 16px 16px 4px 16px;
  background: var(--bg-user-bubble);
  color: var(--text-primary);
  font-size: 14px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  border-radius: 9px;
}

.avatar-user {
  border-radius: 50%;
  background: #e3e8f4;
  color: #3b4a6b;
  font-size: 11px;
  font-weight: 700;
}

.avatar-assistant {
  background: linear-gradient(145deg, #5b78ff, #3d5bf0);
  color: #ffffff;
  box-shadow: 0 4px 10px rgba(77, 107, 254, 0.18);
}

.assistant-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin-top: 18px;
}

.assistant-body {
  flex: 1;
  min-width: 0;
}

.assistant-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 22px;
  margin-bottom: 4px;
}

.author {
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 600;
}

.time {
  margin-left: auto;
  color: #adb1b9;
  font-size: 10.5px;
}

.assistant-text {
  margin: 0 0 10px;
  color: var(--text-primary);
  font-size: 14px;
  line-height: 1.7;
}

.typing-line {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
  color: var(--text-muted);
  font-size: 12.5px;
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

.building-options,
.manual-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin: 8px 0 10px;
}

.manual-list {
  max-height: 286px;
  overflow-y: auto;
  padding-right: 2px;
  scrollbar-width: thin;
}

.building-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding: 9px 12px;
  border: 1px solid #e3e5ec;
  border-radius: 10px;
  background: #ffffff;
  text-align: left;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.building-option:hover {
  border-color: #c4d0f5;
  background: #fbfcff;
}

.option-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.4;
}

.option-main strong {
  overflow: hidden;
  color: var(--text-primary);
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.option-meta {
  margin-top: 1px;
  overflow: hidden;
  color: #9aa0ab;
  font-size: 10.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.manual-search {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 11px;
  border: 1px solid #dcdde4;
  border-radius: 9px;
  background: #ffffff;
}

.manual-search:focus-within {
  border-color: #b8c5ff;
  box-shadow: 0 0 0 3px rgba(77, 107, 254, 0.08);
}

.search-icon {
  flex-shrink: 0;
  color: #a4a8b1;
}

.manual-search input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: transparent;
  font-size: 13px;
}

.manual-search input::placeholder {
  color: #aeb2ba;
}

.manual-loading {
  flex-shrink: 0;
  color: var(--text-muted);
  font-size: 10.5px;
}

.manual-empty {
  padding: 8px 2px;
  color: #a5aab3;
  font-size: 12px;
}

.assistant-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 4px;
}

.ghost-button {
  padding: 6px 11px;
  border: 1px dashed #d4d9e5;
  border-radius: 8px;
  color: var(--text-secondary);
  font-size: 11.5px;
}

.ghost-button:hover {
  border-color: #b9c6e8;
  color: var(--brand-primary);
}

.link-button {
  padding: 4px 0;
  color: var(--brand-primary);
  font-size: 11.5px;
}

.link-button:hover {
  color: var(--brand-strong);
}

.error-text {
  margin: 0 0 8px;
  color: #b44545;
  font-size: 12.5px;
  line-height: 1.6;
}

.welcome-composer {
  margin-top: 8px;
}

.welcome-composer :deep(.composer-area) {
  max-width: none;
  padding: 0;
  background: transparent;
}

@media (max-width: 640px) {
  .welcome {
    padding: 4vh 14px 18px;
  }

  .welcome-head h1 {
    font-size: 20px;
  }

  .welcome-head p {
    font-size: 12.5px;
  }

  .user-row {
    padding-left: 6%;
  }

  .assistant-row {
    gap: 9px;
  }

  .avatar-assistant {
    width: 26px;
    height: 26px;
    border-radius: 8px;
  }

  .flow-hints {
    gap: 5px;
    font-size: 9.5px;
  }
}
</style>
