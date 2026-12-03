<template>
  <aside class="rules-panel" :class="{ 'is-highlighted': highlight }">
    <div class="rules-head">
      <div class="head-copy">
        <div class="head-title">
          <h2>历史档案与研判依据</h2>
          <el-tooltip
            content="展示该楼历史检测档案（按时间顺序）、已确认事实、规则核查状态与参考条文。"
            placement="bottom"
          >
            <span class="info-dot">i</span>
          </el-tooltip>
        </div>
        <p>历史档案明细与每条结论的依据</p>
      </div>
    </div>

    <div class="rules-scroll">
      <section class="rule-section">
        <div class="section-head">
          <h3>历史档案记载</h3>
          <span class="section-note">{{ displayArchiveCount }} 条</span>
        </div>
        <div v-if="!historyEvents.length && !historyItems.length" class="empty-note">
          当前楼幢暂无已发布的历史检测档案。
        </div>
        <div v-else-if="historyEvents.length" class="archive-timeline">
          <article
            v-for="(ev, idx) in historyEvents"
            :key="ev.event_key || idx"
            class="archive-card"
          >
            <div class="archive-card-head">
              <span class="archive-date">{{ ev.date_label || ev.detection_date || '日期未知' }}</span>
              <span v-if="ev.track" class="archive-track" :class="`is-${ev.track}`">
                {{ trackLabel(ev.track) }}
              </span>
            </div>
            <dl class="archive-dl">
              <div class="archive-row">
                <dt>问题</dt>
                <dd>{{ ev.damage_desc || '未记录' }}</dd>
              </div>
              <div class="archive-row">
                <dt>项目类型名称</dt>
                <dd>{{ ev.project_type || '未记录' }}</dd>
              </div>
              <div class="archive-row">
                <dt>鉴定类型</dt>
                <dd>{{ formatAppraisalType(ev) }}</dd>
              </div>
              <div class="archive-row">
                <dt>依据</dt>
                <dd>{{ formatBasis(ev) }}</dd>
              </div>
              <div class="archive-row">
                <dt>结论 / 鉴定结论名称</dt>
                <dd class="is-conclusion">{{ formatConclusion(ev) }}</dd>
              </div>
              <div v-if="ev.suggestion" class="archive-row">
                <dt>处理建议</dt>
                <dd>{{ ev.suggestion }}</dd>
              </div>
            </dl>
          </article>
        </div>
        <ul v-else class="history-list">
          <li v-for="(item, index) in historyItems" :key="index" class="history-item">
            <div class="history-meta">
              <span>{{ item.date || '日期未知' }}</span>
              <span>{{ item.cell_ref }}</span>
            </div>
            <div class="history-field">{{ item.field_label }}</div>
            <p class="history-content">{{ item.content }}</p>
          </li>
        </ul>
      </section>

      <section class="rule-section">
        <div class="section-head">
          <h3>已确认事实</h3>
          <span class="section-note">{{ facts.length }} 项</span>
        </div>
        <div v-if="!facts.length" class="empty-note">还没有确认事实，先在左侧对话中确认即可。</div>
        <ul v-else class="fact-list">
          <li v-for="fact in facts" :key="fact.fact_id || fact.question_id || fact.fact_key" class="fact-item">
            <span class="fact-label">{{ fact.label || fact.fact_key }}</span>
            <span class="fact-value" :class="{ 'is-unknown': fact.verify_status === 'unknown' }">
              {{ formatFactValue(fact) }}
            </span>
          </li>
        </ul>
      </section>

      <section class="rule-section">
        <div class="section-head">
          <h3>规则结论</h3>
          <span v-if="planMode" class="section-note">{{ planMode }}</span>
        </div>
        <div v-if="hasPendingQuestions && !hasImmediateStop" class="empty-note">
          问答进行中，确认全部必核信息后生成完整规则结论。
        </div>
        <div v-else-if="!tracks.length" class="empty-note">
          完成问答后，这里会生成分轨规则结论。
        </div>
        <div v-else class="rule-list">
          <div v-for="track in tracks" :key="track.track" class="rule-item">
            <div class="rule-item-head">
              <span class="rule-dot" :class="dotClass(track)" />
              <strong>{{ trackLabel(track.track) }}</strong>
              <span class="mode-pill">{{ modeLabel(track.mode) }}</span>
            </div>
            <p>{{ track.reason_detail || '待问答完成后生成' }}</p>
            <div v-if="blockReasons(track).length" class="reason-tags">
              <span v-for="reason in blockReasons(track)" :key="reason" class="reason-tag">{{ reason }}</span>
            </div>
          </div>
        </div>
      </section>

      <section v-if="questionBasis.length" class="rule-section">
        <div class="section-head">
          <h3>本轮追问依据</h3>
          <span class="section-note">{{ questionBasis.length }} 条</span>
        </div>
        <ul class="basis-list">
          <li v-for="item in questionBasis" :key="item.key" class="basis-item">
            <span class="basis-ref">{{ item.clauseRef }}</span>
            <span class="basis-prompt">{{ item.prompt }}</span>
            <p v-if="item.whyAsked" class="basis-why">{{ item.whyAsked }}</p>
          </li>
        </ul>
      </section>

      <section class="rule-section">
        <div class="section-head">
          <h3>历史样本分布</h3>
          <span v-if="sampleTotal" class="section-note">{{ sampleTotal }} 条</span>
        </div>
        <div v-if="!distributionTracks.length" class="empty-note">暂无同机构历史样本分布。</div>
        <div v-else class="distribution-list">
          <div v-for="track in distributionTracks" :key="track.track" class="distribution-block">
            <div class="distribution-title">
              <span>{{ trackLabel(track.track) }}</span>
              <span class="distribution-count">{{ track.sample_count || 0 }} 条</span>
            </div>
            <div v-for="entry in distributionEntries(track)" :key="entry.key" class="distribution-row">
              <span class="distribution-label">{{ gradeLabel(entry.key) }}</span>
              <span class="distribution-bar">
                <i :style="{ width: `${Math.max(entry.percent, 3)}%` }" />
              </span>
              <span class="distribution-percent">{{ entry.percent }}%</span>
            </div>
          </div>
        </div>
        <p v-if="distributionTracks.length" class="section-footnote">
          同机构历史目录统计，不是相似度检索，也不代表本楼评级。
        </p>
      </section>

      <section class="rule-section">
        <div class="section-head">
          <h3>历史同类样本</h3>
          <span class="section-note">{{ samples.length }} 条</span>
        </div>
        <div v-if="!samples.length" class="empty-note">暂无与当前评估关联的历史样本。</div>
        <ul v-else class="sample-list">
          <li v-for="(sample, index) in samples" :key="sample.key || index" class="sample-item">
            <div class="sample-head">
              <strong>{{ sample.alias }}</strong>
              <span v-if="sample.grade" class="sample-grade">{{ sample.grade }}</span>
            </div>
            <div v-if="sample.meta" class="sample-meta">{{ sample.meta }}</div>
            <div v-if="sample.tags?.length" class="sample-tags">
              <span v-for="tag in sample.tags" :key="tag">{{ tag }}</span>
            </div>
            <p v-if="sample.summary" class="sample-summary">{{ sample.summary }}</p>
            <button type="button" class="sample-detail-button" @click="openSampleDetail(sample)">
              查看详情
            </button>
          </li>
        </ul>
      </section>

      <section class="rule-section">
        <div class="section-head">
          <h3>参考条文</h3>
          <span class="section-note">{{ clauses.length }} 条</span>
        </div>
        <div v-if="!clauses.length" class="empty-note">
          本轮没有可溯源到原页的条文；规则出处见上方追问依据。
        </div>
        <ul v-else class="clause-list">
          <li v-for="clause in clauses" :key="clause.evidence_id" class="clause-item">
            <button
              type="button"
              class="clause-button"
              :class="{ 'is-disabled': !clause.pdf_available }"
              :disabled="!clause.pdf_available"
              @click="openClause(clause)"
            >
              <span class="clause-top">
                <strong>{{ clause.clause_no || clause.title }}</strong>
                <span v-if="clause.pdf_available" class="clause-open">查看原页</span>
              </span>
              <span class="clause-summary">{{ clause.summary || clause.citation_label }}</span>
              <span class="clause-meta">{{ clause.citation_label || clause.title }}</span>
            </button>
          </li>
        </ul>
      </section>

      <div class="rules-foot">
        <span>仅作辅助研判</span>
      </div>
    </div>

    <el-dialog
      v-model="sampleDialogVisible"
      width="720px"
      class="sample-detail-dialog"
      append-to-body
      destroy-on-close
    >
      <template #header>
        <div v-if="activeSample" class="sample-dialog-head">
          <div class="sample-dialog-copy">
            <h3>{{ activeSample.alias }}</h3>
            <p>历史同类样本详情 · 按报告口径展示</p>
          </div>
          <span v-if="activeSample.grade" class="sample-dialog-grade">{{ activeSample.grade }}</span>
        </div>
      </template>

      <div v-if="activeSample" class="sample-report" v-loading="sampleDetailLoading">
        <section class="sample-report-section">
          <h4>一、时间、地点与鉴定类型</h4>
          <dl class="sample-report-grid">
            <div class="sample-report-field">
              <dt>检测时间</dt>
              <dd>{{ detailDetectionDate(activeSample.detail) }}</dd>
            </div>
            <div class="sample-report-field is-wide">
              <dt>地址</dt>
              <dd>{{ addressText(activeSample.detail) }}</dd>
            </div>
            <div class="sample-report-field">
              <dt>编号</dt>
              <dd>{{ buildingCodeText(activeSample.detail) }}</dd>
            </div>
            <div class="sample-report-field">
              <dt>鉴定类型</dt>
              <dd>{{ appraisalTypeText(activeSample.detail) }}</dd>
            </div>
            <div class="sample-report-field">
              <dt>工程轨道</dt>
              <dd>{{ activeSample.detail.track ? trackLabel(activeSample.detail.track) : '未记录' }}</dd>
            </div>
            <div class="sample-report-field">
              <dt>依据年代</dt>
              <dd>{{ versionText(activeSample.detail) }}</dd>
            </div>
          </dl>
        </section>

        <section class="sample-report-section">
          <h4>二、房屋结构概况</h4>
          <dl class="sample-report-grid">
            <div class="sample-report-field">
              <dt>结构类型</dt>
              <dd>{{ activeSample.detail.structureType || '未记录' }}</dd>
            </div>
            <div class="sample-report-field">
              <dt>建造年代</dt>
              <dd>{{ activeSample.detail.buildYear ? `${activeSample.detail.buildYear} 年` : '未记录' }}</dd>
            </div>
            <div class="sample-report-field">
              <dt>层数</dt>
              <dd>{{ activeSample.detail.floorsCount ? `${activeSample.detail.floorsCount} 层` : '未记录' }}</dd>
            </div>
            <div class="sample-report-field">
              <dt>问题标签</dt>
              <dd>{{ activeSample.detail.defectTags.length ? activeSample.detail.defectTags.join('、') : '未记录' }}</dd>
            </div>
          </dl>
        </section>

        <section class="sample-report-section">
          <h4>三、项目与鉴定依据</h4>
          <dl class="sample-report-grid">
            <div class="sample-report-field">
              <dt>项目类型名称</dt>
              <dd>{{ activeSample.detail.projectType || '未记录' }}</dd>
            </div>
            <div class="sample-report-field is-wide">
              <dt>鉴定依据</dt>
              <dd>{{ editionsText(activeSample.detail) }}</dd>
            </div>
          </dl>
        </section>

        <section class="sample-report-section">
          <h4>四、现场情况</h4>
          <p class="sample-report-text">
            {{ activeSample.detail.damageDesc || activeSample.detail.summary || '未记录现场情况。' }}
          </p>
          <div v-if="activeSample.detail.defectTags.length" class="sample-report-tags">
            <span v-for="tag in activeSample.detail.defectTags" :key="tag">{{ tag }}</span>
          </div>
        </section>

        <section class="sample-report-section">
          <h4>五、鉴定结论</h4>
          <p class="sample-report-text is-conclusion">{{ conclusionText(activeSample.detail) }}</p>
        </section>

        <section class="sample-report-section">
          <h4>六、处理建议</h4>
          <p class="sample-report-text">{{ activeSample.detail.suggestion || '未记录处理建议。' }}</p>
        </section>
      </div>
    </el-dialog>
  </aside>
