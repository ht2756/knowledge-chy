<template>
  <div class="buildings-page">
    <div class="page-header">
      <div>
        <h2 class="page-title">楼幢档案与分轨历史时间轴</h2>
        <p class="muted-text">
          展示当前授权机构可见的脱敏楼幢档案（已屏蔽原始标识与地址），支持查阅分轨历史原格摘录、现行适用标准及新建评估事项。
        </p>
      </div>
      <div class="header-right-tags">
        <el-tag :type="authStore.prototypeEnabled ? 'warning' : 'info'" effect="plain" data-testid="mode-capability-tag">
          {{ authStore.prototypeEnabled ? '多轨原型模式（repair_fund / safety）' : '当前轨道：专项维修资金（repair_fund）' }}
        </el-tag>
        <el-button
          type="primary"
          plain
          data-testid="open-unmatched-case-btn"
          @click="openUnmatchedDialog"
        >
          尚未匹配楼幢 · 新建事项
        </el-button>
      </div>
    </div>

    <el-alert
      v-if="independentCreation"
      type="info"
      show-icon
      :closable="false"
      data-testid="independent-case-step"
      title="独立建档：尚未创建新事项"
      description="请明确选择另一栋楼后新建评估；若台账中尚未匹配，请使用“尚未匹配楼幢 · 新建事项”。"
    />

    <el-row :gutter="20">
      <!-- Left: Building Search & List -->
      <el-col :xs="24" :md="9" :lg="8">
        <section class="section-card panel-card">
          <div class="panel-header">
            <span class="panel-title">授权楼幢列表</span>
            <span class="muted-text" v-if="buildings.length">
              {{ buildings.length }} 栋<span v-if="listPublishId"> · 发布 #{{ listPublishId }}</span>
            </span>
          </div>

          <div class="search-box">
            <el-input
              v-model="searchQuery"
              placeholder="按别名、建造年代、层数或结构搜索"
              clearable
              data-testid="building-search-input"
              @keyup.enter="loadBuildings"
              @clear="loadBuildings"
            >
              <template #append>
                <el-button :icon="Search" @click="loadBuildings" data-testid="building-search-btn" />
              </template>
            </el-input>
          </div>

          <div v-loading="listLoading" class="building-list">
            <el-alert
              v-if="listError"
              type="error"
              :title="listError"
              show-icon
              :closable="false"
            />
            <el-empty
              v-else-if="!buildings.length"
              description="当前授权范围内未找到匹配楼幢（不以他楼补位）"
              :image-size="72"
            >
              <el-button type="primary" plain size="small" @click="openUnmatchedDialog">
                尚未匹配楼幢直接建档
              </el-button>
            </el-empty>
            <div v-else class="building-items">
              <div
                v-for="b in buildings"
                :key="b.building_id"
                class="building-item"
                :class="{ 'building-item--active': String(b.building_id) === String(selectedBuildingId) }"
                :data-testid="`building-item-${b.building_id}`"
                @click="selectBuilding(b)"
              >
                <div class="building-label">{{ formatBuildingLabel(b) }}</div>
                <div class="building-meta">
                  <el-tag
                    v-for="t in b.tracks || []"
                    :key="t"
                    size="small"
                    :type="t === 'safety' ? 'danger' : 'primary'"
                    effect="plain"
                  >
                    {{ trackShortLabel(t) }}
                  </el-tag>
                  <el-tag
                    size="small"
                    effect="plain"
                    v-if="(b.event_count ?? b.timeline_count) !== undefined"
                  >
                    历史记录 {{ b.event_count ?? b.timeline_count }} 条
                  </el-tag>
                  <el-tag size="small" type="warning" effect="plain" v-if="b.unknown_date_count">
                    含日期未知 {{ b.unknown_date_count }} 条
                  </el-tag>
                  <el-tag size="small" type="info" effect="plain" v-if="b.publish_id">
                    发布 #{{ b.publish_id }}
                  </el-tag>
                  <el-tag size="small" type="success" effect="plain" v-if="b.is_s0_pilot || b.is_pilot_s0">
                    S0 试点样例
                  </el-tag>
                </div>
              </div>
            </div>
          </div>
        </section>
      </el-col>

      <!-- Right: Timeline & Case Action -->
      <el-col :xs="24" :md="15" :lg="16">
        <section class="section-card panel-card">
          <div v-if="!selectedBuildingId" class="empty-select">
            <el-empty description="请在左侧选择一栋楼幢查看分轨历史档案，或点击右上角直接新建未匹配楼幢事项" />
          </div>

          <div v-else v-loading="timelineLoading">
            <div class="timeline-header">
              <div>
                <h3 class="selected-title" data-testid="selected-building-title">
                  {{ formatBuildingLabel(timeline || selectedBuilding) }}
                </h3>
                <div class="muted-text" data-testid="timeline-source-meta">
                  <span v-if="timeline?.publish_id || selectedBuilding?.publish_id">
                    发布来源：治理快照 #{{ timeline?.publish_id || selectedBuilding?.publish_id }} ·
                  </span>
                  <span>当前筛选轨道：{{ timeline?.track ? trackFullLabel(timeline.track) : '全部轨道' }}</span>
                </div>
              </div>

              <div class="timeline-actions">
                <el-radio-group
                  v-model="trackFilter"
                  size="small"
                  data-testid="timeline-track-filter"
                  @change="reloadTimeline"
                >
                  <el-radio-button value="repair_fund">维修资金轨道</el-radio-button>
                  <el-radio-button v-if="showSafetyFilter" value="safety">结构安全轨道</el-radio-button>
                  <el-radio-button value="">全部轨道</el-radio-button>
                </el-radio-group>

                <el-button
                  type="primary"
                  size="large"
                  :loading="creatingCase"
                  :disabled="Boolean(timelineError) || !selectedCaseTracks.length"
                  data-testid="start-case-btn"
                  @click="startBuildingCase"
                >
                  {{ authStore.prototypeEnabled ? '发起评估事项' : '发起维修资金试点评估' }}
                </el-button>
              </div>
            </div>

            <!-- Case Track Selection & Standard Policy Box -->
            <div class="case-launch-bar">
              <div class="launch-row">
                <span class="row-label">新建事项轨道：</span>
                <el-checkbox-group
                  v-if="authStore.prototypeEnabled"
                  v-model="selectedCaseTracks"
                  size="small"
                  data-testid="case-tracks-selector"
                >
                  <el-checkbox
                    v-for="tr in authStore.availableTracks"
                    :key="tr"
                    :value="tr"
                    border
                  >
                    {{ trackFullLabel(tr) }}
                  </el-checkbox>
                </el-checkbox-group>
                <el-tag v-else size="small" type="primary">
                  {{ trackFullLabel('repair_fund') }}
                </el-tag>
                <span class="muted-text">（默认采用最新现行标准版次，不开放旧版覆写）</span>
              </div>

              <div v-if="authStore.prototypeEnabled" class="launch-desc-row">
                <el-input
                  v-model="buildingCaseDesc"
                  size="small"
                  clearable
                  placeholder="可选：简要填写本次现场描述（如：外墙饰面砖又脱落 / 正在掉块）"
                  data-testid="building-case-desc-input"
                />
              </div>
            </div>

            <el-alert
              v-if="timelineError"
              type="error"
              :title="timelineError"
              show-icon
              :closable="false"
              style="margin-top: 16px"
            />

            <template v-else-if="timeline">
              <!-- Applicable Active Standards -->
              <div
                v-if="timeline.applicable_editions?.length"
                class="applicable-editions-box"
                data-testid="applicable-editions-box"
              >
                <div class="editions-box-title">适用的现行有效标准版次</div>
                <div class="editions-tags">
                  <el-tag
                    v-for="ed in timeline.applicable_editions"
                    :key="`${ed.track}-${ed.edition_id}`"
                    size="small"
                    type="success"
                    effect="plain"
                  >
                    [{{ trackShortLabel(ed.track) }}] {{ ed.edition_id }} · {{ ed.standard_name }}（{{ ed.status }}）
                  </el-tag>
                </div>
              </div>

              <el-alert
                type="info"
                show-icon
                :closable="false"
                title="档案边界提示"
                description="本栏展示该楼既有分轨历史检测档案。历史记载及当年引用标准仅代表当次记录，不直接等同本次现状结论或维修资金审批资格。"
                style="margin-bottom: 18px"
              />

              <el-empty
                v-if="!knownEvents.length && !unknownEvents.length"
                description="该楼在当前筛选轨道下暂无已发布历史检测记录"
              >
                <el-button
                  v-if="trackFilter !== ''"
                  size="small"
                  type="primary"
                  plain
                  @click="switchToAllTracks"
                >
                  查看全部轨道历史记录
                </el-button>
              </el-empty>

              <!-- Known Date Timeline -->
              <div v-if="knownEvents.length" class="timeline-section">
                <div class="subsection-title">
                  <span>已知检测日期档案（按时间正序）</span>
                  <el-tag size="small" type="info">{{ knownEvents.length }} 条</el-tag>
                </div>

                <el-timeline>
                  <el-timeline-item
                    v-for="(ev, idx) in knownEvents"
                    :key="ev.event_key || ev.inspection_id || idx"
                    :timestamp="ev.detection_date"
                    placement="top"
                    type="primary"
                  >
                    <div class="event-card">
                      <div class="event-head">
                        <div class="event-tags">
                          <el-tag size="small" type="info">仅历史记录</el-tag>
                          <el-tag
                            v-if="ev.track"
                            size="small"
                            :type="ev.track === 'safety' ? 'danger' : 'primary'"
                            effect="plain"
                          >
                            {{ trackShortLabel(ev.track) }}
                          </el-tag>
                          <el-tag v-if="ev.grade_raw || ev.grade_code" size="small" type="warning">
                            当次记载：{{ ev.grade_raw || ev.grade_code }}
                          </el-tag>
                          <el-tag v-for="std in formatEditions(ev)" :key="std" size="small" effect="plain">
                            当年引用：{{ std }}
                          </el-tag>
                        </div>
                      </div>

                      <div v-if="ev.abolished_notices?.length" class="abolished-banner" data-testid="abolished-edition-notice">
                        <div v-for="notice in ev.abolished_notices" :key="notice.edition_id">
                          <strong>{{ notice.edition_id }}</strong>：{{ notice.warning || '已废止，仅作历史说明' }}
                          ｜对应现行版：<strong>{{ notice.current_edition_id || '待核' }}</strong>
                        </div>
                      </div>

                      <div class="event-body">
                        <div v-if="ev.damage_desc || ev.damage_summary || ev.defect_summary" class="event-row">
                          <span class="row-label">检测损坏记载：</span>
                          <span>{{ ev.damage_desc || ev.damage_summary || ev.defect_summary }}</span>
                        </div>
                        <div v-if="ev.conclusion_raw" class="event-row">
                          <span class="row-label">当次结论原文：</span>
                          <span>{{ ev.conclusion_raw }}</span>
                        </div>
                        <div v-if="ev.history_status" class="event-row">
                          <span class="row-label">历史维修状况：</span>
                          <span>{{ ev.history_status }}</span>
                        </div>
                        <div v-if="ev.suggestion" class="event-row">
                          <span class="row-label">当时处理建议：</span>
                          <span>{{ ev.suggestion }}</span>
                        </div>
                        <div v-if="ev.defect_tags?.length" class="event-row">
                          <span class="row-label">缺陷标签：</span>
                          <el-tag
                            v-for="tag in ev.defect_tags"
                            :key="tag"
                            size="small"
                            effect="plain"
                            style="margin-right: 6px"
                          >
                            {{ tag }}
                          </el-tag>
                        </div>
                      </div>

                      <div v-if="extractCitations(ev).length" class="event-citations">
                        <span class="row-label">原格追溯：</span>
                        <template v-for="cite in extractCitations(ev)" :key="cite.evidence_id || cite.label">
                          <button
                            v-if="cite.evidence_id && cite.available !== false"
                            type="button"
                            class="evidence-chip"
                            :data-testid="`timeline-evidence-${cite.cell || cite.label}`"
                            @click="openEvidence(cite.evidence_id)"
                          >
                            <el-icon><Document /></el-icon>
                            <span>{{ cite.label || cite.cell }}</span>
                          </button>
                          <span v-else class="evidence-chip evidence-chip--unavailable">
                            {{ cite.label || cite.cell }}（原件不可查看 / 未核验）
                          </span>
                        </template>
                      </div>
                    </div>
                  </el-timeline-item>
                </el-timeline>
              </div>

              <!-- Unknown Date Events Section -->
              <div v-if="unknownEvents.length" class="timeline-section unknown-section" data-testid="unknown-date-section">
                <div class="subsection-title">
                  <span>日期未知（不伪造日期）</span>
                  <el-tag size="small" type="warning">{{ unknownEvents.length }} 条</el-tag>
                </div>
                <el-alert
                  type="warning"
                  show-icon
                  :closable="false"
                  title="以下历史记录缺失检测日期（detection_date 为空），系统按规则单独展示且绝不填补导入日期"
                  style="margin-bottom: 12px"
                />

                <div
                  v-for="(ev, idx) in unknownEvents"
                  :key="ev.event_key || ev.inspection_id || `unknown-${idx}`"
                  class="event-card event-card--unknown"
                >
                  <div class="event-head">
                    <div class="event-tags">
                      <el-tag size="small" type="warning">日期未知（不伪造日期）</el-tag>
                      <el-tag
                        v-if="ev.track"
                        size="small"
                        :type="ev.track === 'safety' ? 'danger' : 'primary'"
                        effect="plain"
                      >
                        {{ trackShortLabel(ev.track) }}
                      </el-tag>
                      <el-tag v-if="ev.grade_raw || ev.grade_code" size="small">
                        当次记载：{{ ev.grade_raw || ev.grade_code }}
                      </el-tag>
                      <el-tag v-for="std in formatEditions(ev)" :key="std" size="small" effect="plain">
                        当年引用：{{ std }}
                      </el-tag>
                    </div>
                  </div>
                  <div v-if="ev.abolished_notices?.length" class="abolished-banner">
                    <div v-for="notice in ev.abolished_notices" :key="notice.edition_id">
                      <strong>{{ notice.edition_id }}</strong>：{{ notice.warning || '已废止，仅作历史说明' }}
                      ｜对应现行版：<strong>{{ notice.current_edition_id || '待核' }}</strong>
                    </div>
                  </div>
                  <div class="event-body">
                    <div v-if="ev.damage_desc || ev.damage_summary || ev.defect_summary" class="event-row">
                      <span class="row-label">检测损坏记载：</span>
                      <span>{{ ev.damage_desc || ev.damage_summary || ev.defect_summary }}</span>
                    </div>
                    <div v-if="ev.conclusion_raw" class="event-row">
                      <span class="row-label">当次结论原文：</span>
                      <span>{{ ev.conclusion_raw }}</span>
                    </div>
                    <div v-if="ev.suggestion" class="event-row">
                      <span class="row-label">当时处理建议：</span>
                      <span>{{ ev.suggestion }}</span>
                    </div>
                  </div>
                  <div v-if="extractCitations(ev).length" class="event-citations">
                    <span class="row-label">原格追溯：</span>
                    <template v-for="cite in extractCitations(ev)" :key="cite.evidence_id || cite.label">
                      <button
                        v-if="cite.evidence_id && cite.available !== false"
                        type="button"
                        class="evidence-chip"
                        @click="openEvidence(cite.evidence_id)"
                      >
                        <el-icon><Document /></el-icon>
                        <span>{{ cite.label || cite.cell }}</span>
                      </button>
                      <span v-else class="evidence-chip evidence-chip--unavailable">
                        {{ cite.label || cite.cell }}（原件不可查看 / 未核验）
                      </span>
                    </template>
                  </div>
                </div>
              </div>

              <!-- Standard Citations if provided by timeline -->
              <div v-if="timeline.standard_citations?.length" class="timeline-section unknown-section">
                <div class="subsection-title">
                  <span>历史引用标准条文原页定位</span>
                  <el-tag size="small" type="info">{{ timeline.standard_citations.length }} 条</el-tag>
                </div>
                <div class="event-citations" style="border-top: 0; padding-top: 0; margin-top: 0">
                  <template v-for="std in timeline.standard_citations" :key="std.evidence_id || std.clause_no">
                    <button
                      v-if="std.evidence_id"
                      type="button"
                      class="evidence-chip"
                      @click="openEvidence(std.evidence_id)"
                    >
                      <el-icon><Document /></el-icon>
                      <span>{{ std.edition_code }} 第 {{ std.clause_no }} 条（{{ std.citation_label }}）</span>
                    </button>
                  </template>
                </div>
              </div>
            </template>
          </div>
        </section>
      </el-col>
    </el-row>

    <!-- Dialog: Create case without matched building -->
    <el-dialog
      v-model="unmatchedDialogVisible"
      title="尚未匹配楼幢 · 新建评估事项"
      width="520px"
      destroy-on-close
    >
      <el-alert
        type="info"
        show-icon
        :closable="false"
        title="无历史台账绑定模式"
        description="适用于全新建筑或台账尚未匹配成功的楼幢。系统不会从其他楼幢借用历史记录，后续在问答中只依据本次自述与已核标准。"
        style="margin-bottom: 14px"
      />
      <el-form label-position="top">
        <el-form-item label="选择评估轨道（受服务端能力开关控制）">
          <el-checkbox-group
            v-if="authStore.prototypeEnabled"
            v-model="unmatchedTracks"
            data-testid="unmatched-tracks-selector"
          >
            <el-checkbox
              v-for="tr in authStore.availableTracks"
              :key="tr"
              :value="tr"
              border
            >
              {{ trackFullLabel(tr) }}
            </el-checkbox>
          </el-checkbox-group>
          <el-tag v-else type="primary">{{ trackFullLabel('repair_fund') }}</el-tag>
        </el-form-item>

        <el-form-item label="标准版次策略">
          <el-input value="默认采用各轨道最新现行有效版次（本波次不开放旧版覆写）" disabled />
        </el-form-item>

        <el-form-item label="现场损坏初始描述">
          <el-input
            v-model="unmatchedDescription"
            type="textarea"
            :rows="3"
            placeholder="请描述现场情况，例如：新建待核楼幢外墙局部开裂，或存在明显倾斜/正在掉块"
            data-testid="unmatched-desc-input"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="unmatchedDialogVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="creatingUnmatched"
          :disabled="!unmatchedTracks.length"
          data-testid="create-unmatched-case-submit"
          @click="submitUnmatchedCase"
        >
          确认新建事项
        </el-button>
      </template>
    </el-dialog>

    <EvidenceDrawer v-model="drawerVisible" :evidence-id="activeEvidenceId" />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Search, Document } from '@element-plus/icons-vue'
