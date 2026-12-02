<template>
  <div class="report-page" v-loading="loading" :data-case-id="caseId" :data-fact-version="caseData?.fact_version">
    <!-- Persistent Top Disclaimer & Review Status -->
    <div class="disclaimer-bar section-card" data-testid="report-disclaimer-bar">
      <div class="disclaimer-left">
        <el-tag type="warning" effect="dark" size="default" data-testid="review-status-tag">
          {{ reviewStatusLabel }}
        </el-tag>
        <el-tag
          v-if="derivedReviewStatus && derivedReviewStatus !== 'unreviewed'"
          type="info"
          effect="plain"
          size="default"
          data-testid="derived-review-status-tag"
        >
          派生复核状态：{{ derivedReviewStatusLabel }}
        </el-tag>
        <span class="disclaimer-text">
          {{ currentReportJson?.disclaimer || '辅助分析，未经专业鉴定，需现场复核' }}
        </span>
      </div>
      <div class="disclaimer-right">
        <el-button size="small" @click="goBackToQa">返回问答工作台</el-button>
      </div>
    </div>

    <!-- Emergency Banner when emergency_active === true -->
    <el-alert
      v-if="currentReportJson?.emergency_active === true"
      type="error"
      show-icon
      :closable="false"
      class="emergency-banner"
      data-testid="report-emergency-banner"
      title="紧急避险置顶提示（请立即撤离，严禁靠近拍照或量宽）"
      :description="currentReportJson?.emergency_warning || '请立即撤离危险区域、设置地面警戒隔离并联系应急管理/物业及专业处置部门，严禁人员靠近拍照或近距离测量。'"
    />

    <!-- Action Error Alert (409 / 422 ExportBlockedError) -->
    <el-alert
      v-if="actionError"
      type="error"
      show-icon
      closable
      data-testid="report-action-error-alert"
      :title="actionErrorTitle"
      :description="actionError"
      style="margin-bottom: 16px"
      @close="clearActionError"
    />

    <!-- Action Toolbar & Revision Selector -->
    <section class="section-card toolbar-card">
      <div class="toolbar-left">
        <el-button
          type="primary"
          :loading="creatingRevision"
          :disabled="!canFreezeRevision"
          data-testid="freeze-revision-btn"
          @click="freezeNewRevision"
        >
          冻结并生成新报告修订
        </el-button>

        <div v-if="revisions.length" class="revision-selector">
          <span class="muted-text">切换已冻结修订：</span>
          <el-select
            v-model="selectedRevisionId"
            style="width: 300px"
            data-testid="revision-select"
            @change="onSelectRevision"
          >
            <el-option
              v-for="rev in revisions"
              :key="rev.revision_id"
              :label="`修订 #${rev.revision_no} (v${rev.fact_version}) · ${statusText(rev.job_status || rev.render_status)}`"
              :value="rev.revision_id"
            />
          </el-select>
        </div>
      </div>

      <div class="toolbar-right" v-if="activeRevision">
        <el-tag :type="statusTagType(jobStatus)" data-testid="render-status-tag"
          :data-revision-id="activeRevision.revision_id" :data-revision-no="activeRevision.revision_no">
          渲染状态：{{ statusText(jobStatus) }}
        </el-tag>

        <el-button
          v-if="jobStatus === 'failed'"
          type="warning"
          :loading="retrying"
          data-testid="retry-render-btn"
          @click="retryRender"
        >
          重试渲染
        </el-button>

        <el-button
          type="primary"
          plain
          :loading="downloadingFormat === 'docx'"
          :disabled="jobStatus !== 'ready' || revisionLoading"
          data-testid="download-docx-btn"
          @click="downloadFile('docx')"
        >
          下载 Word (DOCX)
        </el-button>

        <el-button
          type="success"
          :loading="downloadingFormat === 'pdf'"
          :disabled="jobStatus !== 'ready' || revisionLoading"
          data-testid="download-pdf-btn"
          @click="downloadFile('pdf')"
        >
          下载中文 PDF
        </el-button>
      </div>
    </section>

    <el-alert
      v-if="jobStatus === 'failed' && renderErrorMsg"
      type="error"
      show-icon
      :closable="false"
      title="PDF / DOCX 渲染失败"
      :description="renderErrorMsg"
      style="margin-bottom: 16px"
      data-testid="render-failed-alert"
    />

    <el-alert
      v-if="activeRevision && (jobStatus === 'pending' || jobStatus === 'rendering')"
      type="info"
      show-icon
      :closable="false"
      title="正在后台渲染中文 DOCX 与 PDF（docxtpl + LibreOffice）"
      description="系统正在自动轮询最新渲染状态，完成后可点击下载 DOCX 或 PDF。未就绪前返回 409 且绝不用旧文件冒充新报告。"
      style="margin-bottom: 16px"
      data-testid="render-pending-alert"
    />

    <el-empty
      v-if="!activeRevision && !loading"
      description="尚未生成冻结报告修订，请点击“冻结并生成新报告修订”"
    />

    <!-- Frozen Report Content (Strictly rendered from report_json; zero AI crosscheck content) -->
    <div v-else-if="currentReportJson" class="report-sheet section-card" data-testid="report-content">
      <div class="report-meta-header">
        <div>
          <h2 class="report-main-title">
            {{ isS7MultiTrack ? '房屋安全与维修资金辅助分析报告' : '房屋维修资金试点辅助分析报告' }}
          </h2>
          <div class="muted-text">
            对象：{{ currentReportJson.building_alias || caseData?.building_alias || '评估楼幢' }} ·
            修订 #{{ activeRevision.revision_no }} ·
            事实版本 v{{ activeRevision.fact_version }} ·
            模板 {{ activeRevision.template_version || currentReportJson.template_version }} ·
            冻结复核态：{{ currentReportJson.review_status || 'unreviewed' }}
          </div>
          <div v-if="currentReportJson.track_label || currentReportJson.tracks?.length" class="muted-text" style="margin-top: 4px">
            评估轨道：{{ currentReportJson.track_label || currentReportJson.tracks.join(' / ') }}
            <span v-if="currentReportJson.selected_editions?.length">
              · 适用现行标准：{{ currentReportJson.selected_editions.join('、') }}
            </span>
          </div>
          <div v-if="activeRevision.pdf_sha256" class="muted-text mono-badge" data-testid="pdf-sha256">
            PDF SHA-256: {{ activeRevision.pdf_sha256 }}
          </div>
          <div v-if="currentReportJson.facts_summary?.length" class="facts-snapshot">
            <span class="muted-text">事实快照：</span>
            <el-tag
              v-for="(fs, idx) in currentReportJson.facts_summary"
              :key="idx"
              size="small"
              :type="fs.verify_status === 'confirmed' ? 'success' : 'warning'"
              effect="plain"
            >
              {{ fs.label }}：{{ fs.value_label }}
            </el-tag>
          </div>
        </div>
      </div>

      <!-- Abolished Standard Warnings -->
      <div
        v-if="currentReportJson.abolished_edition_warnings?.length"
        class="abolished-banner"
        style="margin-bottom: 18px"
        data-testid="report-abolished-warnings"
      >
        <div v-for="w in currentReportJson.abolished_edition_warnings" :key="w.edition_id">
          <strong>{{ w.edition_id }}</strong>：{{ w.warning || '已废止，仅作历史说明' }}
          ｜对应现行版：<strong>{{ w.current_edition_id || '待核' }}</strong>
        </div>
      </div>

      <!-- S7 Per-Track Historical Distribution Reference & Missing Materials -->
      <section
        v-if="reportTrackSections.length"
        class="report-section"
        data-testid="section-track-sections"
      >
        <h3>分轨历史资料参考与缺失材料清单</h3>
        <el-alert
          type="info"
          show-icon
          :closable="false"
          title="各轨道历史资料与规则诊断仅供辅助参考，不代表本楼法定安全评级或维修资金审批结论，报告中不包含 AI 比对单。"
          style="margin-bottom: 12px"
        />
        <div class="track-sections-grid">
          <div
            v-for="ts in reportTrackSections"
            :key="ts.track"
            class="history-item"
            :data-testid="`report-track-${ts.track}`"
          >
            <div class="history-item-head">
              <strong>{{ ts.track_label || ts.track }}</strong>
              <el-tag size="small" :type="ts.backtest_status === 'verified' ? 'success' : 'warning'">
                {{ ts.backtest_status === 'verified' ? '回测已验证' : '未验证 (unverified)' }}
              </el-tag>
              <el-tag size="small" effect="plain">{{ ts.diagnostic_mode || 'rule_only' }}</el-tag>
              <el-tag v-if="ts.hard_blocked" size="small" type="danger">硬规则阻断</el-tag>
            </div>
            <div v-if="ts.selected_editions?.length" class="muted-text" style="margin-bottom: 6px">
              适用标准：{{ ts.selected_editions.join('、') }}
            </div>
            <div v-if="ts.conclusion_summary" class="history-item-content">{{ ts.conclusion_summary }}</div>
            <div v-if="ts.diagnostic_mode !== 'formal_backtest'" class="muted-text"
              :data-testid="`report-catalog-${ts.track}`">
              <div>历史目录样本数：{{ ts.sample_count ?? '未记录' }}</div>
              <div>{{ ts.sample_note || '同机构历史目录统计，非相似度检索，不代表本楼评级或资格。' }}</div>
              <div>正式倾向未启用（当前未绑定已评测检索链）。</div>
            </div>
            <div v-if="showTrackDistribution(ts)" class="track-dist-tags"
              :data-testid="`report-distribution-${ts.track}`">
              <span v-if="ts.diagnostic_mode === 'formal_backtest'" class="muted-text">历史分布（n_eff={{ ts.n_eff ?? 0 }}）：</span>
              <span v-else class="muted-text">同机构历史目录样本分布（非正式倾向）：</span>
              <el-tag
                v-for="(prob, label) in ts.distribution"
                :key="label"
                size="small"
                effect="plain"
              >
                {{ label }}：{{ Math.round(Number(prob) * 100) }}%
              </el-tag>
            </div>
            <div v-if="ts.missing_materials?.length" class="sub-list-block" style="margin-top: 8px">
              <div class="sub-list-label">本轨缺失材料：</div>
              <ul>
                <li v-for="(m, i) in ts.missing_materials" :key="i">{{ m }}</li>
              </ul>
            </div>
            <div v-if="ts.boundary_notes?.length" class="muted-text" style="margin-top: 6px">
              {{ ts.boundary_notes.join('；') }}
            </div>
          </div>
        </div>
      </section>

      <!-- S7 Current Facts Section -->
      <section
        v-if="sectionCurrentFacts?.items?.length"
        class="report-section"
        data-testid="section-current-facts"
      >
        <h3>{{ sectionCurrentFacts.title || '本次确认事实与缺口' }}</h3>
        <div class="history-items">
          <div v-for="(item, idx) in sectionCurrentFacts.items" :key="idx" class="history-item">
            <div class="history-item-head">
              <el-tag size="small" type="primary">本次事实 v{{ item.fact_version }}</el-tag>
              <button
                v-if="item.evidence_id"
                type="button"
                class="evidence-chip"
                @click="openEvidence(item.evidence_id)"
              >
                证据溯源
              </button>
            </div>
            <div class="history-item-content">{{ item.text }}</div>
          </div>
        </div>
      </section>

      <!-- Section 1: 历史事实回放 -->
      <section class="report-section" data-testid="section-history-playback">
        <h3>一、{{ section1.title || '历史事实回放' }}</h3>
        <p v-if="section1.summary" class="section-summary">{{ section1.summary }}</p>
        <div v-if="section1.items?.length" class="history-items">
          <div v-for="(item, idx) in section1.items" :key="idx" class="history-item">
            <div class="history-item-head">
              <el-tag size="small" type="info">{{ item.date || '日期未知' }}</el-tag>
              <el-tag v-if="item.cell_ref" size="small" class="mono-badge">{{ item.cell_ref }}</el-tag>
              <span class="item-field-label">{{ item.field_label }}</span>
              <button
                v-if="item.evidence_id"
                type="button"
                class="evidence-chip"
                @click="openEvidence(item.evidence_id)"
              >
                原格溯源
              </button>
            </div>
            <div class="history-item-content">{{ item.content }}</div>
            <div v-if="item.note" class="muted-text">{{ item.note }}</div>
          </div>
        </div>
        <div v-else class="muted-text">暂无历史事实条目</div>
      </section>

      <!-- S7 Neighbor References Section -->
      <section
        v-if="sectionNeighbors?.items?.length"
        class="report-section"
        data-testid="section-neighbor-references"
      >
        <h3>{{ sectionNeighbors.title || '邻楼历史参考（仅作参考）' }}</h3>
        <p v-if="sectionNeighbors.summary" class="section-summary">{{ sectionNeighbors.summary }}</p>
        <div class="history-items">
          <div v-for="(nb, idx) in sectionNeighbors.items" :key="idx" class="history-item">
            <div class="history-item-head">
              <el-tag size="small" type="warning">邻楼参考</el-tag>
              <strong>{{ nb.alias }}</strong>
              <el-tag size="small" effect="plain">{{ nb.date || '日期未知' }}</el-tag>
              <button
                v-if="nb.evidence_id"
                type="button"
                class="evidence-chip"
                @click="openEvidence(nb.evidence_id)"
              >
                查看脱敏摘要
              </button>
            </div>
            <div class="history-item-content">{{ nb.text }}</div>
            <div v-if="nb.note" class="muted-text">{{ nb.note }}</div>
          </div>
        </div>
      </section>

      <!-- Section 2: 风险与缺证判断 -->
      <section class="report-section" data-testid="section-risk-and-gaps">
        <h3>二、{{ section2.title || '风险与缺证判断' }}</h3>
        <div v-if="section2.conclusions?.length" class="sub-list-block">
          <div class="sub-list-label">核心边界与判断：</div>
          <ul>
            <li v-for="(c, i) in section2.conclusions" :key="i">{{ c }}</li>
          </ul>
        </div>
        <div v-if="section2.missing_materials?.length" class="sub-list-block">
          <div class="sub-list-label">缺失材料清单：</div>
          <ul>
            <li v-for="(m, i) in section2.missing_materials" :key="i">{{ m }}</li>
          </ul>
        </div>
        <div v-if="section2.boundary_notes?.length" class="sub-list-block">
          <div class="sub-list-label">说明与限制：</div>
          <ul>
            <li v-for="(b, i) in section2.boundary_notes" :key="i">{{ b }}</li>
          </ul>
        </div>
      </section>

      <!-- Section 3: 依据条文定位 -->
      <section class="report-section" data-testid="section-clause-references">
        <h3>三、{{ section3.title || '依据条文定位' }}</h3>
        <p v-if="section3.intro" class="section-summary">{{ section3.intro }}</p>
        <div v-if="section3.items?.length" class="clause-items">
          <div v-for="(c, idx) in section3.items" :key="idx" class="clause-item">
            <div class="clause-head">
              <strong>{{ c.edition_code || '京建发〔2010〕272号' }} 第 {{ c.clause_no }} 条</strong>
              <el-tag size="small" effect="plain">{{ c.text_part || '正文' }}</el-tag>
              <el-tag v-if="c.page_no" size="small" type="success">第 {{ c.page_no }} 页</el-tag>
              <el-tag v-if="c.citation_note" size="small" type="info">{{ c.citation_note }}</el-tag>
            </div>
            <div v-if="c.heading" class="muted-text">{{ c.heading }}</div>
            <div class="clause-body">{{ c.summary }}</div>
          </div>
        </div>
        <div v-else class="muted-text">暂无条文定位条目</div>
      </section>

      <!-- Section 4: 建议与免责边界 -->
      <section class="report-section" data-testid="section-recommendations-disclaimer">
        <h3>四、{{ section4.title || '建议与免责边界' }}</h3>
        <ul v-if="section4.recommendations?.length" class="rec-list">
          <li v-for="(rec, i) in section4.recommendations" :key="i">{{ rec }}</li>
        </ul>
        <el-alert
          type="warning"
          show-icon
          :closable="false"
          :title="section4.disclaimer || currentReportJson.disclaimer || '辅助分析，未经专业鉴定，需现场复核'"
          :description="section4.review_status_note || '当前复核状态：unreviewed（未复核），严禁由系统或模型代签。'"
        />
      </section>

      <!-- Validated Claims Appendix -->
      <section v-if="currentReportJson.claims?.length" class="report-section" data-testid="section-claims">
        <h3>已校验陈述四元组（Claims）</h3>
        <div class="history-items">
          <div v-for="(cl, idx) in currentReportJson.claims" :key="idx" class="history-item">
            <div class="history-item-head">
              <el-tag size="small" type="info">{{ cl.subject_type }}</el-tag>
              <span class="mono-badge">{{ cl.subject_id }}</span>
              <el-tag size="small" effect="plain">{{ cl.event_date || '日期未知' }}</el-tag>
              <button
                v-if="cl.evidence_id"
                type="button"
                class="evidence-chip"
                @click="openEvidence(cl.evidence_id)"
              >
                核验绑定证据
              </button>
            </div>
            <div class="history-item-content">{{ cl.text }}</div>
          </div>
        </div>
      </section>
    </div>

    <!-- Field Review Panel (Strictly separated from frozen report_json) -->
    <section
      v-if="activeRevision"
      class="section-card field-review-card"
      data-testid="field-review-panel"
    >
      <div class="review-panel-head">
        <div>
          <h3 style="margin: 0 0 4px">现场复核回流（Field Review）</h3>
          <div class="muted-text">
            冻结报告状态保持 <strong>{{ activeRevision.review_status || 'unreviewed' }}</strong>，派生复核状态：
            <strong>{{ derivedReviewStatusLabel }}</strong>
          </div>
        </div>
        <div class="fact-badges">
          <el-tag
            v-for="tr in activeRevision.reviewed_tracks_real || []"
            :key="`real-${tr}`"
            size="small"
            type="success"
          >
            已正式复核：{{ tr }}
          </el-tag>
          <el-tag
            v-for="tr in activeRevision.reviewed_tracks_test || []"
            :key="`test-${tr}`"
            size="small"
            type="warning"
            effect="plain"
          >
            测试复核记录：{{ tr }}
          </el-tag>
        </div>
      </div>

      <!-- Existing Field Reviews -->
      <div v-if="activeRevision.field_reviews?.length" class="review-records-list">
        <div
          v-for="fr in activeRevision.field_reviews"
          :key="fr.review_id"
          class="history-item"
        >
          <div class="history-item-head">
            <el-tag size="small" :type="fr.verdict === 'agree' ? 'success' : 'warning'">
              {{ fr.verdict === 'agree' ? '同意 (agree)' : '修改结论 (modify)' }}
            </el-tag>
            <el-tag size="small" effect="plain">{{ fr.track }}</el-tag>
            <el-tag size="small" :type="fr.review_kind === 'real' ? 'danger' : 'info'">
              {{ fr.review_kind }}
            </el-tag>
            <span class="muted-text">复核人：{{ fr.reviewer }} · {{ formatTime(fr.reviewed_at) }}</span>
          </div>
          <div v-if="fr.final_grade" class="history-item-content">复核定级/结论：{{ fr.final_grade }}</div>
          <div v-if="fr.reason" class="muted-text" style="margin-top: 4px">意见说明：{{ fr.reason }}</div>
        </div>
      </div>

      <!-- Field Review Entry Form (Capability & Role gated) -->
      <div v-if="canSubmitFieldReview" class="review-form-box" data-testid="field-review-form">
        <el-alert
          v-if="reviewError"
          type="error"
          show-icon
          closable
          data-testid="field-review-error-alert"
          :title="reviewErrorTitle"
          :description="reviewError"
          style="margin-bottom: 12px"
          @close="reviewError = ''"
        />

        <el-form label-position="top">
          <el-row :gutter="12">
            <el-col :xs="24" :sm="8">
              <el-form-item label="复核轨道">
                <el-select v-model="reviewForm.track" style="width: 100%" data-testid="review-track-select">
                  <el-option
                    v-for="tr in caseTracks"
                    :key="tr"
                    :label="tr"
                    :value="tr"
                  />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="8">
              <el-form-item label="复核裁决">
                <el-radio-group v-model="reviewForm.verdict" data-testid="review-verdict-group">
                  <el-radio-button value="agree">同意 (agree)</el-radio-button>
                  <el-radio-button value="modify">修改 (modify)</el-radio-button>
                </el-radio-group>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="8">
              <el-form-item label="复核最终定级 / 结论（可选）">
                <el-input
                  v-model="reviewForm.final_grade"
                  placeholder="例如：符合维修条件 / Bsu级"
                  data-testid="review-final-grade-input"
                />
              </el-form-item>
            </el-col>
          </el-row>

          <el-form-item :label="reviewForm.verdict === 'modify' ? '修改理由（modify 必填）' : '复核备注（可选）'">
            <el-input
              v-model="reviewForm.reason"
              type="textarea"
              :rows="2"
              placeholder="选择 modify 时必须填写非空复核理由"
              data-testid="review-reason-input"
            />
          </el-form-item>

          <el-button
            type="primary"
            :loading="submittingReview"
            data-testid="submit-field-review-btn"
            @click="submitReview"
          >
            提交现场复核意见
          </el-button>
        </el-form>
      </div>

      <el-alert
        v-else
        type="info"
        show-icon
        :closable="false"
        style="margin-top: 12px"
        data-testid="field-review-disabled-notice"
        title="现场复核录入未启用 / 当前身份不可签认"
        :description="fieldReviewDisabledReason"
      />
    </section>

    <EvidenceDrawer v-model="drawerVisible" :evidence-id="activeEvidenceId" :case-id="caseId" />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api, ApiError, newUuid } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceStore } from '@/stores/workspace'
