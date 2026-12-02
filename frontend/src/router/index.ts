import { createRouter, createWebHistory } from 'vue-router'

declare module 'vue-router' {
  interface RouteMeta {
    title: string
    // 未来用来接入服务端会话检查。此标记本身不赋予权限。
    requiresSession?: boolean
  }
}

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    {
      path: '/',
      component: () => import('../layouts/WorkspaceLayout.vue'),
      children: [
        {
          path: '',
          name: 'dashboard',
          component: () => import('../features/dashboard/DashboardPage.vue'),
          meta: { title: '工作台概览', requiresSession: true },
        },
      ],
    },
    {
      path: '/login',
      name: 'login',
      component: () => import('../features/auth/LoginPage.vue'),
      meta: { title: '登录' },
    },
    { path: '/:pathMatch(.*)*', redirect: { name: 'dashboard' } },
  ],
})

// 现阶段只使用路由元数据更新标题，演示工作台对访客开放。
router.afterEach((route) => {
  document.title = route.meta.title
    ? `${route.meta.title} · 企业差旅智能平台`
    : '企业差旅智能平台'
})

export default router
