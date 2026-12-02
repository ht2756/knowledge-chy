import { defineStore } from 'pinia'

export const useWorkspaceStore = defineStore('workspace', {
  state: () => ({
    activeBuildingId: null,
    activeBuildingLabel: '',
    activeCaseId: null,
    activeConversationId: null,
    activeTracks: ['repair_fund']
  }),
  actions: {
    setBuilding(buildingId, label = '') {
      this.activeBuildingId = buildingId ? String(buildingId) : null
      if (label) this.activeBuildingLabel = label
    },
    setCaseContext({ caseId, conversationId, buildingId, buildingLabel, tracks }) {
      if (caseId !== undefined && caseId !== null) {
        this.activeCaseId = String(caseId)
      }
      if (conversationId !== undefined) {
        this.activeConversationId = conversationId == null ? null : String(conversationId)
      }
      if (buildingId !== undefined) {
        this.activeBuildingId = buildingId == null ? null : String(buildingId)
      }
      if (buildingLabel !== undefined) {
        this.activeBuildingLabel = buildingLabel || ''
      }
      if (Array.isArray(tracks) && tracks.length) {
        this.activeTracks = [...tracks]
      }
    },
    reset() {
      this.activeBuildingId = null
      this.activeBuildingLabel = ''
      this.activeCaseId = null
      this.activeConversationId = null
      this.activeTracks = ['repair_fund']
    }
  }
})
