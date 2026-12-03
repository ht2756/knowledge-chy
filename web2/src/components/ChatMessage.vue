<template>
  <div class="message" :class="wrapperClass">
    <template v-if="isSelection">
      <div class="user-row">
        <div class="selection-bubble">
          <span class="selection-label">已选择</span>
          <span class="selection-text">{{ message.label }}</span>
        </div>
        <span class="avatar avatar-user">你</span>
      </div>
    </template>

    <template v-else-if="message.role === 'user'">
      <div class="user-row">
        <div class="user-bubble">{{ message.content }}</div>
        <span class="avatar avatar-user">你</span>
      </div>
    </template>

    <template v-else>
      <div class="assistant-row">
        <span class="avatar avatar-assistant">
          <el-icon :size="15"><OfficeBuilding /></el-icon>
        </span>
        <div class="assistant-body">
          <div class="assistant-meta">
            <span class="author">评估助手</span>
            <span class="time">{{ timeText }}</span>
          </div>

          <div class="answer" :class="{ 'is-collapsed': isCollapsed }">
            <template v-for="(block, index) in visibleBlocks" :key="index">
              <h4 v-if="block.type === 'heading'" class="answer-heading">{{ block.text }}</h4>
              <p v-else-if="block.type === 'note'" class="answer-note">{{ block.text }}</p>
              <p v-else-if="block.type === 'paragraph'" class="answer-paragraph">{{ block.text }}</p>
              <ol v-else-if="block.ordered" class="answer-list answer-list--ordered">
                <li v-for="(item, itemIndex) in block.items" :key="itemIndex">
                  <span v-for="(line, lineIndex) in item.split('\n')" :key="lineIndex" class="list-line">{{ line }}</span>
                </li>
              </ol>
              <ul v-else class="answer-list">
                <li v-for="(item, itemIndex) in block.items" :key="itemIndex">
                  <span v-for="(line, lineIndex) in item.split('\n')" :key="lineIndex" class="list-line">{{ line }}</span>
                </li>
              </ul>
            </template>
          </div>

          <button v-if="isCollapsed" type="button" class="expand-button" @click="expanded = true">
            <span>展开完整回答</span>
            <el-icon :size="12"><ArrowDown /></el-icon>
          </button>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ArrowDown, OfficeBuilding } from '@element-plus/icons-vue'
import { formatTime, parseAnswer } from '@/utils/format'

const props = defineProps({
  message: { type: Object, required: true },
  collapsed: { type: Boolean, default: false }
})

const expanded = ref(false)

const isSelection = computed(() => props.message.role === 'selection')
const blocks = computed(() => (isSelection.value ? [] : parseAnswer(props.message.content)))
const isCollapsed = computed(() =>
  props.collapsed && !expanded.value && blocks.value.length > 3
)
const visibleBlocks = computed(() =>
  isCollapsed.value ? blocks.value.slice(0, 2) : blocks.value
)
const wrapperClass = computed(() => ({
  'is-user': props.message.role === 'user' || isSelection.value,
  'is-selection': isSelection.value
}))
const timeText = computed(() => {
  if (isSelection.value) return formatTime(props.message.at)
  return formatTime(props.message.created_at)
})

function intentLabel(intent) {
  const map = {
    history_playback: '历史回放',
    new_case: '新事项',
    recurrence_check: '复发核查',
    emergency_report: '紧急上报',
    fact_confirm: '事实确认'
  }
  return map[intent] || intent
}
</script>

<style scoped>
.message {
  padding: 14px 0;
}

.message.is-selection {
  padding: 6px 0;
}

.user-row {
  display: flex;
  align-items: flex-start;
  justify-content: flex-end;
  gap: 10px;
  padding-left: 18%;
}

.user-bubble,
.selection-bubble {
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

.selection-bubble {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 1px;
  padding: 7px 13px;
  background: #e8f0fb;
  color: #24437c;
}

.selection-label {
  font-size: 10.5px;
  color: #6b7f9e;
  letter-spacing: 0.04em;
}

.selection-text {
  font-size: 13px;
  font-weight: 600;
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

.message.is-selection .avatar-user {
  width: 24px;
  height: 24px;
  font-size: 10px;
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
}

.assistant-body {
  flex: 1;
  min-width: 0;
}

.assistant-meta {
  display: flex;
  align-items: center;
  gap: 7px;
  min-height: 22px;
  margin-bottom: 4px;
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

.time {
  margin-left: auto;
  color: #adb1b9;
  font-size: 10.5px;
}

.answer {
  color: var(--text-primary);
  font-size: 14.5px;
  line-height: 1.78;
  word-break: break-word;
}

.answer.is-collapsed {
  position: relative;
  max-height: 168px;
  overflow: hidden;
  mask-image: linear-gradient(to bottom, #000 62%, transparent 100%);
}

.answer-heading {
  margin: 16px 0 6px;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 650;
  letter-spacing: 0.06em;
}

.answer-heading:first-child {
  margin-top: 0;
}

.answer-paragraph {
  margin: 6px 0;
  white-space: pre-wrap;
}

.answer-note {
  margin: 6px 0;
  padding: 7px 11px;
  border-left: 2px solid #dfe5f5;
  border-radius: 0 6px 6px 0;
  background: #fafbfe;
  color: var(--text-muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.answer-list {
  margin: 6px 0;
  padding-left: 20px;
}

.answer-list--ordered {
  padding-left: 22px;
}

.answer-list li {
  margin: 3px 0;
  padding-left: 2px;
}

.answer-list li::marker {
  color: #a6acb8;
}

.list-line {
  display: block;
}

.expand-button {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-top: 6px;
  padding: 3px 8px 3px 0;
  color: var(--brand-primary);
  font-size: 12px;
}

.expand-button:hover {
  color: var(--brand-strong);
}

@media (max-width: 640px) {
  .user-row {
    padding-left: 8%;
  }

  .answer {
    font-size: 14px;
  }

  .assistant-row {
    gap: 9px;
  }

  .avatar-assistant {
    width: 26px;
    height: 26px;
    border-radius: 8px;
  }
}
</style>
