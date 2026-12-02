import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const LoginView = () => import('@/views/LoginView.vue')
const BuildingsView = () => import('@/views/BuildingsView.vue')
const CaseQaView = () => import('@/views/CaseQaView.vue')
const ReportPreviewView = () => import('@/views/ReportPreviewView.vue')

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/',
      redirect: '/buildings'
    },
    {
      path: '/login',
      name: 'login',
      component: LoginView,
      meta: { public: true, title: '登录' }
    },
    {
      path: '/buildings',
      name: 'buildings',
      component: BuildingsView,
      meta: { title: '楼幢档案', stage: 1 }
    },
    {
      path: '/cases/:caseId',
      name: 'case-qa',
      component: CaseQaView,
      meta: { title: '单楼问答与证据台', stage: 2 }
    },
    {
      path: '/cases/:caseId/report',
      name: 'case-report',
      component: ReportPreviewView,
      meta: { title: '报告预览与导出', stage: 3 }
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: '/buildings'
    }
  ]
})

router.beforeEach(async (to) => {
  const authStore = useAuthStore()
  if (!authStore.checked) {
    await authStore.restoreSession()
  }

  if (!to.meta.public && !authStore.isAuthenticated) {
    return {
      name: 'login',
      query: { redirect: to.fullPath }
    }
  }

  if (to.name === 'login' && authStore.isAuthenticated) {
    const redirect = typeof to.query.redirect === 'string' ? to.query.redirect : '/buildings'
    return redirect || '/buildings'
  }

  return true
})

export default router
