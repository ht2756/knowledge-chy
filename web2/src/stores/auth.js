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

/**
 * web2 不提供登录页。优先复用浏览器里已有的后端会话；
 * 本地预览场景下，Vite 会在启动时注入 data/local-preview/state.json 中的分析员账号，
 * 由前端静默完成一次登录，让页面可以直接进入对话。
 */
let pendingBootstrap = null

function demoCredentials() {
  try {
    if (typeof __HSKB_DEMO_CREDENTIALS__ !== 'undefined' && __HSKB_DEMO_CREDENTIALS__) {
      const injected = __HSKB_DEMO_CREDENTIALS__
      if (injected.username && injected.password) return injected
    }
  } catch {
    // define 未注入时忽略
  }
  const username = import.meta.env.VITE_DEMO_USERNAME
  const password = import.meta.env.VITE_DEMO_PASSWORD
  if (username && password) return { username, password }
  return null
}

export const useAuthStore = defineStore('auth', {
  state: () => ({
    user: null,
    capabilities: defaultCapabilities(),
    checked: false,
    loading: false,
    error: ''
  }),
  getters: {
    isAuthenticated: (state) => Boolean(state.user),
    username: (state) => state.user?.username || '',
    orgLabel: (state) => state.user?.org_scope_label || state.user?.org_label || '本地研判环境',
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
    async ensure(force = false) {
      if (this.checked && !force && this.user) return this.user
      if (pendingBootstrap) return pendingBootstrap
      pendingBootstrap = this.bootstrap()
      try {
        return await pendingBootstrap
      } finally {
        pendingBootstrap = null
      }
    },
    async bootstrap() {
      this.loading = true
      this.error = ''
      try {
        const credentials = demoCredentials()
        if (credentials) {
          // 注入预览账号时直接建立会话，避免先请求 /auth/me 产生无意义的 401。
          try {
            const data = await api.login(credentials.username, credentials.password)
            this.user = data.user || data
          } catch {
            this.user = await api.me()
          }
        } else {
          this.user = await api.me()
        }
        await this.loadCapabilities()
        return this.user
      } catch (error) {
        this.user = null
        this.capabilities = defaultCapabilities()
        this.error = error?.message || '未连接到后端服务（请先启动本地预览并重启 web2 dev server，或设置 VITE_DEMO_USERNAME / VITE_DEMO_PASSWORD）'
        return null
      } finally {
        this.loading = false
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