</template>

<script setup>
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import {
  formatFactValue,
  gradeLabel,
  modeLabel,
  trackLabel
} from '@/utils/format'

const props = defineProps({
  caseId: { type: String, default: '' },
  facts: { type: Array, default: () => [] },
  tracks: { type: Array, default: () => [] },
  neighborReferences: { type: Array, default: () => [] },
  clauses: { type: Array, default: () => [] },
  planMeta: { type: Object, default: null },
  questionBasis: { type: Array, default: () => [] },
  historyItems: { type: Array, default: () => [] },
  historyEvents: { type: Array, default: () => [] },
  historySummary: { type: String, default: '' },
  hasPendingQuestions: { type: Boolean, default: false },
  highlight: { type: Boolean, default: false }
})

const displayArchiveCount = computed(() =>
  props.historyEvents.length || props.historyItems.length
)

const hasImmediateStop = computed(() =>
  props.tracks.some((track) =>
    ['hit_reverse_exclusion'].includes(String(track?.reason_code || ''))
  )
)

function formatAppraisalType(ev) {
  const parts = [ev?.appraisal_name, ev?.appraisal_type]
    .map((x) => String(x || '').trim())
    .filter(Boolean)
  return [...new Set(parts)].join(' / ') || '未记录'
}

function formatBasis(ev) {
  if (ev?.basis_text) return ev.basis_text
  if (Array.isArray(ev?.basis_list) && ev.basis_list.length) {
    return ev.basis_list.join('、')
  }
  return '未记录'
}