import EvidenceDrawer from '@/components/EvidenceDrawer.vue'
import { createRequestScope, matchesCase, validFactVersion } from '@/api/requestScope'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const workspaceStore = useWorkspaceStore()

const caseId = computed(() => String(route.params.caseId))
const requests = createRequestScope(() => caseId.value)
const initialized = ref(false)
const revisionLoading = ref(false)

const loading = ref(true)
const creatingRevision = ref(false)
const retrying = ref(false)
const downloadingFormat = ref('')

const actionError = ref('')
const actionErrorTitle = ref('操作受阻')

const caseData = ref(null)
const revisions = ref([])
const selectedRevisionId = ref(null)
const revisionDetail = ref(null)
let pollTimer = null

const drawerVisible = ref(false)
const activeEvidenceId = ref('')

// Field review form state
const submittingReview = ref(false)
const reviewError = ref('')
const reviewErrorTitle = ref('复核提交受阻')
const reviewForm = reactive({
  track: 'repair_fund',
  verdict: 'agree',
  final_grade: '',
  reason: ''
})

const activeTurnId = computed(() => {
  const turn = caseData.value?.latest_turn
  return matchesCase(turn, caseId.value) && turn.fact_version === caseData.value?.fact_version
    ? turn.turn_id : null
})

const canFreezeRevision = computed(() => initialized.value && !loading.value && !creatingRevision.value &&
  matchesCase(caseData.value, caseId.value) && validFactVersion(caseData.value?.fact_version) &&
  Number.isInteger(activeTurnId.value) && activeTurnId.value > 0)

