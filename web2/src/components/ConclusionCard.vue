<template>
  <div class="conclusion-card">
    <div class="conclusion-head">
      <span class="head-icon">
        <el-icon :size="16"><CircleCheckFilled /></el-icon>
      </span>
      <div class="head-copy">
        <div class="head-title-row">
          <h3>{{ conclusion.excel ? conclusion.excel.title : '评估结论' }}</h3>
          <span v-if="conclusion.excel?.severity_badge" class="severity-pill">
            {{ conclusion.excel.severity_badge }}
          </span>
        </div>
        <span>{{ conclusion.statusText || '基于已确认事实与规则核查' }}</span>
      </div>
      <button
        type="button"
        class="rules-link"
        title="查看历史档案与依据"
        aria-label="查看历史档案与依据"
        @click="$emit('show-rules')"
      >
        <span>历史档案与依据</span>
        <el-icon :size="12"><ArrowRight /></el-icon>
      </button>
    </div>

    <p v-if="!conclusion.excel" class="headline">{{ conclusion.headline }}</p>

    <div v-if="conclusion.excel" class="excel-grid">
      <div class="excel-row">
        <span class="excel-label">鉴定结论-现场检查检测情况及主要损坏</span>
        <p class="excel-val">{{ conclusion.excel.damage_and_inspection }}</p>
      </div>
      <div class="excel-row">
        <span class="excel-label">鉴定结论-鉴定结论</span>
        <p class="excel-val excel-code">{{ conclusion.excel.conclusion_code }}</p>
      </div>
      <div class="excel-row">
        <span class="excel-label">鉴定结论-鉴定结论名称</span>
        <p class="excel-val excel-strong">{{ conclusion.excel.conclusion_name }}</p>
      </div>
      <div class="excel-row">
        <span class="excel-label">鉴定结论-鉴定结论解释</span>
        <p class="excel-val">{{ conclusion.excel.conclusion_explanation }}</p>
      </div>
      <div class="excel-row">
        <span class="excel-label">鉴定结论-验算评级结果</span>
        <p class="excel-val">{{ conclusion.excel.rating_result }}</p>
      </div>
      <div v-if="conclusion.excel.suggestion_conclusion" class="excel-row excel-suggestion">
        <span class="excel-label">处理建议结论</span>
        <p class="excel-val">{{ conclusion.excel.suggestion_conclusion }}</p>
      </div>
    </div>

    <ul v-if="conclusion.lines.length" class="conclusion-lines">
      <li v-for="(line, index) in conclusion.lines" :key="index">{{ line }}</li>
    </ul>

    <div v-if="conclusion.missing.length" class="missing-block">
      <button type="button" class="missing-toggle" @click="showMissing = !showMissing">
        <span>待补材料 {{ conclusion.missing.length }} 项</span>
        <el-icon :size="12" :class="{ 'is-open': showMissing }"><ArrowDown /></el-icon>
      </button>
      <ol v-show="showMissing" class="missing-list">
        <li v-for="(item, index) in conclusion.missing" :key="index">{{ item }}</li>
      </ol>
    </div>

    <div class="conclusion-foot">
      <span class="basis">{{ conclusion.basis }}</span>
      <span v-if="conclusion.tracks?.length" class="tracks">
        {{ conclusion.tracks.map(trackLabel).join(' / ') }}
      </span>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { ArrowDown, ArrowRight, CircleCheckFilled } from '@element-plus/icons-vue'
import { trackLabel } from '@/utils/format'

defineProps({
  conclusion: { type: Object, required: true }
})

defineEmits(['show-rules'])

const showMissing = ref(false)
</script>

<style scoped>
.conclusion-card {
  margin: 22px 0 8px;
  padding: 18px 20px 16px;
  border: 1px solid #dfe7f7;
  border-radius: 16px;
  background:
    radial-gradient(circle at 100% 0%, rgba(77, 107, 254, 0.06), transparent 42%),
    #fbfcff;
}

.conclusion-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}

.head-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex-shrink: 0;
  border-radius: 9px;
  background: #e8edff;
  color: var(--brand-primary);
}

.head-copy {
  flex: 1;
  min-width: 0;
  line-height: 1.35;
}

.head-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.severity-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  background: #edf2ff;
  border: 1px solid #d5e0ff;
  color: #3554c7;
  font-size: 11px;
  font-weight: 600;
}

.excel-grid {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 6px;
}

.excel-row {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 9px 12px;
  border-radius: 10px;
  background: #ffffff;
  border: 1px solid #eaedf5;
}

.excel-label {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
}

.excel-val {
  margin: 0;
  font-size: 13.5px;
  color: var(--text-primary);
  line-height: 1.65;
  white-space: pre-wrap;
}

.excel-strong {
  font-weight: 600;
  color: #1f3366;
}

.excel-code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12.5px;
  color: #364fc7;
}

.excel-suggestion {
  background: #f5f8ff;
  border-color: #d7e2fb;
}

.head-copy h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--text-primary);
}

.head-copy span {
  font-size: 11.5px;
  color: var(--text-muted);
}

.rules-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
  padding: 4px 8px;
  border-radius: 7px;
  color: var(--brand-primary);
  font-size: 12px;
}

.rules-link:hover {
  background: var(--brand-soft);
}

.urgent-line {
  margin: 0 0 10px;
  padding-left: 10px;
  border-left: 3px solid #e05252;
  color: #a33232;
  font-size: 13px;
  line-height: 1.65;
}

.headline {
  margin: 0;
  color: var(--text-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.7;
}

.conclusion-lines {
  margin: 10px 0 0;
  padding-left: 19px;
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1.75;
}

.conclusion-lines li {
  margin: 4px 0;
}

.missing-block {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed #dfe4ef;
}

.missing-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 0;
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 600;
}

.missing-toggle:hover {
  color: var(--brand-primary);
}

.missing-toggle .is-open {
  transform: rotate(180deg);
}

.missing-list {
  margin: 8px 0 0;
  padding-left: 20px;
  color: var(--text-muted);
  font-size: 12.5px;
  line-height: 1.75;
}

.missing-list li {
  margin: 3px 0;
}

.conclusion-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid #eef1f7;
  color: #9aa0ab;
  font-size: 11px;
}

.tracks {
  white-space: nowrap;
}

@media (max-width: 640px) {
  .conclusion-card {
    padding: 14px;
  }

  .head-copy span {
    display: none;
  }

  .rules-link span {
    display: none;
  }
}
</style>