import { api } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceStore } from '@/stores/workspace'
import EvidenceDrawer from '@/components/EvidenceDrawer.vue'
import { createRequestScope } from '@/api/requestScope'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const workspaceStore = useWorkspaceStore()
const requests = createRequestScope(() => 'buildings')
const independentCreation = computed(() => route.query.newCase === '1')

const searchQuery = ref('')
const listLoading = ref(false)
const listError = ref('')
const listPublishId = ref(null)
const buildings = ref([])

const selectedBuildingId = ref(null)
const selectedBuilding = ref(null)
const trackFilter = ref('repair_fund')
const timelineLoading = ref(false)
const timelineError = ref('')
const timeline = ref(null)

const selectedCaseTracks = ref(['repair_fund'])
const buildingCaseDesc = ref('')
const creatingCase = ref(false)

const unmatchedDialogVisible = ref(false)
const unmatchedTracks = ref(['repair_fund'])
const unmatchedDescription = ref('')
const creatingUnmatched = ref(false)

const drawerVisible = ref(false)
const activeEvidenceId = ref('')

const showSafetyFilter = computed(() => {
  return (
    authStore.prototypeEnabled ||
    (selectedBuilding.value?.tracks || []).includes('safety')
  )
})

const knownEvents = computed(() => {
  if (!timeline.value) return []
  return timeline.value.known_date_events || timeline.value.events?.filter((e) => e.detection_date) || []
})