const caseTracks = computed(() => {
  const tr = caseData.value?.tracks
  return Array.isArray(tr) && tr.length ? tr : ['repair_fund']
})

const activeRevision = computed(() => {
  if (revisionDetail.value && String(revisionDetail.value.revision_id) === String(selectedRevisionId.value)) {
    return revisionDetail.value
  }
  return revisions.value.find((r) => String(r.revision_id) === String(selectedRevisionId.value)) || null
})

const currentReportJson = computed(() => activeRevision.value?.report_json || null)

const reportTrackSections = computed(() => {
  const version = activeRevision.value?.fact_version
  const report = currentReportJson.value
  if (!validFactVersion(version) || (report?.fact_version != null && report.fact_version !== version)) return []
  if (!Array.isArray(report?.track_sections)) return []
  // Historical reports use their own frozen version, not today's case version.
  return report.track_sections.filter((track) =>
    (track.fact_version == null || track.fact_version === version) &&
    (track.case_id == null || matchesCase(track, caseId.value))
  )
})

function showTrackDistribution(track) {
  return track.distribution && Object.keys(track.distribution).length > 0 &&
    (track.diagnostic_mode === 'formal_backtest' || (Number.isInteger(track.sample_count) && track.sample_count > 0))
}

const isS7MultiTrack = computed(() => {
  const tpl = activeRevision.value?.template_version || currentReportJson.value?.template_version
  return tpl === 's7_multitrack_v1'
})

