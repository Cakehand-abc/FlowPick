import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import {
  deviceLoginApi,
  fetchMeApi,
  loginApi,
  trustDeviceApi,
  type AuthMeResponse,
} from '@/api/auth'
import { clearStoredToken, getStoredToken, setStoredToken } from '@/api/client'
import { paymentBridge } from '@/native/paymentBridge'

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string>(getStoredToken())
  const me = ref<AuthMeResponse | null>(null)
  const loading = ref(false)

  const isAuthenticated = computed(() => Boolean(token.value))

  function syncTokenFromStorage(): void {
    token.value = getStoredToken()
    if (!token.value) {
      me.value = null
    }
  }

  async function login(username: string, password: string): Promise<void> {
    loading.value = true
    try {
      const res = await loginApi(username, password)
      setStoredToken(res.access_token)
      token.value = res.access_token
      try {
        await fetchMe()
        await paymentBridge.syncStoredAuthConfig({ accessToken: res.access_token })
        const deviceId = await paymentBridge.getDeviceId()
        if (deviceId) {
          void trustDeviceApi(deviceId).catch(() => undefined)
        }
      } catch (err) {
        logout()
        throw err
      }
    } finally {
      loading.value = false
    }
  }

  async function tryDeviceLogin(): Promise<boolean> {
    const deviceId = await paymentBridge.getDeviceId()
    if (!deviceId) {
      return false
    }
    try {
      const res = await deviceLoginApi(deviceId)
      setStoredToken(res.access_token)
      token.value = res.access_token
      await fetchMe()
      await paymentBridge.syncStoredAuthConfig({ accessToken: res.access_token })
      return true
    } catch {
      clearStoredToken()
      token.value = ''
      me.value = null
      return false
    }
  }

  async function fetchMe(): Promise<AuthMeResponse> {
    const data = await fetchMeApi()
    me.value = data
    return data
  }

  function logout(): void {
    clearStoredToken()
    token.value = ''
    me.value = null
    void paymentBridge.syncStoredAuthConfig({ accessToken: '', backgroundUploadEnabled: false })
  }

  return {
    token,
    me,
    loading,
    isAuthenticated,
    syncTokenFromStorage,
    login,
    tryDeviceLogin,
    fetchMe,
    logout,
  }
})