function formatConclusion(ev) {
  const name = String(ev?.conclusion_name || '').trim()
  const raw = String(ev?.conclusion_raw || '').trim()
  const grade = String(ev?.grade_raw || '').trim()
  const items = [name, raw, grade].filter(Boolean)
  const unique = [...new Set(items)]
  return unique.join(' ｜ ') || '未记录'
}

const planMode = computed(() => {
  if (!props.planMeta?.mode) return ''
  const map = {
    purpose_clarification: '确认鉴定类型',
    tier1_mandatory: '必核问题',
    tier2_information_gain: '信息增益追问',
    tier2_entropy_gain: '信息增益追问',
    tier2_gap_order: '补问缺口',
    mixed: '必核 + 信息增益',
    stopped: '追问已收口'
  }
  return map[props.planMeta.mode] || props.planMeta.mode
})

const distributionTracks = computed(() =>
  props.tracks.filter((track) => {
    const distribution = track?.distribution
    return distribution && typeof distribution === 'object' && Object.keys(distribution).length > 0
  })
)

const sampleTotal = computed(() =>
  distributionTracks.value.reduce((sum, track) => sum + (Number(track.sample_count) || 0), 0)
)

const sampleDialogVisible = ref(false)
const activeSample = ref(null)
const sampleDetailLoading = ref(false)

