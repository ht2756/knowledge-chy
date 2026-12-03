<template>
  <div class="composer-area">
    <div v-if="showQuickPrompts && quickPrompts.length" class="quick-row">
      <button
        v-for="prompt in quickPrompts"
        :key="prompt.label"
        type="button"
        class="quick-chip"
        :disabled="sending"
        @click="fire(prompt.text)"
      >
        {{ prompt.label }}
      </button>
    </div>

    <div class="composer-box" :class="{ 'is-disabled': sending }">
      <textarea
        ref="textareaRef"
        v-model="draft"
        class="composer-input"
        rows="1"
        :placeholder="placeholderText"
        :disabled="sending"
        @input="autosize"
        @keydown="onKeydown"
      />
      <button
        type="button"
        class="send-button"
        :disabled="!draft.trim() || sending"
        title="发送"
        @click="submit"
      >
        <el-icon :size="17"><Promotion /></el-icon>
      </button>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref } from 'vue'
import { Promotion } from '@element-plus/icons-vue'

const props = defineProps({
  sending: { type: Boolean, default: false },
  hasQuestion: { type: Boolean, default: false },
  showQuickPrompts: { type: Boolean, default: false },
  placeholder: { type: String, default: '' },
  prompts: { type: Array, default: null }
})

const emit = defineEmits(['send'])

const textareaRef = ref(null)
const draft = ref('')

const placeholderText = computed(() =>
  props.placeholder ||
  (props.hasQuestion
    ? '或直接输入补充说明…'
    : '输入现场情况或继续提问…')
)

const DEFAULT_PROMPTS = [
  { label: '查询历史记录', text: '请查询该楼历史检测记录，以及当年审核引用的标准条文。' },
  { label: '保修期内报修', text: '同一部位在保修期内再次报修，请核查是否属于修后复发，以及是否仍在保修责任范围内。' },
  { label: '申请维修资金', text: '拟申请住宅专项维修资金，请核查是否符合使用条件。' }
]

const quickPrompts = computed(() =>
  Array.isArray(props.prompts) && props.prompts.length ? props.prompts : DEFAULT_PROMPTS
)

function autosize() {
  const element = textareaRef.value
  if (!element) return
  element.style.height = 'auto'
  element.style.height = `${Math.min(element.scrollHeight, 168)}px`
}

function onKeydown(event) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    submit()
  }
}

function submit() {
  const text = draft.value.trim()
  if (!text || props.sending) return
  emit('send', text)
  draft.value = ''
  nextTick(autosize)
}

function fire(text) {
  if (props.sending) return
  draft.value = ''
  emit('send', text)
  nextTick(autosize)
}
</script>

<style scoped>
.composer-area {
  flex-shrink: 0;
  width: 100%;
  max-width: 860px;
  margin: 0 auto;
  padding: 6px 24px 16px;
  background: linear-gradient(to bottom, rgba(255, 255, 255, 0), #ffffff 26%);
}

.quick-row {
  display: flex;
  gap: 7px;
  flex-wrap: wrap;
  padding: 0 2px 9px;
}

.quick-chip {
  padding: 5px 10px;
  border: 1px solid var(--border-color);
  border-radius: 999px;
  background: #ffffff;
  color: var(--text-secondary);
  font-size: 11.5px;
  line-height: 1.35;
  transition: all 0.15s ease;
}

.quick-chip:hover:not(:disabled) {
  border-color: #cdd6ff;
  background: var(--brand-soft);
  color: var(--brand-strong);
}

.quick-chip:disabled {
  cursor: default;
  opacity: 0.5;
}

.composer-box {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  padding: 8px 8px 8px 16px;
  border: 1px solid #dcdde4;
  border-radius: 22px;
  background: #ffffff;
  box-shadow: 0 8px 26px rgba(25, 35, 65, 0.07);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.composer-box:focus-within {
  border-color: #b8c5ff;
  box-shadow: 0 8px 30px rgba(77, 107, 254, 0.12);
}

.composer-box.is-disabled {
  opacity: 0.72;
}

.composer-input {
  flex: 1;
  min-height: 26px;
  max-height: 168px;
  padding: 4px 0;
  border: 0;
  outline: none;
  resize: none;
  background: transparent;
  color: var(--text-primary);
  font-size: 14px;
  line-height: 1.6;
}

.composer-input::placeholder {
  color: #a4a8b1;
}

.send-button {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  border-radius: 50%;
  background: var(--brand-primary);
  color: #ffffff;
  transition: background 0.15s ease, transform 0.15s ease;
}

.send-button:hover:not(:disabled) {
  background: var(--brand-strong);
  transform: translateY(-1px);
}

.send-button:disabled {
  cursor: default;
  background: #d9dce4;
  color: #ffffff;
}

.composer-foot {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  padding: 7px 8px 0;
  color: #a9adb6;
  font-size: 10.5px;
}

.foot-note {
  color: #9aa8c7;
}

@media (max-width: 640px) {
  .composer-area {
    padding: 4px 12px 10px;
  }

  .composer-foot {
    display: none;
  }

  .quick-row {
    flex-wrap: nowrap;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .quick-row::-webkit-scrollbar {
    display: none;
  }

  .quick-chip {
    white-space: nowrap;
  }
}
</style>
