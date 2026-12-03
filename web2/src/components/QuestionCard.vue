<template>
  <div class="question-block">
    <div class="assistant-row">
      <span class="avatar avatar-assistant">
        <el-icon :size="15"><OfficeBuilding /></el-icon>
      </span>
      <div class="assistant-body">
        <div class="assistant-meta">
          <span class="author">评估助手</span>
          <span class="meta-pill">待确认</span>
          <el-tooltip v-if="question.why_asked" :content="question.why_asked" placement="top">
            <span class="why-dot" title="查看追问说明">?</span>
          </el-tooltip>
        </div>

        <p class="question-prompt">{{ question.prompt }}</p>

        <div class="question-options" :class="{ 'is-busy': busy }">
          <button
            v-for="option in options"
            :key="option.value"
            type="button"
            class="option-chip"
            :class="{ 'is-unknown': isUnknownOption(option) }"
            :disabled="busy"
            @click="$emit('answer', question, option)"
          >
            {{ option.label }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { OfficeBuilding } from '@element-plus/icons-vue'
import { isUnknownOption, questionOptions } from '@/utils/format'

const props = defineProps({
  question: { type: Object, required: true },
  total: { type: Number, default: 1 },
  busy: { type: Boolean, default: false }
})

defineEmits(['answer'])

const options = computed(() => questionOptions(props.question))
</script>

<style scoped>
.question-block {
  padding: 14px 0 6px;
}

.assistant-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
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

.avatar-assistant {
  background: linear-gradient(145deg, #5b78ff, #3d5bf0);
  color: #ffffff;
  box-shadow: 0 4px 10px rgba(77, 107, 254, 0.18);
}

.assistant-body {
  flex: 1;
  min-width: 0;
}

.assistant-meta {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
  min-height: 22px;
  margin-bottom: 6px;
  color: var(--text-muted);
  font-size: 11.5px;
}

.author {
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 600;
}

.meta-pill {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--bg-subtle);
  color: var(--text-muted);
  font-size: 10.5px;
}

.why-dot {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 15px;
  height: 15px;
  border: 1px solid #d5d9e2;
  border-radius: 50%;
  color: #9ba0aa;
  font-size: 10px;
  cursor: help;
}

.question-prompt {
  margin: 0 0 6px;
  color: var(--text-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.6;
}

.question-why {
  margin: 0 0 12px;
  color: var(--text-muted);
  font-size: 12.5px;
  line-height: 1.65;
}

.question-options {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.option-chip {
  padding: 7px 14px;
  border: 1px solid #d5ddf0;
  border-radius: 999px;
  background: #ffffff;
  color: #2b4a8b;
  font-size: 13px;
  line-height: 1.35;
  transition: all 0.15s ease;
}

.option-chip:hover:not(:disabled) {
  border-color: var(--brand-primary);
  background: var(--brand-soft);
  color: var(--brand-strong);
  transform: translateY(-1px);
}

.option-chip:active:not(:disabled) {
  transform: translateY(0);
}

.option-chip.is-unknown {
  border-style: dashed;
  border-color: #d9dce3;
  color: var(--text-muted);
}

.option-chip.is-unknown:hover:not(:disabled) {
  border-color: #bfc6d4;
  background: var(--bg-subtle);
  color: var(--text-secondary);
}

.option-chip:disabled {
  cursor: default;
  opacity: 0.55;
}

.question-hint {
  margin: 10px 0 0;
  color: #a3a8b2;
  font-size: 11.5px;
}

@media (max-width: 640px) {
  .assistant-row {
    gap: 9px;
  }

  .avatar-assistant {
    width: 26px;
    height: 26px;
    border-radius: 8px;
  }

  .question-prompt {
    font-size: 14.5px;
  }
}
</style>