function parseAliasParts(alias) {
  const text = String(alias || '').trim()
  const match = text.match(/^(.*?)\s*（编号\s*([^）]+)）$/)
  if (!match) return { address: '', code: '' }
  return { address: match[1].trim(), code: match[2].trim() }
}

function normalizeDetail(source = {}) {
  const tags = source.defect_tags ?? source.defectTags
  const editions = source.editions
  const editionDetails = source.edition_details ?? source.editionDetails
  const alias = source.neighbor_alias || source.alias || ''
  const parsedAlias = parseAliasParts(alias)
  return {
    evidenceId: source.evidence_id || source.evidenceId || '',
    alias,
    address: source.address || parsedAlias.address || '',
    buildingCode: source.building_code || source.buildingCode || parsedAlias.code || '',
    track: source.track || '',
    editionEra: source.edition_era || source.editionEra || '',
    structureType: source.structure_type || source.structureType || '',
    buildYear: source.build_year ?? source.buildYear ?? null,
    floorsCount: source.floors_count ?? source.floorsCount ?? null,
    defectTags: Array.isArray(tags) ? [...tags] : [],
    summary: source.summary || source.damage_summary || '',
    detectionDate: source.detection_date || source.detectionDate || '',
    dateUnknown: Boolean(source.date_unknown ?? source.dateUnknown),
    projectType: source.project_type || source.projectType || '',
    damageDesc: source.damage_desc || source.damageDesc || '',
    appraisalName: source.appraisal_name || source.appraisalName || '',
    appraisalType: source.appraisal_type || source.appraisalType || '',
    gradeCode: source.grade_code || source.gradeCode || '',
    gradeRaw: source.grade_raw || source.gradeRaw || '',
    conclusionRaw: source.conclusion_raw || source.conclusionRaw || '',
    suggestion: source.suggestion || '',
    editions: Array.isArray(editions) ? [...editions] : [],
    editionDetails: Array.isArray(editionDetails) ? editionDetails.map((item) => ({ ...item })) : []
  }
}

function mergeDetail(base, fresh) {
  const merged = { ...base }
  for (const key of Object.keys(merged)) {
    // 详情接口只能返回脱敏别名；保留列表里已按权限展示的地点/编号。
    if (key === 'alias') continue
    const value = fresh[key]
    if (Array.isArray(value)) {
      if (value.length) merged[key] = value
    } else if (value !== '' && value !== null && value !== undefined) {
      merged[key] = value
    }
  }
  return merged
}

