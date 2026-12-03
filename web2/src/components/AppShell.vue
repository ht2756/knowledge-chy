<template>
  <div class="shell">
    <div v-if="uiStore.sidebarOpen" class="shell-scrim" @click="uiStore.closeSidebar()" />

    <aside class="shell-sidebar" :class="{ 'is-open': uiStore.sidebarOpen }">
      <button class="brand" type="button" @click="goNew">
        <span class="brand-mark">
          <el-icon :size="18"><OfficeBuilding /></el-icon>
        </span>
        <span class="brand-copy">
          <strong>房屋安全评估</strong>
          <span>知识库 · 对话式研判</span>
        </span>
      </button>

      <button class="new-chat" type="button" @click="goNew">
        <el-icon :size="15"><Plus /></el-icon>
        <span>新建评估</span>
      </button>

      <div class="recent">
        <div class="recent-title">最近评估</div>
        <div v-if="!recentList.length" class="recent-empty">
          还没有评估记录
        </div>
        <div v-else class="recent-list">
          <button
            v-for="item in recentList"
            :key="item.caseId"
            type="button"
            class="recent-item"
            :class="{ 'is-active': String(route.params.caseId || '') === item.caseId }"
            @click="openCase(item)"
          >
            <el-icon class="recent-icon" :size="15"><ChatDotRound /></el-icon>
            <span class="recent-copy">
              <span class="recent-name">{{ shortLabel(item.buildingAlias) }}</span>
              <span class="recent-meta">{{ recentMeta(item) }}</span>
            </span>
            <span
              class="recent-remove"
              role="button"
              tabindex="0"
              title="从最近记录中移除"
              @click.stop="removeItem(item)"
              @keydown.enter.stop="removeItem(item)"
            >×</span>
          </button>
        </div>
      </div>

      <div class="sidebar-foot">
        <span class="user-avatar">{{ initial }}</span>
        <span class="user-copy">
          <strong>{{ authStore.username || '未连接' }}</strong>
          <span>{{ authStore.isAuthenticated ? authStore.orgLabel : '等待后端连接' }}</span>
        </span>
        <span class="conn-dot" :class="{ 'is-ok': authStore.isAuthenticated }" />
      </div>
    </aside>

    <main class="shell-main">
      <router-view />
    </main>
  </div>
</template>

<script setup>
import { computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ChatDotRound, OfficeBuilding, Plus } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { useUiStore } from '@/stores/ui'
import { useWorkspaceStore } from '@/stores/workspace'
import { formatDay, statusLabel, trackLabel } from '@/utils/format'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const uiStore = useUiStore()
const workspaceStore = useWorkspaceStore()

const recentList = computed(() => workspaceStore.recentCases)
const initial = computed(() => (authStore.username || '?').slice(0, 1).toUpperCase())

function shortLabel(alias) {
  if (!alias) return '评估事项'
  return String(alias).split('｜')[0] || String(alias)
}

function recentMeta(item) {
  const tracks = (item.tracks || []).map(trackLabel).join(' / ')
  const date = formatDay(item.updatedAt)
  return [statusLabel(item.status), tracks, date].filter(Boolean).join(' · ')
}

function goNew() {
  workspaceStore.resetActive()
  router.push({ name: 'home' })
  uiStore.closeSidebar()
}

function openCase(item) {
  router.push({ name: 'case-chat', params: { caseId: item.caseId } })
  uiStore.closeSidebar()
}

function removeItem(item) {
  workspaceStore.removeRecent(item.caseId)
  if (String(route.params.caseId || '') === String(item.caseId)) {
    router.push({ name: 'home' })
  }
}

onMounted(() => {
  authStore.ensure()
})
</script>

<style scoped>
.shell {
  display: flex;
  height: 100%;
  overflow: hidden;
  background: var(--bg-page);
}

.shell-scrim {
  position: fixed;
  inset: 0;
  z-index: 40;
  background: rgba(15, 23, 42, 0.28);
  backdrop-filter: blur(1px);
}

