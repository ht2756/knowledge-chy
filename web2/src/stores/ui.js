import { defineStore } from 'pinia'

export const useUiStore = defineStore('ui', {
  state: () => ({
    sidebarOpen: false,
    rulesOpen: false,
    rulesHighlight: false
  }),
  actions: {
    toggleSidebar() {
      this.sidebarOpen = !this.sidebarOpen
    },
    closeSidebar() {
      this.sidebarOpen = false
    },
    openRules() {
      if (typeof window !== 'undefined' && window.matchMedia('(min-width: 1200px)').matches) {
        this.highlightRules()
        document.querySelector('.rules-panel')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
        return
      }
      this.rulesOpen = true
    },
    closeRules() {
      this.rulesOpen = false
    },
    highlightRules() {
      this.rulesHighlight = true
      window.setTimeout(() => {
        this.rulesHighlight = false
      }, 1800)
    }
  }
})