const unknownEvents = computed(() => {
  if (!timeline.value) return []
  return (
    timeline.value.unknown_date_events ||
    timeline.value.events?.filter((e) => e.detection_date === null || e.detection_date === undefined) ||
    []
  )
})

function trackShortLabel(track) {
  if (track === 'repair_fund') return '维修资金'
  if (track === 'safety') return '结构安全'
  return track || '-'
}

function trackFullLabel(track) {
  if (track === 'repair_fund') return '专项维修资金（repair_fund）'
  if (track === 'safety') return '房屋安全性鉴定（safety）'
  return track || '-'
}

function formatBuildingLabel(b) {
  if (!b) return '未命名楼幢'
  return b.building_alias || b.display_label || b.alias || b.label || `楼幢 #${b.building_id}`
}

function formatEditions(ev) {
  if (Array.isArray(ev.editions_raw) && ev.editions_raw.length) return ev.editions_raw
  if (Array.isArray(ev.editions) && ev.editions.length) return ev.editions
  return []
}

function extractCitations(ev) {
  const list = ev.cell_citations || ev.evidence_items || ev.citations || []
  if (!Array.isArray(list)) return []
  return list.map((c) => ({
    ...c,
    label: c.label || (c.cell && c.header ? `${c.cell} · ${c.header}` : c.cell)
  }))
}

