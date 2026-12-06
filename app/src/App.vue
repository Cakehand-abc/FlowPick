<script setup lang="ts">
import type { PluginListenerHandle } from '@capacitor/core'
import { computed, onBeforeUnmount, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AiCommandSheet from '@/components/AiCommandSheet.vue'
import { ingestPendingApi } from '@/api/pending'
import {
  paymentBridge,
  type CapturedPaymentEvent,
  type SharedImageEvent,
} from '@/native/paymentBridge'
import { useAuthStore } from '@/stores/auth'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { isRetryableNetworkError, useOfflineQueueStore } from '@/stores/offlineQueue'
import { notifyBudgetAlerts } from '@/utils/budgetAlerts'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const bookkeepingStore = useBookkeepingStore()
const offlineStore = useOfflineQueueStore()
const showTabbar = computed(() => !route.meta.public && !route.meta.hideTabbar)

let listenerHandle: PluginListenerHandle | null = null
let sharedImgHandle: PluginListenerHandle | null = null

function openSharedReconcile(img: SharedImageEvent): void {
  if (!authStore.isAuthenticated || !img.base64) {
    return
  }
  sessionStorage.setItem('flowpick_shared_image_json', JSON.stringify(img))
  void router.push({ path: '/invest', query: { reconcile: 'shared', ts: String(Date.now()) } })
}

async function handleCapturedEvent(evt: CapturedPaymentEvent): Promise<void> {
  if (!authStore.isAuthenticated) {
    return
  }
  const payload = {
    source: 'android_notify' as const,
    external_id: evt.externalId,
    raw_subject: evt.rawTitle,
    raw_text: evt.rawText || evt.rawTitle,
    occurred_at: evt.capturedAt,
  }
  try {
    const ingested = await ingestPendingApi(payload)
    await paymentBridge.removePendingEvent(evt.externalId)
    void notifyBudgetAlerts(ingested.budget_alerts)
  } catch (err) {
    if (isRetryableNetworkError(err)) {
      offlineStore.enqueuePending(payload)
      await paymentBridge.removePendingEvent(evt.externalId)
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
  const res = await offlineStore.flush()
  if (res.synced > 0) {
    void bookkeepingStore.loadAll()
  }
  const shared = await paymentBridge.consumeSharedImage()
  if (shared) {
    openSharedReconcile(shared)
  }
}

function handleOnline(): void {
  void syncForeground()
}

function handleVisibilityChange(): void {
  if (document.visibilityState === 'visible') {
    void syncForeground()
  }
}

watch(
  () => authStore.isAuthenticated,
  (isAuthed, wasAuthed) => {
    if (isAuthed && !wasAuthed) {
      void syncForeground()
    }
  },
)

onMounted(async () => {
  if (authStore.isAuthenticated) {
    void paymentBridge.syncStoredAuthConfig()
  }
  if (paymentBridge.isNativeAndroid() && !localStorage.getItem('flowpick_asked_post_notify')) {
    localStorage.setItem('flowpick_asked_post_notify', '1')
    void paymentBridge.requestPostNotificationPermission()
  }
  listenerHandle = await paymentBridge.onPaymentCaptured((evt) => {
    void handleCapturedEvent(evt)
  })
  sharedImgHandle = await paymentBridge.onSharedImageReceived((img) => {
    openSharedReconcile(img)
  })
  window.addEventListener('online', handleOnline)
  document.addEventListener('visibilitychange', handleVisibilityChange)
  await syncForeground()
})

onBeforeUnmount(() => {
  void listenerHandle?.remove()
  void sharedImgHandle?.remove()
  window.removeEventListener('online', handleOnline)
  document.removeEventListener('visibilitychange', handleVisibilityChange)
})
</script>

<template>
  <router-view />
  <AiCommandSheet v-if="showTabbar" />
  <van-tabbar v-if="showTabbar" route safe-area-inset-bottom>
    <van-tabbar-item replace to="/" icon="balance-list-o">明细</van-tabbar-item>
    <van-tabbar-item replace to="/stats" icon="chart-trending-o">统计</van-tabbar-item>
    <van-tabbar-item replace to="/invest" icon="gold-coin-o">资产</van-tabbar-item>
    <van-tabbar-item replace to="/settings" icon="setting-o">设置</van-tabbar-item>
  </van-tabbar>
</template>
