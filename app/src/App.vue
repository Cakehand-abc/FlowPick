<script setup lang="ts">
import type { PluginListenerHandle } from '@capacitor/core'
import { computed, onBeforeUnmount, onMounted } from 'vue'
import { useRoute } from 'vue-router'

import { ingestPendingApi } from '@/api/pending'
import { paymentBridge, type CapturedPaymentEvent } from '@/native/paymentBridge'
import { useAuthStore } from '@/stores/auth'
import { isRetryableNetworkError, useOfflineQueueStore } from '@/stores/offlineQueue'

const route = useRoute()
const authStore = useAuthStore()
const offlineStore = useOfflineQueueStore()
const showTabbar = computed(() => !route.meta.public && !route.meta.hideTabbar)

let listenerHandle: PluginListenerHandle | null = null

async function handleCapturedEvent(evt: CapturedPaymentEvent): Promise<void> {
  if (!authStore.isAuthenticated) {
    return
  }
  const payload = {
    source: 'android_notify' as const,
    external_id: evt.externalId,
    raw_subject: evt.rawTitle,
    raw_text: evt.rawText,
    occurred_at: evt.capturedAt,
  }
  try {
    await ingestPendingApi(payload)
  } catch (err) {
    if (isRetryableNetworkError(err)) {
      offlineStore.enqueuePending(payload)
    }
  }
}

async function syncForeground(): Promise<void> {
  if (!authStore.isAuthenticated) {
    return
  }
  const drained = await paymentBridge.drainPendingEvents()
  for (const evt of drained) {
    await handleCapturedEvent(evt)
  }
  await offlineStore.flush()
}

function handleVisibilityChange(): void {
  if (document.visibilityState === 'visible') {
    void syncForeground()
  }
}

onMounted(async () => {
  listenerHandle = await paymentBridge.onPaymentCaptured((evt) => {
    void handleCapturedEvent(evt)
  })
  window.addEventListener('online', () => {
    void syncForeground()
  })
  document.addEventListener('visibilitychange', handleVisibilityChange)
  await syncForeground()
})

onBeforeUnmount(() => {
  void listenerHandle?.remove()
  document.removeEventListener('visibilitychange', handleVisibilityChange)
})
</script>

<template>
  <router-view />
  <van-tabbar v-if="showTabbar" route safe-area-inset-bottom>
    <van-tabbar-item replace to="/" icon="balance-list-o">明细</van-tabbar-item>
    <van-tabbar-item replace to="/stats" icon="chart-trending-o">统计</van-tabbar-item>
    <van-tabbar-item replace to="/settings" icon="setting-o">设置</van-tabbar-item>
  </van-tabbar>
</template>