const samples = computed(() => {
  if (props.neighborReferences.length) {
    return props.neighborReferences.slice(0, 6).map((reference, index) => {
      const detail = normalizeDetail(reference)
      const meta = [
        reference.structure_type,
        reference.build_year ? `${reference.build_year} 年建` : '',
        reference.floors_count ? `${reference.floors_count} 层` : '',
        reference.detection_date || (reference.date_unknown ? '日期未知' : '')
      ].filter(Boolean).join(' · ')
      return {
        key: reference.evidence_id || `ref-${index}`,
        alias: reference.neighbor_alias || `邻楼样本-${String(index + 1).padStart(2, '0')}`,
        grade: '',
        meta,
        tags: detail.defectTags,
        summary: reference.summary || '',
        detail
      }
    })
  }

  const flattened = []
  for (const track of props.tracks) {
    for (const neighbor of Array.isArray(track.neighbors) ? track.neighbors : []) {
      const detail = normalizeDetail({
        alias: neighbor.alias,
        track: track.track,
        edition_era: neighbor.edition_era,
        detection_date: neighbor.detection_date,
        structure_type: neighbor.structure_type,
        build_year: neighbor.build_year,
        floors_count: neighbor.floors_count,
        defect_tags: neighbor.defect_tags,
        damage_desc: neighbor.damage_summary,
        suggestion: neighbor.suggestion,
        grade_code: neighbor.label
      })
      flattened.push({
        key: `${track.track}-${neighbor.alias || flattened.length}`,
        alias: neighbor.alias || `邻楼样本-${String(flattened.length + 1).padStart(2, '0')}`,
        grade: gradeLabel(neighbor.label),
        meta: [trackLabel(track.track), neighbor.edition_era, neighbor.detection_date]
          .filter(Boolean)
          .join(' · '),
        tags: [],
        summary: '',
        detail
      })
      if (flattened.length >= 6) break
    }
    if (flattened.length >= 6) break
  }
  return flattened
})

async function openSampleDetail(sample) {
  activeSample.value = sample
  sampleDialogVisible.value = true
  const evidenceId = sample?.detail?.evidenceId
  if (!evidenceId) return
  sampleDetailLoading.value = true
  try {
    const fresh = await api.getEvidence(evidenceId, props.caseId || null)
    if (fresh && sampleDialogVisible.value && activeSample.value?.key === sample.key) {
      const detail = mergeDetail(sample.detail, normalizeDetail(fresh))
      activeSample.value = { ...sample, detail }
    }
  } catch (error) {
    // 列表已带基础信息；详情接口不可用时静默降级，不打断阅读。
  } finally {
    sampleDetailLoading.value = false
  }
}

function detailDetectionDate(detail) {
  return detail?.detectionDate || '日期未知'
}

function isMaskedAlias(alias) {
  return /^邻楼参考-/.test(String(alias || '').trim())
}

function addressText(detail) {
  if (detail?.address) return detail.address
  if (isMaskedAlias(detail?.alias)) return '脱敏不展示'
  return '未记录'
}

function buildingCodeText(detail) {
  if (detail?.buildingCode) return detail.buildingCode
  if (isMaskedAlias(detail?.alias)) return '脱敏不展示'
  return '未记录'
}

function appraisalTypeText(detail) {
  const parts = [detail?.appraisalName, detail?.appraisalType]
    .map((value) => String(value || '').trim())
    .filter(Boolean)
  return [...new Set(parts)].join(' / ') || '未记录'
}

function editionsText(detail) {
  const items = (Array.isArray(detail?.editionDetails) ? detail.editionDetails : [])
    .map((item) => {
      const name = String(item?.name || '').trim()
      const edition = String(item?.edition_id || '').trim()
      if (name && edition) return `${name}（${edition}）`
      return name || edition
    })
    .filter(Boolean)
  if (items.length) return [...new Set(items)].join('、')
  if (Array.isArray(detail?.editions) && detail.editions.length) {
    return detail.editions.join('、')
  }
  return detail?.editionEra || '未记录'
}

function versionText(detail) {
  const versions = (Array.isArray(detail?.editionDetails) ? detail.editionDetails : [])
    .map((item) => String(item?.version || '').trim())
    .filter(Boolean)
  if (versions.length) {
    return [...new Set(versions)].map((version) => `${version} 年版`).join('、')
  }
  const years = (Array.isArray(detail?.editions) ? detail.editions : [])
    .map((edition) => (String(edition).match(/(\d{4})/) || [])[1])
    .filter(Boolean)
  if (years.length) {
    return [...new Set(years)].map((year) => `${year} 年版`).join('、')
  }
  const era = String(detail?.editionEra || '').trim()
  const eraYear = (era.match(/(\d{4})/) || [])[1]
  return eraYear ? `${eraYear} 年版` : era || '未记录'
}

