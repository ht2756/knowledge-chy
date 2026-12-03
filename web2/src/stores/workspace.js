import { defineStore } from 'pinia'

const RECENT_KEY = 'hskb-web2-recent-cases'

function toTime(value) {
  const time = Date.parse(value || '')
  return Number.isFinite(time) ? time : 0
}

// 最近评估固定按时间倒序：仅打开查看不改变排序，只有评估本身更新时间变化才重排
function sortRecent(list) {
  return [...list]
    .sort((left, right) => toTime(right.updatedAt) - toTime(left.updatedAt))
    .slice(0, 20)
}

function readRecent() {
  try {
    const raw = localStorage.getItem(RECENT_KEY)
    const list = JSON.parse(raw || '[]')
    if (!Array.isArray(list)) return []
    return sortRecent(list.filter((item) => item && item.caseId))
  } catch {
    return []
  }
}

function writeRecent(list) {
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(sortRecent(list)))
  } catch {
    // 浏览器禁用存储时保持内存态即可
  }
}

export const useWorkspaceStore = defineStore('workspace', {
  state: () => ({
    activeCaseId: null,
    activeConversationId: null,
    activeBuildingId: null,
    activeBuildingLabel: '',
    activeTracks: ['repair_fund'],
    recentCases: readRecent()
  }),
  actions: {
    rememberCase(entry) {
      if (!entry || entry.caseId == null) return
      const caseId = String(entry.caseId)
      const existing = this.recentCases.find((item) => item.caseId === caseId)
      const record = {
        caseId,
        buildingAlias: entry.buildingAlias || existing?.buildingAlias || `评估事项 #${caseId}`,
        tracks: Array.isArray(entry.tracks) && entry.tracks.length
          ? [...entry.tracks]
          : (existing?.tracks?.length ? [...existing.tracks] : ['repair_fund']),
        status: entry.status || existing?.status || '',
        // 仅在评估确有更新时刷新时间；单纯打开会话沿用原时间，避免列表来回跳
        updatedAt: entry.updatedAt || existing?.updatedAt || new Date().toISOString()
      }
      const next = sortRecent([
        record,
        ...this.recentCases.filter((item) => item.caseId !== caseId)
      ])
      this.recentCases = next
      writeRecent(next)

      this.activeCaseId = caseId
      if (entry.conversationId !== undefined) {
        this.activeConversationId = entry.conversationId == null ? null : String(entry.conversationId)
      }
      if (entry.buildingId !== undefined) {
        this.activeBuildingId = entry.buildingId == null ? null : String(entry.buildingId)
      }
      if (entry.buildingAlias) this.activeBuildingLabel = entry.buildingAlias
      if (record.tracks.length) this.activeTracks = [...record.tracks]
    },
    removeRecent(caseId) {
      const key = String(caseId)
      const next = this.recentCases.filter((item) => item.caseId !== key)
      this.recentCases = next
      writeRecent(next)
      if (this.activeCaseId === key) this.resetActive()
    },
    resetActive() {
      this.activeCaseId = null
      this.activeConversationId = null
      this.activeBuildingId = null
      this.activeBuildingLabel = ''
      this.activeTracks = ['repair_fund']
    },
    reset() {
      this.resetActive()
      this.recentCases = []
      writeRecent([])
    }
  }
})