const jobStatus = computed(() => {
  return (
    activeRevision.value?.job?.status ||
    activeRevision.value?.render_status ||
    activeRevision.value?.job_status ||
    'pending'
  )
})

const renderErrorMsg = computed(() => {
  return (
    activeRevision.value?.job?.error_message ||
    activeRevision.value?.error_message ||
    ''
  )
})

const reviewStatusLabel = computed(() => {
  const rs = currentReportJson.value?.review_status || activeRevision.value?.review_status || 'unreviewed'
  return rs === 'unreviewed' ? 'unreviewed（未复核）' : rs
})

const derivedReviewStatus = computed(() => {
  return activeRevision.value?.derived_review_status || 'unreviewed'
})

const derivedReviewStatusLabel = computed(() => {
  const map = {
    unreviewed: 'unreviewed（未复核）',
    test_reviewed: 'test_reviewed（含隔离测试复核意见）',
    partial_reviewed: 'partial_reviewed（部分轨道已复核）',
    field_reviewed: 'field_reviewed（全轨道正式复核完成）'
  }
  return map[derivedReviewStatus.value] || derivedReviewStatus.value
})

const canSubmitFieldReview = computed(() => {
  return authStore.fieldReviewEnabled && authStore.roleLabel === 'reviewer'
})

const fieldReviewDisabledReason = computed(() => {
  if (!authStore.fieldReviewEnabled) {
    return '服务端现场复核写入开关当前处于关闭状态（FIELD_REVIEW_WRITE_ENABLED=false），报告保持 unreviewed，严禁由模型或系统代签。'
  }
  return `当前账号角色为 ${authStore.roleLabel}，仅授权复核员（reviewer）可录入现场复核结论，绝不伪造复核身份。`
})

