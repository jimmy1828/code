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

  return { user, resolved, ensureLoaded, clear }
})