async function loadBuildings() {
  const request = requests.begin('list')
  const selection = selectedBuildingId.value
  listLoading.value = true
  listError.value = ''
  try {
    const res = await api.listBuildings(searchQuery.value.trim())
    if (!requests.current(request)) return
    buildings.value = Array.isArray(res) ? res : res?.items || res?.buildings || []
    listPublishId.value = res?.publish_id || buildings.value[0]?.publish_id || null

    if (selection !== selectedBuildingId.value || independentCreation.value) return
    const preferredId = route.query.buildingId || workspaceStore.activeBuildingId
    if (preferredId) {
      const match = buildings.value.find((b) => String(b.building_id) === String(preferredId))
      if (match) {
        await selectBuilding(match, false)
        return
      }
    }
    if (!selectedBuildingId.value && buildings.value.length > 0) {
      await selectBuilding(buildings.value[0], false)
    }
  } catch (err) {
    if (!requests.current(request)) return
    listError.value = err?.message || '加载楼幢列表失败'
  } finally {
    if (requests.current(request)) listLoading.value = false
  }
}

async function selectBuilding(b, updateRoute = true) {
  if (independentCreation.value && String(b.building_id) === String(route.query.excludeBuildingId)) {
    ElMessage.warning('请为邻楼独立评估选择另一栋楼')
    return
  }
  const request = requests.begin('timeline')
  const track = trackFilter.value
  const changedBuilding = String(selectedBuildingId.value) !== String(b.building_id)
  selectedBuildingId.value = b.building_id
  selectedBuilding.value = b
  drawerVisible.value = false
  activeEvidenceId.value = ''
  if (changedBuilding) buildingCaseDesc.value = ''
  workspaceStore.setBuilding(b.building_id, formatBuildingLabel(b))

  if (authStore.prototypeEnabled) {
    const allowed = new Set(authStore.availableTracks)
    const bTracks = (b.tracks || []).filter((t) => allowed.has(t))
    selectedCaseTracks.value = bTracks.length ? [bTracks[0]] : ['repair_fund']
  } else {
    selectedCaseTracks.value = ['repair_fund']
  }

  if (updateRoute && String(route.query.buildingId || '') !== String(b.building_id)) {
    router.replace({ name: 'buildings', query: { ...route.query, buildingId: String(b.building_id) } })
  }

  timelineLoading.value = true
  timelineError.value = ''
  timeline.value = null
  try {
    const data = await api.getBuildingTimeline(b.building_id, track)
    if (!requests.current(request) || String(selectedBuildingId.value) !== String(b.building_id) ||
        track !== trackFilter.value) return
    if (data?.building_id != null && String(data.building_id) !== String(b.building_id)) return
    timeline.value = data
  } catch (err) {
    if (!requests.current(request)) return
    timelineError.value = err?.message || '无权限或无法读取该楼历史时间轴'
  } finally {
    if (requests.current(request)) timelineLoading.value = false
  }
}

