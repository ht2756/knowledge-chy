import { createRouter, createWebHistory } from 'vue-router'

const ChatView = () => import('@/views/ChatView.vue')

// web2 不设登录页，也不做路由级登录拦截：
// 会话由 auth store 在启动时复用或静默建立。
const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/',
      name: 'home',
      component: ChatView,
      meta: { title: '新建评估' }
    },
    {
      path: '/c/:caseId',
      name: 'case-chat',
      component: ChatView,
      meta: { title: '评估对话' }
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: '/'
    }
  ]
})

export default router
