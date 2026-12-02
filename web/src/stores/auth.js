import { defineStore } from 'pinia'
import { api } from '@/api/client'

function defaultCapabilities(role = 'analyst') {
  return {
    wave04_prototype_enabled: false,
    field_review_write_enabled: false,
    field_review_kind: 'test',
    available_tracks: ['repair_fund'],
    role,
    llm_outbound_enabled: false
  }
}

export const useAuthStore = defineStore('auth', {
  state: () => ({
    user: null,
    capabilities: defaultCapabilities(),
    checked: false,
    loading: false
  }),
  getters: {
    isAuthenticated: (state) => Boolean(state.user),
    username: (state) => state.user?.username || '',
    orgLabel: (state) => state.user?.org_scope_label || state.user?.org_label || '当前授权机构范围',
    roleLabel: (state) => state.user?.role || state.capabilities?.role || 'analyst',
    prototypeEnabled: (state) => Boolean(state.capabilities?.wave04_prototype_enabled),
    fieldReviewEnabled: (state) => Boolean(state.capabilities?.field_review_write_enabled),
    availableTracks: (state) => {
      const tracks = state.capabilities?.available_tracks
      return Array.isArray(tracks) && tracks.length ? tracks : ['repair_fund']
    }
  },
  actions: {
    async loadCapabilities() {
      if (!this.user) {
        this.capabilities = defaultCapabilities()
        return this.capabilities
      }
      try {
        const caps = await api.getCapabilities()
        this.capabilities = {
          ...defaultCapabilities(this.user?.role || 'analyst'),
          ...caps
        }
      } catch {
        this.capabilities = defaultCapabilities(this.user?.role || 'analyst')
      }
      return this.capabilities
    },
    mergeCapabilities(caps) {
      if (!caps || typeof caps !== 'object') return
      this.capabilities = {
        ...defaultCapabilities(this.user?.role || 'analyst'),
        ...this.capabilities,
        ...caps
      }
    },
    async restoreSession(force = false) {
      if (this.checked && !force) return this.user
      this.loading = true
      try {
        const data = await api.me()
        this.user = data
        await this.loadCapabilities()
        return data
      } catch {
        this.user = null
        this.capabilities = defaultCapabilities()
        return null
      } finally {
        this.checked = true
        this.loading = false
      }
    },
    async login(username, password) {
      this.loading = true
      try {
        const data = await api.login(username, password)
        this.user = data.user || data
        this.checked = true
        await this.loadCapabilities()
        return this.user
      } finally {
        this.loading = false
      }
    },
    async logout() {
      try {
        await api.logout()
      } finally {
        this.user = null
        this.capabilities = defaultCapabilities()
        this.checked = true
      }
    },
    clearSession() {
      this.user = null
      this.capabilities = defaultCapabilities()
      this.checked = true
    }
  }
})
