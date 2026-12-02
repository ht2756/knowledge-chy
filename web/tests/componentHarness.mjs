import fs from 'node:fs'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'
import { transformSync } from 'esbuild'
import * as vue from 'vue'
import { renderToString } from '@vue/server-renderer'
import * as requestScope from '../src/api/requestScope.js'
import * as caseEvents from '../src/api/caseEvents.js'
import { ApiError } from '../src/api/client.js'

export function deferred() {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

export async function settle() {
  for (let i = 0; i < 20; i += 1) await Promise.resolve()
  await vue.nextTick()
}

export function caseSnapshot(id = 1, version = 1, overrides = {}) {
  return {
    case_id: id, fact_version: version, building_id: id, building_alias: `Building ${id}`,
    conversation_id: id * 10, tracks: ['repair_fund'], facts: [], messages: [],
    latest_turn: { case_id: id, fact_version: version, turn_id: id * 100 + version, questions: [] },
    pending_questions: [], report_revisions: [], inference: [], ai_crosscheck: [], ...overrides
  }
}

// Execute the real SFC setup code with Vue reactivity; replace only I/O and
// lifecycle adapters. No server, DOM, database, or duplicated view logic.
export function harness(view, options = {}) {
  const file = fileURLToPath(new URL(`../src/${view}`, import.meta.url))
  const { descriptor } = parse(fs.readFileSync(file, 'utf8'), { filename: file })
  const script = compileScript(descriptor, { id: view })
  const { code } = transformSync(script.content, { format: 'cjs', loader: 'js' })
  const route = vue.reactive({ params: { caseId: '1' }, query: {}, ...options.route })
  const calls = []
  const navigation = []
  const notifications = []
  const mounted = []
  const unmounted = []
  const sources = []
  const timers = new Map()
  let nextTimer = 1
  const workspace = vue.reactive({
    activeCaseId: null, activeConversationId: null, activeBuildingId: null, activeBuildingLabel: '',
    setCaseContext(data) {
      for (const [name, key] of [['caseId', 'activeCaseId'], ['conversationId', 'activeConversationId'],
        ['buildingId', 'activeBuildingId'], ['buildingLabel', 'activeBuildingLabel']]) {
        if (data[name] !== undefined) this[key] = data[name] == null ? null : String(data[name])
      }
    },
    setBuilding(id, label) { this.activeBuildingId = String(id); this.activeBuildingLabel = label },
    reset() {
      this.activeCaseId = this.activeConversationId = this.activeBuildingId = null
      this.activeBuildingLabel = ''
    }
  })
  const implementations = {
    getCase: async (id) => caseSnapshot(Number(id)),
    getCaseInference: async (id) => ({ case_id: Number(id), fact_version: 1, tracks: [], ai_crosscheck: [] }),
    getCaseEventsUrl: (id) => `/api/v1/cases/${id}/events`,
    listBuildings: async () => ({ items: [] }),
    ...options.api
  }
  const api = new Proxy({}, { get: (_, name) => (...args) => {
    calls.push({ name, args })
    if (!implementations[name]) throw new Error(`Unmocked API: ${name}`)
    return implementations[name](...args)
  } })
  class EventSource {
    static CLOSED = 2
    constructor(url) { this.url = url; this.listeners = new Map(); this.readyState = 1; sources.push(this) }
    addEventListener(name, handler) { this.listeners.set(name, handler) }
    close() { this.closed = true; this.readyState = 2 }
    dispatch(name, data = {}, id = '') {
      this.listeners.get(name)?.({ type: name, data: JSON.stringify(data), lastEventId: id })
    }
  }
  const modules = {
    vue: { ...vue, onMounted: (fn) => mounted.push(fn), onBeforeUnmount: (fn) => unmounted.push(fn) },
    'vue-router': { useRoute: () => route, useRouter: () => ({
      push: async (to) => { navigation.push(to) },
      replace: async (to) => { navigation.push(to) }
    }) },
    'element-plus': { ElMessage: Object.fromEntries(['error', 'success', 'warning', 'info']
      .map((kind) => [kind, (message) => notifications.push({ kind, message })])) },
    '@element-plus/icons-vue': { Document: {}, Search: {} },
    '@/api/client': { api, ApiError, newUuid: () => 'test-unique-id' },
    '@/api/requestScope': requestScope,
    '@/api/caseEvents': caseEvents,
    '@/stores/auth': { useAuthStore: () => ({ prototypeEnabled: true,
      availableTracks: ['repair_fund', 'safety'], mergeCapabilities() {}, loadCapabilities: async () => {} }) },
    '@/stores/workspace': { useWorkspaceStore: () => workspace },
    '@/components/EvidenceDrawer.vue': { default: {} }
  }
  const context = vm.createContext({ module: { exports: {} }, console, EventSource,
    setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id },
    clearTimeout: (id) => timers.delete(id),
    require: (id) => {
      if (!(id in modules)) throw new Error(`Unmocked import: ${id}`)
      return modules[id]
    }
  })
  vm.runInContext(code, context, { filename: file })
  const scope = vue.effectScope()
  const props = vue.reactive(options.props || {})
  const state = vue.proxyRefs(scope.run(() => context.module.exports.default.setup(props, { expose() {}, emit() {} })))
  return { state, props, route, calls, navigation, notifications, sources, timers, workspace,
    api: implementations,
    async render() {
      const template = compileTemplate({ source: descriptor.template.content, filename: file, id: view,
        compilerOptions: { bindingMetadata: script.bindings } })
      if (template.errors.length) throw new Error(template.errors.join('\n'))
      context.module = { exports: {} }
      vm.runInContext(`(() => {\n${transformSync(template.code, { format: 'cjs', loader: 'js' }).code}\n})()`, context)
      const app = vue.createSSRApp({ setup: () => state, render: context.module.exports.render })
      app.config.warnHandler = () => {}
      app.directive('loading', {})
      for (const name of new Set([...descriptor.template.content.matchAll(/el-[a-z-]+/g)].map(([name]) => name))) {
        app.component(name, { inheritAttrs: false, setup: (_, { attrs, slots }) => () =>
          vue.h(name === 'el-button' ? 'button' : 'div', attrs,
            Object.values(slots).flatMap((slot) => slot({}))) })
      }
      return renderToString(app)
    },
    async mount() { for (const fn of mounted) await fn(); await settle() },
    dispose() { for (const fn of unmounted) fn(); scope.stop(); timers.clear() }
  }
}
