<template>
  <header class="top-bar">
    <div class="top-bar-inner">
      <div class="brand-area" @click="goBuildings">
        <el-icon :size="20" class="brand-icon"><OfficeBuilding /></el-icon>
        <div class="brand-text">
          <span class="brand-title">房屋安全知识库</span>
          <el-tag size="small" :type="authStore.prototypeEnabled ? 'warning' : 'info'" effect="plain">
            {{ authStore.prototypeEnabled ? 'S6/S7 多轨工作台（原型）' : 'S3 维修资金试点' }}
          </el-tag>
        </div>
      </div>

      <nav class="stage-nav" aria-label="业务流程导航">
        <el-button
          :type="currentStage === 1 ? 'primary' : 'default'"
          :plain="currentStage !== 1"
          size="small"
          @click="goBuildings"
        >
          1. 楼幢档案
        </el-button>
        <el-icon class="nav-arrow"><ArrowRight /></el-icon>
        <el-button
          :type="currentStage === 2 ? 'primary' : 'default'"
          :plain="currentStage !== 2"
          size="small"
          :disabled="!effectiveCaseId"
          @click="goCaseQa"
        >
          2. 单楼问答与证据台
        </el-button>
        <el-icon class="nav-arrow"><ArrowRight /></el-icon>
        <el-button
          :type="currentStage === 3 ? 'primary' : 'default'"
          :plain="currentStage !== 3"
          size="small"
          :disabled="!effectiveCaseId"
          @click="goReport"
        >
          3. 报告预览与导出
        </el-button>
      </nav>

      <div class="user-area">
        <div class="user-pill" data-testid="current-user-pill">
          <el-icon><User /></el-icon>
          <span class="username">{{ authStore.username }}</span>
          <el-divider direction="vertical" />
          <span class="org-scope">{{ authStore.orgLabel }}</span>
        </div>
        <el-button size="small" plain type="danger" @click="handleLogout" data-testid="logout-btn">
          退出登录
        </el-button>
      </div>
    </div>
  </header>
</template>

<script setup>
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { OfficeBuilding, ArrowRight, User } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceStore } from '@/stores/workspace'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const workspaceStore = useWorkspaceStore()

const currentStage = computed(() => route.meta?.stage || 0)
const effectiveCaseId = computed(() => {
  return route.params.caseId ? String(route.params.caseId) : workspaceStore.activeCaseId
})
const effectiveBuildingId = computed(() => {
  return route.query.buildingId ? String(route.query.buildingId) : workspaceStore.activeBuildingId
})

function goBuildings() {
  const query = effectiveBuildingId.value ? { buildingId: effectiveBuildingId.value } : {}
  router.push({ name: 'buildings', query })
}

function goCaseQa() {
  if (!effectiveCaseId.value) return
  router.push({ name: 'case-qa', params: { caseId: effectiveCaseId.value } })
}

function goReport() {
  if (!effectiveCaseId.value) return
  router.push({ name: 'case-report', params: { caseId: effectiveCaseId.value } })
}

async function handleLogout() {
  await authStore.logout()
  workspaceStore.reset()
  ElMessage.success('已退出登录')
  router.push({ name: 'login' })
}
</script>

<style scoped>
.top-bar {
  background: #ffffff;
  border-bottom: 1px solid var(--border-color);
  position: sticky;
  top: 0;
  z-index: 50;
}

.top-bar-inner {
  max-width: 1400px;
  margin: 0 auto;
  padding: 10px 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.brand-area {
  display: flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
}

.brand-icon {
  color: var(--brand-primary);
}

.brand-text {
  display: flex;
  align-items: center;
  gap: 8px;
}

.brand-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--text-primary);
}

.stage-nav {
  display: flex;
  align-items: center;
  gap: 6px;
}

.nav-arrow {
  color: var(--text-muted);
  font-size: 12px;
}

.user-area {
  display: flex;
  align-items: center;
  gap: 10px;
}

.user-pill {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  background: var(--bg-subtle);
  border: 1px solid var(--border-color);
  border-radius: 6px;
  font-size: 13px;
  color: var(--text-secondary);
}

.username {
  font-weight: 600;
  color: var(--text-primary);
}

.org-scope {
  color: var(--text-muted);
}
</style>
