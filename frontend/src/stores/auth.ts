import { defineStore } from 'pinia'
import { ref } from 'vue'

import { fetchMe } from '@/api/auth'
import type { AuthUser } from '@/types'

export const useAuthStore = defineStore('auth', () => {
  const user = ref<AuthUser | null>(null)
  const resolved = ref(false)

  async function ensureLoaded(): Promise<void> {
    if (resolved.value) {
      return
    }
    try {
      user.value = await fetchMe()
    } catch {
      user.value = null
    } finally {
      resolved.value = true
    }
  }

  function clear(): void {
    user.value = null
    resolved.value = true
  }

  // 界面门禁统一入口：菜单、路由、按钮都只问 can()，不各自维护角色数组
  function can(capability: string): boolean {
    return user.value?.capabilities.includes(capability) ?? false
  }

  return { user, resolved, ensureLoaded, clear, can }
})
