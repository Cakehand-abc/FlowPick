import axios from 'axios'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { createTransactionApi } from '@/api/bookkeeping'
import { ingestPendingApi } from '@/api/pending'
import { notifyBudgetAlerts } from '@/utils/budgetAlerts'
import {
  enqueueOfflineItem,
  flushOfflineQueue,
  loadFailedQueue,
  loadOfflineQueue,
  saveFailedQueue,
  type OfflinePendingPayload,
  type OfflineQueueItem,
  type OfflineTxPayload,
} from '@/utils/offlineQueue'

export function isRetryableNetworkError(err: unknown): boolean {
  if (!axios.isAxiosError(err)) {
    return false
  }
  if (!err.response) {
    return true
  }
  return err.response.status === 401 || err.response.status >= 500
}

export const useOfflineQueueStore = defineStore('offlineQueue', () => {
  const items = ref<OfflineQueueItem[]>(loadOfflineQueue())
  const failedItems = ref<OfflineQueueItem[]>(loadFailedQueue())
  const syncing = ref(false)

  const pendingCount = computed(() => items.value.length)

  function refresh(): void {
    items.value = loadOfflineQueue()
    failedItems.value = loadFailedQueue()
  }

  function enqueueTransaction(payload: OfflineTxPayload): void {
    items.value = enqueueOfflineItem({
      id: payload.client_tx_id,
      kind: 'create_transaction',
      payload,
      createdAt: new Date().toISOString(),
    })
  }

  function enqueuePending(payload: OfflinePendingPayload): void {
    items.value = enqueueOfflineItem({
      id: payload.external_id ?? `pending-${Date.now()}`,
      kind: 'ingest_pending',
      payload,
      createdAt: new Date().toISOString(),
    })
  }

  function clearFailed(): void {
    saveFailedQueue([])
    failedItems.value = []
  }

  async function flush(): Promise<{ synced: number; remaining: number; failed: number }> {
    if (syncing.value || items.value.length === 0) {
      return { synced: 0, remaining: items.value.length, failed: failedItems.value.length }
    }
    syncing.value = true
    try {
      const res = await flushOfflineQueue(
        async (item) => {
          if (item.kind === 'create_transaction') {
            const created = await createTransactionApi(item.payload)
            void notifyBudgetAlerts(created.budget_alerts)
          } else {
            await ingestPendingApi(item.payload)
          }
        },
        (err) => (isRetryableNetworkError(err) ? 'retryable' : 'permanent'),
      )
      refresh()
      return res
    } finally {
      syncing.value = false
    }
  }

  return {
    items,
    failedItems,
    pendingCount,
    syncing,
    refresh,
    enqueueTransaction,
    enqueuePending,
    clearFailed,
    flush,
  }
})