.shell-sidebar {
  display: flex;
  flex-shrink: 0;
  flex-direction: column;
  width: 264px;
  height: 100%;
  padding: 14px 12px 12px;
  background: var(--bg-sidebar);
  border-right: 1px solid var(--border-color);
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 6px 8px 16px;
  text-align: left;
}

.brand-mark {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  border-radius: 10px;
  background: linear-gradient(145deg, #5b78ff, #3d5bf0);
  color: #ffffff;
  box-shadow: 0 6px 14px rgba(77, 107, 254, 0.24);
}

.brand-copy {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.35;
}

.brand-copy strong {
  font-size: 14.5px;
  font-weight: 650;
  color: var(--text-primary);
  letter-spacing: 0.01em;
}

.brand-copy span {
  font-size: 11.5px;
  color: var(--text-muted);
  white-space: nowrap;
}

.new-chat {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  width: 100%;
  height: 38px;
  border: 1px solid var(--border-strong);
  border-radius: 10px;
  background: #ffffff;
  color: var(--text-primary);
  font-size: 13px;
  font-weight: 600;
  transition: background 0.15s ease, border-color 0.15s ease;
}

.new-chat:hover {
  background: var(--bg-hover);
  border-color: #c9c9d4;
}

.recent {
  flex: 1;
  min-height: 0;
  margin-top: 20px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.recent-title {
  padding: 0 8px 8px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
  letter-spacing: 0.04em;
}

.recent-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scrollbar-width: thin;
}

.recent-empty {
  padding: 10px 8px;
  font-size: 12.5px;
  color: var(--text-muted);
}

.recent-item {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: 8px;
  width: 100%;
  padding: 9px 8px;
  border-radius: 9px;
  text-align: left;
  color: var(--text-secondary);
  transition: background 0.15s ease;
}

.recent-item:hover {
  background: var(--bg-hover);
}

.recent-item.is-active {
  background: var(--brand-soft);
  color: var(--brand-strong);
}

.recent-icon {
  margin-top: 2px;
  flex-shrink: 0;
  color: currentColor;
  opacity: 0.75;
}

.recent-copy {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.4;
}

.recent-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 550;
}

.recent-meta {
  margin-top: 2px;
  font-size: 11px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.recent-remove {
  position: absolute;
  top: 7px;
  right: 4px;
  display: none;
  width: 18px;
  height: 18px;
  border-radius: 5px;
  color: var(--text-muted);
  font-size: 14px;
  line-height: 16px;
  text-align: center;
}

.recent-item:hover .recent-remove {
  display: block;
}

.recent-remove:hover {
  background: #e2e2ea;
  color: var(--text-secondary);
}

.sidebar-foot {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 12px 8px 4px;
  border-top: 1px solid var(--border-color);
}

.user-avatar {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex-shrink: 0;
  border-radius: 50%;
  background: #e3e8f4;
  color: #3b4a6b;
  font-size: 12px;
  font-weight: 700;
}

.user-copy {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.35;
  flex: 1;
}

.user-copy strong {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.user-copy span {
  font-size: 10.5px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conn-dot {
  width: 7px;
  height: 7px;
  flex-shrink: 0;
  border-radius: 50%;
  background: #c3c7cf;
}

.conn-dot.is-ok {
  background: #22c55e;
  box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.14);
}

.shell-main {
  flex: 1;
  min-width: 0;
  height: 100%;
  overflow: hidden;
}

@media (max-width: 900px) {
  .shell-sidebar {
    position: fixed;
    top: 0;
    bottom: 0;
    left: 0;
    z-index: 50;
    transform: translateX(-102%);
    transition: transform 0.22s ease;
    box-shadow: 18px 0 40px rgba(15, 23, 42, 0.12);
  }

  .shell-sidebar.is-open {
    transform: translateX(0);
  }
}
</style>