const sectionCurrentFacts = computed(() => currentReportJson.value?.sections?.current_facts || null)
const section1 = computed(() => currentReportJson.value?.sections?.history_playback || {})
const sectionNeighbors = computed(() => currentReportJson.value?.sections?.neighbor_references || null)
const section2 = computed(() => currentReportJson.value?.sections?.risk_and_gaps || {})
const section3 = computed(() => currentReportJson.value?.sections?.clause_references || {})
const section4 = computed(() => currentReportJson.value?.sections?.recommendations_and_disclaimer || {})

function clearActionError() {
  actionError.value = ''
  actionErrorTitle.value = '操作受阻'
}

function setActionError(err, defaultTitle) {
  const status = err instanceof ApiError ? err.status : null
  const code = err instanceof ApiError ? err.errorCode : null
  const parts = []
  if (status) parts.push(`HTTP ${status}`)
  if (code) parts.push(`错误码: ${code}`)
  actionErrorTitle.value = parts.length ? `${defaultTitle}（${parts.join(' · ')}）` : defaultTitle
  actionError.value = err?.message || defaultTitle
}

function formatTime(iso) {
  if (!iso) return ''
  try {
    return new Date(iso).toLocaleString('zh-CN', { hour12: false })
  } catch {
    return iso
  }
}