async function reloadTimeline() {
  if (!selectedBuilding.value) return
  await selectBuilding(selectedBuilding.value, false)
}

async function switchToAllTracks() {
  trackFilter.value = ''
  await reloadTimeline()
}

function openEvidence(evidenceId) {
  activeEvidenceId.value = evidenceId
  drawerVisible.value = true
}

function openUnmatchedDialog() {
  unmatchedTracks.value = authStore.prototypeEnabled ? ['repair_fund'] : ['repair_fund']
  unmatchedDescription.value = ''
  unmatchedDialogVisible.value = true
}

async function navigateToNewCase(created, buildingId, buildingLabel, scope) {
  if (!requests.matches(scope)) return
  const caseId = created.case_id
  let conversationId = created.conversation_id
  if (!conversationId) {
    const conv = await api.createConversation(caseId)
    if (!requests.matches(scope)) return
    conversationId = conv.conversation_id
  }
  workspaceStore.setCaseContext({
    caseId,
    conversationId,
    buildingId,
    buildingLabel: buildingLabel || created.building_alias,
    tracks: created.tracks
  })
  ElMessage.success('已建立评估事项')
  await router.push({ name: 'case-qa', params: { caseId: String(caseId) } })
}

async function startBuildingCase() {
  if (!selectedBuildingId.value || creatingCase.value || creatingUnmatched.value) return
  const scope = requests.capture()
  const buildingId = selectedBuildingId.value
  if (independentCreation.value && String(buildingId) === String(route.query.excludeBuildingId)) return
  const tracks = authStore.prototypeEnabled ? [...selectedCaseTracks.value] : ['repair_fund']
  if (!tracks.length) {
    ElMessage.warning('请至少选择一个评估轨道')
    return
  }
  creatingCase.value = true
  try {
    const label = formatBuildingLabel(timeline.value || selectedBuilding.value)
    const defaultDesc = `${label} ${tracks.map(trackShortLabel).join(' / ')} 评估`
    const created = await api.createCase({
      building_id: Number(buildingId),
      tracks,
      case_mode: 'new_case',
      initial_description: buildingCaseDesc.value.trim() || defaultDesc
    })
    await navigateToNewCase(created, buildingId, label, scope)
  } catch (err) {
    if (!requests.matches(scope)) return
    ElMessage.error(err?.message || '发起评估失败')
  } finally {
    if (requests.matches(scope)) creatingCase.value = false
  }
}