function conclusionText(detail) {
  const items = [detail?.conclusionRaw, detail?.gradeRaw]
    .map((value) => String(value || '').trim())
    .filter(Boolean)
  const gradeText = detail?.gradeCode ? gradeLabel(detail.gradeCode) : ''
  if (gradeText && !items.some((item) => gradeText.includes(item) || item.includes(gradeText))) {
    items.push(gradeText)
  }
  return [...new Set(items)].join(' ｜ ') || '未记录'
}

function distributionEntries(track) {
  const distribution = track?.distribution || {}
  return Object.entries(distribution)
    .map(([key, value]) => ({
      key,
      percent: Math.round((Number(value) || 0) * 100)
    }))
    .sort((left, right) => right.percent - left.percent)
}

function blockReasons(track) {
  const code = String(track?.reason_code || '')
  if (!code || code === 'rule_only_no_formal_backtest' || code === 'safety_unverified_prototype') {
    return []
  }
  const map = {
    current_emergency: '即时险情',
    hit_reverse_exclusion: '反向排除',
    unknown_reverse_exclusion: '排除项未知',
    missing_completion_evidence: '缺完工证据',
    online_retrieval_not_bound: '检索链未绑定'
  }
  return [map[code] || code]
}

function dotClass(track) {
  const text = `${track?.reason_detail || ''} ${track?.reason_code || ''}`
  if (/硬阻断|不得输出|即时险情|反向排除/.test(text)) return 'is-danger'
  if (/无法确认|缺少|未知|待核|缺证|未绑定/.test(text)) return 'is-warning'
  return 'is-ok'
}

function openClause(clause) {
  if (!clause?.pdf_available) return
  const url = clause.pdf_url || api.getEvidencePdfUrl(clause.evidence_id, clause.page_from)
  window.open(url, '_blank', 'noopener')
}
</script>

<style scoped>
.rules-panel {
  display: flex;
  flex-direction: column;
  width: 400px;
  flex-shrink: 0;
  height: 100%;
  min-height: 0;
  background: #fafafb;
  border-left: 1px solid var(--border-color);
  transition: box-shadow 0.25s ease;
}

.rules-panel.is-highlighted {
  box-shadow: inset 3px 0 0 var(--brand-primary);
}

.rules-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 18px 13px;
  border-bottom: 1px solid var(--border-color);
}

.head-title {
  display: flex;
  align-items: center;
  gap: 6px;
}

.head-title h2 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 700;
  color: var(--text-primary);
}

.head-copy p {
  margin: 2px 0 0;
  color: var(--text-muted);
  font-size: 11.5px;
}

.info-dot {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 13px;
  height: 13px;
  border: 1px solid #c8ccd5;
  border-radius: 50%;
  color: #9ba0aa;
  font-size: 9px;
  font-style: normal;
  font-weight: 700;
  cursor: help;
}

.rules-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 4px 18px 18px;
}

.rule-section {
  padding: 15px 0 14px;
  border-bottom: 1px solid #ededf1;
}

.rule-section:last-of-type {
  border-bottom: 0;
}

.section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 9px;
}

.section-head h3 {
  margin: 0;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.04em;
}

.section-note {
  color: #a3a8b2;
  font-size: 10.5px;
}

.empty-note {
  padding: 4px 0;
  color: #a5aab3;
  font-size: 12px;
  line-height: 1.65;
}

.rule-item + .rule-item {
  margin-top: 12px;
  padding-top: 11px;
  border-top: 1px dashed #ececf1;
}

.rule-item-head {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 4px;
}

.rule-item-head strong {
  color: var(--text-primary);
  font-size: 12.5px;
  font-weight: 650;
}

.rule-dot {
  width: 7px;
  height: 7px;
  flex-shrink: 0;
  border-radius: 50%;
  background: #b6bcc7;
}

.rule-dot.is-danger {
  background: #dc5a5a;
}

.rule-dot.is-warning {
  background: #e5a23b;
}

.rule-dot.is-ok {
  background: #3eae6a;
}

.mode-pill {
  margin-left: auto;
  padding: 1px 6px;
  border-radius: 999px;
  background: #f1f2f6;
  color: #8d93a0;
  font-size: 10px;
}

.rule-item p {
  margin: 0;
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.7;
}

.reason-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 6px;
}