function statusText(status) {
  const map = {
    pending: '排队中 (pending)',
    rendering: '渲染中 (rendering)',
    ready: '已就绪 (ready)',
    failed: '失败 (failed)'
  }
  return map[status] || status || 'pending'
}

function statusTagType(status) {
  if (status === 'ready') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'rendering') return 'primary'
  return 'warning'
}

function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

function schedulePollingIfNeeded() {
  stopPolling()
  if (!selectedRevisionId.value) return
  if (jobStatus.value === 'pending' || jobStatus.value === 'rendering') {
    const scope = requests.capture()
    const revisionId = selectedRevisionId.value
    pollTimer = setTimeout(async () => {
      if (requests.matches(scope) && revisionId === selectedRevisionId.value) await fetchRevisionDetail(revisionId)
    }, 1500)
  }
}

async function fetchRevisionDetail(revId) {
  if (!revId) return
  const request = requests.begin('revision')
  revisionLoading.value = true
  try {
    const detail = await api.getReportRevision(revId)
    if (!requests.current(request) || String(selectedRevisionId.value) !== String(revId)) return
    if (!matchesCase(detail, request.key) || String(detail.revision_id) !== String(revId)) return
    revisionDetail.value = detail
    const idx = revisions.value.findIndex((r) => String(r.revision_id) === String(revId))
    if (idx >= 0) {
      revisions.value[idx] = { ...revisions.value[idx], ...detail }
    }
    schedulePollingIfNeeded()
  } catch (err) {
    if (!requests.current(request)) return
    ElMessage.error(err?.message || '查询报告修订状态失败')
  } finally {
    if (requests.current(request)) revisionLoading.value = false
  }
}

