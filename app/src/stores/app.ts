import { defineStore } from 'pinia'
import { ref } from 'vue'

import { getStoredApiBaseUrl, getStoredToken, setStoredApiBaseUrl } from '@/api/client'
import { fetchHealth, fetchReadiness } from '@/api/system'
import { paymentBridge } from '@/native/paymentBridge'

export const useAppStore = defineStore('app', () => {
  const apiBaseUrl = ref<string>(getStoredApiBaseUrl())
  const backendStatus = ref<'idle' | 'ok' | 'error'>('idle')
  const dbStatus = ref<string>('unknown')
  const lastError = ref<string>('')

  function updateApiBaseUrl(url: string): void {
    setStoredApiBaseUrl(url)
    apiBaseUrl.value = getStoredApiBaseUrl()
    void paymentBridge.syncAuthConfig({
      apiBaseUrl: apiBaseUrl.value,
      accessToken: getStoredToken(),
      backgroundUploadEnabled: localStorage.getItem('flowpick_bg_upload') === '1',
    })
  }

  async function pingBackend(): Promise<void> {
    lastError.value = ''
    try {
      await fetchHealth()
      const ready = await fetchReadiness()
      backendStatus.value = 'ok'
      dbStatus.value = ready.db
    } catch (err) {
      backendStatus.value = 'error'
      dbStatus.value = 'disconnected'
      lastError.value = err instanceof Error ? err.message : '连接失败'
    }
  }

  return {
    apiBaseUrl,
    backendStatus,
    dbStatus,
    lastError,
    updateApiBaseUrl,
    pingBackend,
  }
})
