<template>
  <div class="app-shell">
    <AppTopBar v-if="showTopBar" />
    <main :class="showTopBar ? 'app-container' : ''">
      <router-view />
    </main>
  </div>
</template>

<script setup>
import { computed, watch } from 'vue'
import { useRoute } from 'vue-router'
import AppTopBar from '@/components/AppTopBar.vue'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceStore } from '@/stores/workspace'

const route = useRoute()
const authStore = useAuthStore()
const workspaceStore = useWorkspaceStore()

const showTopBar = computed(() => route.name !== 'login' && authStore.isAuthenticated)

watch(
  () => [route.params.caseId, route.query.buildingId],
  ([caseId, buildingId]) => {
    if (caseId) {
      workspaceStore.setCaseContext({ caseId: String(caseId) })
    }
    if (buildingId) {
      workspaceStore.setBuilding(String(buildingId))
    }
  },
  { immediate: true }
)
</script>