async function loadCaseAndRevisions() {
  const request = requests.begin('case')
  loading.value = true
  initialized.value = false
  stopPolling()
  try {
    const data = await api.getCase(request.key)
    if (!requests.current(request)) return
    if (!matchesCase(data, request.key) || !validFactVersion(data.fact_version) ||
        data.fact_version < (caseData.value?.fact_version || 0)) return
    caseData.value = data
    if (data.capabilities) {
      authStore.mergeCapabilities(data.capabilities)
    }
    if (Array.isArray(data.tracks) && data.tracks.length && !data.tracks.includes(reviewForm.track)) {
      reviewForm.track = data.tracks[0]
    }
    workspaceStore.setCaseContext({
      caseId: data.case_id,
      conversationId: data.conversation_id,
      buildingId: data.building_id,
      buildingLabel: data.building?.display_label || data.building_alias,
      tracks: data.tracks
    })

    const list = Array.isArray(data.report_revisions)
      ? data.report_revisions.filter((revision) => matchesCase(revision, request.key)) : []
    revisions.value = [...list].sort((a, b) => (b.revision_no || 0) - (a.revision_no || 0))

    if (revisions.value.length > 0) {
      const keep =
        selectedRevisionId.value &&
        revisions.value.some((r) => String(r.revision_id) === String(selectedRevisionId.value))
      if (!keep) {
        selectedRevisionId.value = revisions.value[0].revision_id
      }
      await fetchRevisionDetail(selectedRevisionId.value)
    } else {
      selectedRevisionId.value = null
      revisionDetail.value = null
    }
    if (requests.current(request)) initialized.value = true
  } catch (err) {
    if (!requests.current(request)) return
    setActionError(err, '加载报告状态失败')
    ElMessage.error(err?.message || '加载报告状态失败')
  } finally {
    if (requests.current(request)) loading.value = false
  }
}

async function onSelectRevision(revId) {
  stopPolling()
  selectedRevisionId.value = revId
  revisionDetail.value = null
  clearActionError()
  await fetchRevisionDetail(revId)
}

async function freezeNewRevision() {
  if (!canFreezeRevision.value) return
  const scope = requests.capture()
  const version = caseData.value.fact_version
  const turnId = activeTurnId.value
  creatingRevision.value = true
  clearActionError()
  try {
    const created = await api.createReportRevision(scope.key, {
      turn_id: turnId,
      expected_fact_version: version,
      idempotency_key: newUuid()
    })
    if (!requests.matches(scope)) return
    const frozen = created.report_json
    if (!matchesCase(frozen, scope.key) || !created.revision_id) {
      throw new Error('冻结响应的事项、事实版本或修订身份不匹配')
    }
    let revision = { ...created, case_id: frozen.case_id, fact_version: frozen.fact_version,
      turn_id: turnId, job_status: created.status }
    // S3's immutable JSON predates fact_version; verify the persisted revision
    // metadata instead of inventing a version or changing the frozen schema.
    if (frozen.fact_version == null && created.template_version === 's3_repair_fund_v1' &&
        frozen.schema_version === 's3-report-v1') {
      revision = await api.getReportRevision(created.revision_id)
      if (!requests.matches(scope)) return
    }
    if (!matchesCase(revision, scope.key) || revision.fact_version !== version ||
        revision.revision_id !== created.revision_id) {
      throw new Error('冻结响应的事项、事实版本或修订身份不匹配')
    }
    ElMessage.success(`已冻结修订 #${created.revision_no || created.revision_id}，正在后台渲染 DOCX/PDF`)
    stopPolling()
    requests.begin('case')
    revisions.value = [revision, ...revisions.value.filter((r) => r.revision_id !== created.revision_id)]
    selectedRevisionId.value = created.revision_id
    revisionDetail.value = revision
    await fetchRevisionDetail(created.revision_id)
  } catch (err) {
    if (!requests.matches(scope)) return
    if (err instanceof ApiError && err.status === 409) {
      setActionError(err, '版本冲突（409）')
      ElMessage.warning(err.message || '事实版本已变更，已刷新最新状态')
      await loadCaseAndRevisions()
    } else if (err instanceof ApiError && err.status === 422) {
      setActionError(err, '报告冻结被阻断（422）')
      ElMessage.error(err.message || 'Claim 校验未通过，禁止冻结导出')
    } else {
      setActionError(err, '冻结报告失败')
      ElMessage.error(err?.message || '冻结报告失败')
    }
  } finally {
    if (requests.matches(scope)) creatingRevision.value = false
  }
}

async function retryRender() {
  if (!selectedRevisionId.value || retrying.value) return
  const request = requests.begin('action')
  const revId = selectedRevisionId.value
  retrying.value = true
  clearActionError()
  try {
    await api.retryReportRevision(revId)
    if (!requests.current(request) || selectedRevisionId.value !== revId) return
    ElMessage.success('已重新提交 DOCX/PDF 渲染任务')
    await fetchRevisionDetail(revId)
  } catch (err) {
    if (!requests.current(request) || selectedRevisionId.value !== revId) return
    setActionError(err, '重试渲染失败')
    ElMessage.error(err?.message || '重试渲染失败')
  } finally {
    if (requests.current(request)) retrying.value = false
  }
}

async function downloadFile(format) {
  if (!selectedRevisionId.value || jobStatus.value !== 'ready' || revisionLoading.value || downloadingFormat.value) return
  const scope = requests.capture()
  const revId = selectedRevisionId.value
  downloadingFormat.value = format
  clearActionError()
  try {
    const revNo = activeRevision.value?.revision_no || selectedRevisionId.value
    await api.downloadReportFile(
      selectedRevisionId.value,
      format,
      `house_safety_case_${caseId.value}_rev_${revNo}.${format}`
    )
  } catch (err) {
    if (!requests.matches(scope) || selectedRevisionId.value !== revId) return
    if (err instanceof ApiError && err.status === 409) {
      setActionError(err, '下载未就绪（409）')
      ElMessage.warning(err.message || '报告尚未渲染就绪（409）')
      await fetchRevisionDetail(selectedRevisionId.value)
    } else {
      setActionError(err, '下载失败')
      ElMessage.error(err?.message || '下载失败')
    }
  } finally {
    if (requests.matches(scope)) downloadingFormat.value = ''
  }
}