.reason-tag {
  padding: 1px 6px;
  border-radius: 4px;
  background: #fff7ed;
  color: #b26b16;
  font-size: 10px;
}

.fact-list,
.sample-list,
.clause-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.fact-item {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  padding: 5px 0;
  border-bottom: 1px dashed #efeff3;
}

.fact-item:last-child {
  border-bottom: 0;
}

.fact-label {
  flex: 1;
  min-width: 0;
  color: var(--text-secondary);
  font-size: 11.5px;
  line-height: 1.5;
}

.fact-value {
  flex-shrink: 0;
  max-width: 45%;
  color: #2f4f86;
  font-size: 11.5px;
  font-weight: 600;
  text-align: right;
}

.fact-value.is-unknown {
  color: #a08044;
  font-weight: 500;
}

.basis-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.basis-item {
  padding: 7px 0;
  border-bottom: 1px dashed #efeff3;
}

.basis-item:last-child {
  border-bottom: 0;
}

.basis-ref {
  display: block;
  color: #4c66a3;
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.5;
}

.basis-prompt {
  display: block;
  margin-top: 2px;
  color: var(--text-secondary);
  font-size: 11.5px;
  line-height: 1.55;
}

.basis-why {
  margin: 3px 0 0;
  color: #9aa0ab;
  font-size: 10.5px;
  line-height: 1.55;
}

.history-summary {
  margin: 0 0 8px;
  color: #9aa0ab;
  font-size: 10px;
  line-height: 1.55;
}

.history-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.history-item {
  padding: 8px 0;
  border-bottom: 1px dashed #efeff3;
}

.history-item:last-child {
  border-bottom: 0;
}

.history-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: #a3a8b2;
  font-family: var(--font-mono);
  font-size: 9.5px;
}

.history-field {
  margin-top: 2px;
  color: #4c66a3;
  font-size: 11px;
  font-weight: 600;
}

