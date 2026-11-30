import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { fetchMeApi, loginApi, type AuthMeResponse } from '@/api/auth'
import {
  clearStoredToken,
  getStoredApiBaseUrl,
  getStoredToken,
  setStoredToken,
} from '@/api/client'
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
        await paymentBridge.syncAuthConfig({
          apiBaseUrl: getStoredApiBaseUrl(),
          accessToken: res.access_token,
          backgroundUploadEnabled: localStorage.getItem('flowpick_bg_upload') === '1',
        })
      } catch (err) {
        logout()
        throw err
      }
    } finally {
      loading.value = false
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
    void paymentBridge.syncAuthConfig({
      apiBaseUrl: getStoredApiBaseUrl(),
      accessToken: '',
      backgroundUploadEnabled: false,
    })
  }

  return {
    token,
    me,
    loading,
    isAuthenticated,
    syncTokenFromStorage,
    login,
    fetchMe,
    logout,
  }
})