async function submitReview() {
  if (!selectedRevisionId.value || submittingReview.value) return
  const scope = requests.capture()
  const revId = selectedRevisionId.value
  if (reviewForm.verdict === 'modify' && !reviewForm.reason.trim()) {
    reviewErrorTitle.value = '输入校验未通过（422）'
    reviewError.value = '选择 modify 时必须填写非空复核理由'
    return
  }
  submittingReview.value = true
  reviewError.value = ''
  try {
    await api.submitFieldReview(revId, {
      track: reviewForm.track,
      verdict: reviewForm.verdict,
      final_grade: reviewForm.final_grade,
      reason: reviewForm.reason
    })
    if (!requests.matches(scope) || selectedRevisionId.value !== revId) return
    ElMessage.success('现场复核意见已记录（已冻结原件保持不变）')
    reviewForm.reason = ''
    await fetchRevisionDetail(revId)
  } catch (err) {
    if (!requests.matches(scope) || selectedRevisionId.value !== revId) return
    const status = err instanceof ApiError ? err.status : null
    reviewErrorTitle.value = status ? `现场复核提交受阻（HTTP ${status}）` : '现场复核提交受阻'
    reviewError.value = err?.message || '现场复核提交失败'
    ElMessage.error(reviewError.value)
  } finally {
    if (requests.matches(scope)) submittingReview.value = false
  }
}

function openEvidence(evidenceId) {
  activeEvidenceId.value = evidenceId
  drawerVisible.value = true
}

function goBackToQa() {
  router.push({ name: 'case-qa', params: { caseId: caseId.value } })
}

watch(
  () => route.params.caseId,
  (newId) => {
    requests.invalidate()
    stopPolling()
    initialized.value = false
    loading.value = true
    caseData.value = null
    revisions.value = []
    revisionDetail.value = null
    revisionLoading.value = false
    creatingRevision.value = false
    retrying.value = false
    downloadingFormat.value = ''
    submittingReview.value = false
    reviewError.value = ''
    reviewForm.reason = ''
    reviewForm.final_grade = ''
    drawerVisible.value = false
    activeEvidenceId.value = ''
    workspaceStore.reset()
    if (newId) {
      selectedRevisionId.value = null
      clearActionError()
      loadCaseAndRevisions()
    }
  },
  { immediate: true, flush: 'sync' }
)

onBeforeUnmount(() => {
  requests.invalidate()
  stopPolling()
})
</script>

<style scoped>
.disclaimer-bar {
  padding: 12px 18px;
  margin-bottom: 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  background: #fffbeb;
  border-color: #fcd34d;
  flex-wrap: wrap;
}

.disclaimer-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.disclaimer-text {
  font-weight: 700;
  color: #92400e;
  font-size: 14px;
}

.toolbar-card {
  padding: 14px 18px;
  margin-bottom: 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.revision-selector {
  display: flex;
  align-items: center;
  gap: 8px;
}

.report-sheet {
  padding: 26px 30px;
  margin-bottom: 18px;
}

.report-meta-header {
  padding-bottom: 16px;
  border-bottom: 2px solid var(--border-color);
  margin-bottom: 20px;
}

.facts-snapshot {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.report-main-title {
  margin: 0 0 6px;
  font-size: 20px;
  font-weight: 700;
}

.report-section {
  margin-bottom: 24px;
}

.report-section h3 {
  margin: 0 0 10px;
  font-size: 16px;
  font-weight: 700;
  color: var(--text-primary);
  padding-left: 10px;
  border-left: 4px solid var(--brand-primary);
}

.section-summary {
  margin: 0 0 10px;
  font-size: 14px;
  line-height: 1.6;
}

.track-sections-grid,
.history-items,
.clause-items,
.review-records-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.track-dist-tags {
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.history-item,
.clause-item {
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 10px 14px;
  background: var(--bg-subtle);
}

.history-item-head,
.clause-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}

.item-field-label {
  font-weight: 600;
  font-size: 13.5px;
}

.history-item-content,
.clause-body {
  font-size: 14px;
  line-height: 1.6;
  white-space: pre-wrap;
}

.sub-list-block {
  margin-bottom: 10px;
}

.sub-list-label {
  font-weight: 600;
  font-size: 13.5px;
  margin-bottom: 4px;
}

.sub-list-block ul,
.rec-list {
  margin: 0;
  padding-left: 20px;
  font-size: 14px;
  line-height: 1.65;
}

.rec-list {
  margin-bottom: 12px;
}

.field-review-card {
  padding: 20px 24px;
}

.review-panel-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.fact-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.review-form-box {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--border-color);
}
</style>
