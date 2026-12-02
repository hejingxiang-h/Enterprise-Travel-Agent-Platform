import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { LoginStatus, TenantSummary, UserSummary } from '../types/session'

/** 仅供界面展示。会话信息未来由后端提供，不在浏览器持久化。 */
export const useUserStore = defineStore('user', () => {
  const user = ref<UserSummary | null>(null)
  const tenant = ref<TenantSummary | null>(null)
  const status = ref<LoginStatus>('unknown')
  return { user, tenant, status }
})