async function submitUnmatchedCase() {
  if (creatingCase.value || creatingUnmatched.value) return
  const scope = requests.capture()
  const tracks = authStore.prototypeEnabled ? [...unmatchedTracks.value] : ['repair_fund']
  if (!tracks.length) {
    ElMessage.warning('请至少选择一个评估轨道')
    return
  }
  creatingUnmatched.value = true
  try {
    const created = await api.createCase({
      building_id: null,
      tracks,
      case_mode: 'new_case',
      initial_description: unmatchedDescription.value.trim() || '尚未匹配楼幢新建评估事项'
    })
    if (!requests.matches(scope)) return
    unmatchedDialogVisible.value = false
    await navigateToNewCase(created, null, created.building_alias || '未匹配楼幢（新建事项）', scope)
  } catch (err) {
    if (!requests.matches(scope)) return
    ElMessage.error(err?.message || '新建未匹配楼幢事项失败')
  } finally {
    if (requests.matches(scope)) creatingUnmatched.value = false
  }
}

onMounted(async () => {
  const scope = requests.capture()
  if (independentCreation.value) workspaceStore.reset()
  await authStore.loadCapabilities()
  if (requests.matches(scope)) await loadBuildings()
})

onBeforeUnmount(() => requests.invalidate())
</script>