.history-content {
  margin: 3px 0 0;
  color: var(--text-secondary);
  font-size: 11px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.history-toggle {
  margin-top: 7px;
  padding: 0;
  color: var(--brand-primary);
  font-size: 10.5px;
}

.history-toggle:hover {
  color: var(--brand-strong);
}

.archive-timeline {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.archive-card {
  padding: 10px 11px;
  border: 1px solid #e7e9f1;
  border-radius: 10px;
  background: #ffffff;
}

.archive-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
  padding-bottom: 6px;
  border-bottom: 1px dashed #ededf3;
}

.archive-date {
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: 11.5px;
  font-weight: 700;
}

.archive-track {
  padding: 1px 7px;
  border-radius: 999px;
  background: #eef2ff;
  color: #3657c7;
  font-size: 10px;
  font-weight: 600;
}

.archive-track.is-safety {
  background: #fff1f2;
  color: #b43c4e;
}

.archive-dl {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin: 0;
}

.archive-row {
  display: grid;
  grid-template-columns: 88px 1fr;
  gap: 8px;
  align-items: baseline;
  font-size: 11px;
  line-height: 1.55;
}

.archive-row dt {
  color: #888f9c;
  font-weight: 500;
}

.archive-row dd {
  margin: 0;
  color: var(--text-secondary);
  word-break: break-word;
}

.archive-row dd.is-conclusion {
  color: #24437c;
  font-weight: 600;
}

.distribution-block + .distribution-block {
  margin-top: 13px;
}

.distribution-title {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 5px;
  color: var(--text-secondary);
  font-size: 11.5px;
  font-weight: 600;
}

.distribution-count {
  color: #a3a8b2;
  font-size: 10px;
  font-weight: 400;
}

.distribution-row {
  display: flex;
  align-items: center;
  gap: 7px;
  margin: 4px 0;
}

.distribution-label {
  width: 88px;
  flex-shrink: 0;
  overflow: hidden;
  color: var(--text-muted);
  font-size: 10.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.distribution-bar {
  flex: 1;
  height: 6px;
  overflow: hidden;
  border-radius: 999px;
  background: #ececf2;
}

.distribution-bar i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: linear-gradient(90deg, #8fa6ff, #4d6bfe);
}

.distribution-percent {
  width: 30px;
  flex-shrink: 0;
  color: #8f95a1;
  font-family: var(--font-mono);
  font-size: 10px;
  text-align: right;
}

.section-footnote {
  margin: 8px 0 0;
  color: #a9adb6;
  font-size: 10px;
  line-height: 1.5;
}

.sample-item {
  padding: 8px 0;
  border-bottom: 1px dashed #efeff3;
}

.sample-item:last-child {
  border-bottom: 0;
}

.sample-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.sample-head strong {
  color: var(--text-primary);
  font-size: 12px;
  font-weight: 600;
}

.sample-grade {
  flex-shrink: 0;
  color: #6b7d9f;
  font-size: 10px;
}

.sample-meta {
  margin-top: 1px;
  color: #9aa0ab;
  font-size: 10.5px;
}

.sample-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 5px;
}

.sample-tags span {
  padding: 1px 5px;
  border-radius: 4px;
  background: #f1f3f8;
  color: #7d8492;
  font-size: 9.5px;
}

.sample-summary {
  margin: 5px 0 0;
  color: var(--text-muted);
  font-size: 11px;
  line-height: 1.6;
}

.sample-detail-button {
  margin-top: 7px;
  padding: 3px 10px;
  border: 1px solid #d9deea;
  border-radius: 6px;
  background: #ffffff;
  color: var(--brand-primary);
  font-size: 10.5px;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.sample-detail-button:hover {
  border-color: var(--brand-primary);
  background: #f6f8ff;
}

.sample-dialog-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.sample-dialog-copy h3 {
  margin: 0;
  color: var(--text-primary);
  font-size: 16px;
  font-weight: 700;
  line-height: 1.4;
}

.sample-dialog-copy p {
  margin: 2px 0 0;
  color: #8d93a0;
  font-size: 11.5px;
}

.sample-dialog-grade {
  flex-shrink: 0;
  padding: 3px 10px;
  border-radius: 999px;
  background: #eef2ff;
  color: #3657c7;
  font-size: 11px;
  font-weight: 600;
}

:global(.sample-detail-dialog) {
  max-width: calc(100vw - 32px);
}

:global(.sample-detail-dialog .el-dialog__body) {
  padding-top: 6px;
  padding-bottom: 18px;
}

.sample-report {
  max-height: 64vh;
  overflow-y: auto;
  padding-right: 4px;
}

.sample-report-section {
  padding: 11px 0;
  border-top: 1px dashed #ececf1;
}

.sample-report-section h4 {
  margin: 0 0 8px;
  color: #2f4f86;
  font-size: 12.5px;
  font-weight: 700;
  letter-spacing: 0.02em;
}

.sample-report-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 18px;
  margin: 0;
}

.sample-report-field {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
  font-size: 12px;
  line-height: 1.6;
}

.sample-report-field.is-wide {
  grid-column: 1 / -1;
}

.sample-report-field dt {
  flex-shrink: 0;
  width: 78px;
  color: #8a909c;
}

.sample-report-field dd {
  min-width: 0;
  margin: 0;
  color: #333a45;
  word-break: break-word;
}

.sample-report-text {
  margin: 0;
  color: #333a45;
  font-size: 12.5px;
  line-height: 1.8;
  white-space: pre-wrap;
  word-break: break-word;
}

.sample-report-text.is-conclusion {
  color: #24437c;
  font-weight: 600;
}

.sample-report-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 7px;
}

.sample-report-tags span {
  padding: 1px 7px;
  border-radius: 4px;
  background: #f1f3f8;
  color: #6f7684;
  font-size: 10px;
}

@media (max-width: 640px) {
  .sample-report-grid {
    grid-template-columns: 1fr;
  }

  .sample-report {
    max-height: 70vh;
  }
}

.clause-item + .clause-item {
  margin-top: 7px;
}

.clause-button {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  padding: 8px 9px;
  border: 1px solid #ebebf0;
  border-radius: 8px;
  background: #ffffff;
  text-align: left;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.clause-button:hover:not(:disabled) {
  border-color: #c9d3f2;
  background: #fbfcff;
}

.clause-button.is-disabled {
  cursor: default;
  opacity: 0.72;
}

.clause-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.clause-top strong {
  color: #2f4f86;
  font-size: 11.5px;
  font-weight: 650;
}

.clause-open {
  color: var(--brand-primary);
  font-size: 9.5px;
}

.clause-summary {
  color: var(--text-muted);
  font-size: 10.5px;
  line-height: 1.55;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.clause-meta {
  color: #b0b4bc;
  font-size: 9.5px;
}

.rules-foot {
  display: flex;
  justify-content: flex-start;
  gap: 8px;
  padding-top: 12px;
  color: #b0b4bc;
  font-size: 9.5px;
}

@media (max-width: 1199px) {
  .rules-panel {
    width: 100%;
    border-left: 0;
    background: var(--bg-sidebar);
  }
}
</style>
