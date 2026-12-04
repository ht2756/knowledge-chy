<template>
  <el-drawer
    :model-value="modelValue"
    @update:model-value="$emit('update:modelValue', $event)"
    :title="drawerTitle"
    size="540px"
    destroy-on-close
  >
    <div v-loading="loading" class="drawer-body">
      <el-alert
        v-if="errorMsg || isUnavailable"
        type="warning"
        show-icon
        :closable="false"
        title="原件不可查看 / 未核验"
        :description="errorMsg || evidence?.reason || evidence?.unavailable_reason || '该证据原件暂不可用或尚未完成转录核验，系统不提供伪造链接。'"
      />

      <template v-else-if="evidence">
        <!-- Excel Cell Excerpt -->
        <template v-if="evidence.kind === 'excel_cell'">
          <div class="meta-box">
            <el-descriptions :column="2" border size="small">
              <el-descriptions-item label="证据类型">历史台账单元格摘录</el-descriptions-item>
              <el-descriptions-item label="单元格坐标">
                <el-tag size="small" class="mono-badge">{{ evidence.cell || evidence.cell_ref }}</el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="工作表">{{ evidence.sheet || evidence.sheet_name || '-' }}</el-descriptions-item>
              <el-descriptions-item label="行 / 列">
                第 {{ evidence.row_no ?? '-' }} 行 · {{ evidence.col_letter || '-' }} 列
              </el-descriptions-item>
              <el-descriptions-item label="字段表头" :span="2">
                {{ evidence.header || evidence.field_label || '-' }}
              </el-descriptions-item>
              <el-descriptions-item v-if="evidence.source_file" label="来源文件" :span="2">
                {{ evidence.source_file }}
              </el-descriptions-item>
              <el-descriptions-item label="来源文件指纹" :span="2">
                <span class="mono-badge">{{ formatSha(evidence.source_sha256 || evidence.file_sha256) }}</span>
              </el-descriptions-item>
            </el-descriptions>
          </div>

          <div class="excerpt-box">
            <div class="excerpt-label">脱敏原格摘录内容</div>
            <div class="excerpt-content" data-testid="evidence-cell-value">
              {{ evidence.value ?? '（空）' }}
            </div>
          </div>

          <el-alert
            type="info"
            show-icon
            :closable="false"
            title="证据使用边界"
            description="该单元格内容仅作为历史台账记录溯源，不直接等同本次维修资金审批资格或现场已完工。"
            style="margin-top: 12px"
          />
        </template>

        <!-- Standard Clause + PDF Page -->
        <template v-else-if="evidence.kind === 'clause'">
          <div class="meta-box">
            <el-descriptions :column="2" border size="small">
              <el-descriptions-item label="标准编号" :span="2">
                {{ evidence.edition_id || evidence.standard_code || '-' }}
              </el-descriptions-item>
              <el-descriptions-item label="条款号">
                <el-tag size="small" type="success">{{ evidence.clause_no || '-' }}</el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="文本分栏">
                {{ evidence.text_part || '正文' }}
              </el-descriptions-item>
              <el-descriptions-item label="PDF 物理页码">
                <span v-if="evidence.page_from">
                  第 {{ evidence.page_from }}<span v-if="evidence.page_to && evidence.page_to !== evidence.page_from">-{{ evidence.page_to }}</span> 页
                </span>
                <span v-else>未核定</span>
              </el-descriptions-item>
              <el-descriptions-item label="核验状态">
                <el-tag :type="evidence.available && evidence.transcription_verified !== false ? 'success' : 'warning'" size="small">
                  {{ evidence.available && evidence.transcription_verified !== false ? '已核验原文' : '未核验' }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item v-if="evidence.citation_label" label="引用性质" :span="2">
                <el-tag size="small" type="info">{{ evidence.citation_label }}</el-tag>
              </el-descriptions-item>
              <el-descriptions-item v-if="evidence.doc_sha256" label="标准文件指纹" :span="2">
                <span class="mono-badge">{{ formatSha(evidence.doc_sha256) }}</span>
              </el-descriptions-item>
            </el-descriptions>
          </div>

          <div class="excerpt-box">
            <div class="excerpt-label">条文原文摘录</div>
            <div class="excerpt-content" data-testid="evidence-clause-text">
              {{ evidence.text || evidence.clause_text || evidence.content || '暂无原文' }}
            </div>
          </div>

          <div v-if="canViewPdf" class="pdf-actions">
            <el-button type="primary" size="small" @click="toggleInlinePdf">
              {{ showInlinePdf ? '收起内嵌原页预览' : `在本页预览 PDF 第 ${evidence.page_from || ''} 页` }}
            </el-button>
            <el-link
              :href="pdfUrl"
              target="_blank"
              rel="noopener noreferrer"
              type="primary"
              data-testid="evidence-pdf-link"
            >
              新标签页打开标准 PDF（第 {{ evidence.page_from || '' }} 页）
            </el-link>
          </div>

          <el-alert
            v-else
            type="warning"
            show-icon
            :closable="false"
            title="原件不可查看 / 未核验"
            :description="evidence.reason || '该条文尚未完成原页转录核验或标准 PDF 原件暂不可访问，不提供 PDF 原页跳转链接。'"
            style="margin-top: 12px"
          />

          <div v-if="canViewPdf && showInlinePdf" class="pdf-frame-wrap">
            <iframe
              :src="pdfUrl"
              class="pdf-frame"
              title="标准原件 PDF 预览"
            />
          </div>
        </template>

        <!-- Current Case Fact Evidence -->
        <template v-else-if="evidence.kind === 'case_fact'">
          <div class="meta-box">
            <el-descriptions :column="2" border size="small">
              <el-descriptions-item label="证据类型">当前事项已确认事实</el-descriptions-item>
              <el-descriptions-item label="事实版本">
                <el-tag size="small" type="success">v{{ evidence.fact_version }}</el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="事实标识" :span="2">
                <span class="mono-badge">{{ evidence.fact_key }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="事实项" :span="2">
                {{ evidence.label || '-' }}
              </el-descriptions-item>
              <el-descriptions-item label="信息来源">
                <el-tag size="small" :type="evidence.source === 'user' ? 'primary' : 'info'">
                  {{ formatSourceLabel(evidence.source) }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="核验状态">
                <el-tag size="small" :type="evidence.verify_status === 'confirmed' ? 'success' : 'warning'">
                  {{ evidence.verify_status }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="确认时间" :span="2">
                {{ formatTime(evidence.confirmed_at) || '-' }}
              </el-descriptions-item>
            </el-descriptions>
          </div>

          <div class="excerpt-box">
            <div class="excerpt-label">已记录事实值</div>
            <div class="excerpt-content" data-testid="evidence-case-fact-value">
              {{ formatFactValue(evidence.value) }}
            </div>
          </div>

          <el-alert
            type="info"
            show-icon
            :closable="false"
            title="事实溯源说明"
            description="该记录绑定于当前评估事项及对应事实版本；若后续更正事实，将生成新版本并保留旧版本替代关系。"
            style="margin-top: 12px"
          />
        </template>

        <!-- Neighbor Chunk Reference (Strictly Sanitized) -->
        <template v-else-if="evidence.kind === 'neighbor_chunk'">
          <el-alert
            type="warning"
            show-icon
            :closable="false"
            title="邻楼历史参考（仅作参考，严禁写入本楼结论）"
            description="系统已屏蔽邻楼原始主键、地址、原格坐标与原件路径。此不透明 token 仅限当前事项只读参考，不可跨事项复用。"
            style="margin-bottom: 14px"
          />

          <div class="meta-box">
            <el-descriptions :column="2" border size="small">
              <el-descriptions-item label="脱敏邻楼别名" :span="2">
                <strong data-testid="evidence-neighbor-alias">{{ evidence.neighbor_alias || '-' }}</strong>
              </el-descriptions-item>
              <el-descriptions-item label="评估轨道">
                {{ trackLabel(evidence.track) }}
              </el-descriptions-item>
              <el-descriptions-item label="历史检测日期">
                <el-tag size="small" :type="evidence.date_unknown || !evidence.detection_date ? 'warning' : 'info'">
                  {{ evidence.date_unknown || !evidence.detection_date ? '日期未知（未伪造日期）' : evidence.detection_date }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="结构类型">
                {{ evidence.structure_type || '-' }}
              </el-descriptions-item>
              <el-descriptions-item label="建造年代 / 层数">
                {{ evidence.build_year ? `${evidence.build_year} 年` : '-' }} /
                {{ evidence.floors_count ? `${evidence.floors_count} 层` : '-' }}
              </el-descriptions-item>
              <el-descriptions-item v-if="evidence.edition_era" label="历史标准年代" :span="2">
                {{ evidence.edition_era }}
              </el-descriptions-item>
              <el-descriptions-item v-if="evidence.defect_tags?.length" label="缺陷标签" :span="2">
                <el-tag
                  v-for="tag in evidence.defect_tags"
                  :key="tag"
                  size="small"
                  effect="plain"
                  style="margin-right: 6px"
                >
                  {{ tag }}
                </el-tag>
              </el-descriptions-item>
            </el-descriptions>
          </div>

          <div class="excerpt-box">
            <div class="excerpt-label">许可脱敏摘要</div>
            <div class="excerpt-content" data-testid="evidence-neighbor-summary">
              {{ evidence.summary || '暂无摘要' }}
            </div>
          </div>
        </template>

        <!-- Unverified standard reference (optional M2.4 hybrid search) -->
        <template v-else-if="evidence.kind === 'standard_reference'">
          <el-alert
            type="warning"
            show-icon
            :closable="false"
            title="待核验参考（不可作正式引用）"
            description="以下条目来自标准向量检索，citable=false，仅作检索参考，不构成鉴定依据；正式依据须以已核验条文为准。"
            style="margin-bottom: 14px"
          />
          <div class="meta-box">
            <el-descriptions :column="2" border size="small">
              <el-descriptions-item label="标准版次" :span="2">
                {{ evidence.edition_code || evidence.edition_id || '-' }}
              </el-descriptions-item>
              <el-descriptions-item label="视图">
                {{ evidence.view === 'table' ? '附表' : '条文' }}
              </el-descriptions-item>
              <el-descriptions-item label="条号 / 表号">
                {{ evidence.clause_no || evidence.table_no || '-' }}
              </el-descriptions-item>
              <el-descriptions-item v-if="evidence.parent_clause_no" label="关联条文">
                {{ evidence.parent_clause_no }}
              </el-descriptions-item>
              <el-descriptions-item label="版次状态">
                <el-tag size="small" :type="evidence.edition_status === '废止' ? 'danger' : 'info'">
                  {{ evidence.edition_status || 'unknown' }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="检索得分">
                {{ evidence.score != null ? Number(evidence.score).toFixed(4) : '-' }}
              </el-descriptions-item>
              <el-descriptions-item label="PDF 物理页码">
                <span v-if="evidence.page_from">
                  第 {{ evidence.page_from }}<span v-if="evidence.page_to && evidence.page_to !== evidence.page_from">-{{ evidence.page_to }}</span> 页
                </span>
                <span v-else>未核定</span>
              </el-descriptions-item>
            </el-descriptions>
          </div>
          <div class="excerpt-box">
            <div class="excerpt-label">检索片段摘要</div>
            <div class="excerpt-content">{{ evidence.summary || '暂无摘要' }}</div>
          </div>
        </template>

        <!-- Fallback generic -->
        <template v-else>
          <pre class="raw-json">{{ JSON.stringify(evidence, null, 2) }}</pre>
        </template>
      </template>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '@/api/client'
import { createRequestScope } from '@/api/requestScope'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  evidenceId: { type: String, default: '' },
  caseId: { type: [String, Number], default: '' }
})

defineEmits(['update:modelValue'])
const requests = createRequestScope(() => `${props.caseId}:${props.evidenceId}:${props.modelValue}`)

const loading = ref(false)
const errorMsg = ref('')
const evidence = ref(null)
const showInlinePdf = ref(false)

const drawerTitle = computed(() => {
  if (!evidence.value) return '证据原件摘录'
  if (evidence.value.kind === 'excel_cell') {
    return `原格摘录 · ${evidence.value.cell || evidence.value.cell_ref || ''}`
  }
  if (evidence.value.kind === 'clause') {
    return `条文定位 · 第 ${evidence.value.clause_no || ''} 条`
  }
  if (evidence.value.kind === 'case_fact') {
    return `确认事实 · ${evidence.value.label || evidence.value.fact_key || ''}`
  }
  if (evidence.value.kind === 'neighbor_chunk') {
    return `邻楼参考 · ${evidence.value.neighbor_alias || '脱敏案例'}`
  }
  if (evidence.value.kind === 'standard_reference') {
    return `待核验参考 · ${evidence.value.edition_code || ''} ${evidence.value.clause_no || ''}`.trim()
  }
  return '证据原件摘录'
})

const isUnavailable = computed(() => {
  if (!evidence.value) return false
  // Optional search references have no original to view; they are not "unavailable".
  if (evidence.value.kind === 'standard_reference') return false
  if (evidence.value.available === false || evidence.value.unavailable === true) return true
  if (evidence.value.kind === 'clause' && evidence.value.transcription_verified === false) return true
  return false
})

const canViewPdf = computed(() => {
  if (!evidence.value || evidence.value.kind !== 'clause') return false
  return Boolean(
    evidence.value.available !== false &&
      evidence.value.transcription_verified !== false &&
      evidence.value.pdf_available &&
      (evidence.value.page_from || evidence.value.pdf_url)
  )
})

const pdfUrl = computed(() => {
  if (!canViewPdf.value || !props.evidenceId) return ''
  if (evidence.value.pdf_url) {
    if (evidence.value.page_from && !evidence.value.pdf_url.includes('#page=')) {
      return `${evidence.value.pdf_url}#page=${evidence.value.page_from}`
    }
    return evidence.value.pdf_url
  }
  return api.getEvidencePdfUrl(props.evidenceId, evidence.value.page_from)
})

function formatSha(sha) {
  if (!sha) return '-'
  return sha.length > 20 ? `${sha.slice(0, 16)}...${sha.slice(-8)}` : sha
}

function formatSourceLabel(source) {
  if (source === 'user') return '用户自述'
  if (source === 'excel') return '历史台账'
  if (source === 'extraction') return '结构化抽取'
  return source || '未知来源'
}

function formatTime(iso) {
  if (!iso) return ''
  try {
    return new Date(iso).toLocaleString('zh-CN', { hour12: false })
  } catch {
    return iso
  }
}

function formatFactValue(val) {
  if (val === null || val === undefined) return '（空）'
  if (typeof val === 'object') return val.label || val.value || JSON.stringify(val)
  return String(val)
}

function trackLabel(track) {
  if (track === 'repair_fund') return '专项维修资金 (repair_fund)'
  if (track === 'safety') return '房屋安全性鉴定 (safety)'
  return track || '-'
}

function toggleInlinePdf() {
  showInlinePdf.value = !showInlinePdf.value
}

async function fetchEvidence(id) {
  if (!id) return
  const request = requests.begin('evidence')
  loading.value = true
  errorMsg.value = ''
  evidence.value = null
  showInlinePdf.value = false
  try {
    const data = await api.getEvidence(id, props.caseId || null)
    if (requests.current(request)) evidence.value = data
  } catch (err) {
    if (!requests.current(request)) return
    errorMsg.value = err?.message || '原件不可查看 / 未核验'
  } finally {
    if (requests.current(request)) loading.value = false
  }
}

watch(
  () => [props.modelValue, props.evidenceId, props.caseId],
  ([visible, id]) => {
    requests.invalidate()
    evidence.value = null
    errorMsg.value = ''
    loading.value = false
    showInlinePdf.value = false
    if (visible && id) {
      fetchEvidence(id)
    }
  },
  { immediate: true, flush: 'sync' }
)
onBeforeUnmount(() => requests.invalidate())
</script>

<style scoped>
.drawer-body {
  min-height: 200px;
}

.excerpt-box {
  margin-top: 16px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  overflow: hidden;
}

.excerpt-label {
  background: var(--bg-subtle);
  padding: 8px 12px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  border-bottom: 1px solid var(--border-color);
}

.excerpt-content {
  padding: 12px;
  font-size: 14px;
  line-height: 1.65;
  white-space: pre-wrap;
  background: #ffffff;
}

.pdf-actions {
  margin-top: 14px;
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.pdf-frame-wrap {
  margin-top: 12px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  overflow: hidden;
  height: 440px;
}

.pdf-frame {
  width: 100%;
  height: 100%;
  border: 0;
}

.raw-json {
  background: var(--bg-subtle);
  padding: 12px;
  border-radius: 8px;
  font-size: 12px;
  overflow: auto;
}
</style>