<style scoped>
.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 18px;
  flex-wrap: wrap;
}

.header-right-tags {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.page-title {
  margin: 0 0 4px;
  font-size: 20px;
  font-weight: 700;
}

.panel-card {
  padding: 18px;
  min-height: 520px;
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.panel-title {
  font-size: 15px;
  font-weight: 600;
}

.search-box {
  margin-bottom: 14px;
}

.building-items {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.building-item {
  padding: 12px 14px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  cursor: pointer;
  transition: all 0.15s ease;
  background: #ffffff;
}

.building-item:hover {
  border-color: var(--brand-primary);
  background: var(--bg-subtle);
}

.building-item--active {
  border-color: var(--brand-primary);
  background: var(--brand-light);
}

.building-label {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.45;
}

.building-meta {
  margin-top: 8px;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.empty-select {
  padding: 80px 0;
}

.timeline-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--border-color);
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.timeline-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.case-launch-bar {
  background: var(--bg-subtle);
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 10px 14px;
  margin-bottom: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.launch-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.launch-desc-row {
  max-width: 560px;
}

.applicable-editions-box {
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  border-radius: 8px;
  padding: 10px 14px;
  margin-bottom: 12px;
}

.editions-box-title {
  font-size: 12.5px;
  font-weight: 600;
  color: #166534;
  margin-bottom: 6px;
}

.editions-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.selected-title {
  margin: 0 0 4px;
  font-size: 17px;
  font-weight: 700;
}

.timeline-section {
  margin-top: 12px;
}

.unknown-section {
  margin-top: 24px;
  padding-top: 18px;
  border-top: 1px dashed var(--border-color);
}

.subsection-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 14px;
}

.event-card {
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 12px 14px;
  background: var(--bg-subtle);
}

.event-card--unknown {
  background: #fffbeb;
  border-color: #fde68a;
  margin-bottom: 10px;
}

.event-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.event-body {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13.5px;
  line-height: 1.55;
}

.event-row {
  display: flex;
  align-items: baseline;
  gap: 4px;
  flex-wrap: wrap;
}

.row-label {
  color: var(--text-secondary);
  font-weight: 600;
}

.event-citations {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid rgba(148, 163, 184, 0.25);
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
