export interface StorageLike {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

export interface OfflineTxPayload {
  client_tx_id: string
  ledger_id?: number
  type: 'expense' | 'income' | 'transfer'
  amount_cents: number
  account_id: number
  target_account_id?: number | null
  category_id?: number | null
  occurred_at?: string
  note?: string
}

export interface OfflinePendingPayload {
  source: 'email_imap' | 'android_notify' | 'manual_import'
  external_id?: string
  raw_subject: string
  raw_text: string
  occurred_at?: string
}

export type OfflineQueueItem =
  | {
      id: string
      kind: 'create_transaction'
      payload: OfflineTxPayload
      createdAt: string
      error?: string
    }
  | {
      id: string
      kind: 'ingest_pending'
      payload: OfflinePendingPayload
      createdAt: string
      error?: string
    }

const QUEUE_KEY = 'flowpick_offline_queue'
const FAILED_KEY = 'flowpick_offline_failed'

function defaultStorage(): StorageLike | null {
  return typeof globalThis !== 'undefined' && 'localStorage' in globalThis
    ? globalThis.localStorage
    : null
}

export function loadOfflineQueue(storage: StorageLike | null = defaultStorage()): OfflineQueueItem[] {
  if (!storage) {
    return []
  }
  try {
    const raw = storage.getItem(QUEUE_KEY)
    return raw ? (JSON.parse(raw) as OfflineQueueItem[]) : []
  } catch {
    return []
  }
}

export function saveOfflineQueue(
  items: OfflineQueueItem[],
  storage: StorageLike | null = defaultStorage(),
): void {
  storage?.setItem(QUEUE_KEY, JSON.stringify(items))
}

export function loadFailedQueue(storage: StorageLike | null = defaultStorage()): OfflineQueueItem[] {
  if (!storage) {
    return []
  }
  try {
    const raw = storage.getItem(FAILED_KEY)
    return raw ? (JSON.parse(raw) as OfflineQueueItem[]) : []
  } catch {
    return []
  }
}

export function saveFailedQueue(
  items: OfflineQueueItem[],
  storage: StorageLike | null = defaultStorage(),
): void {
  storage?.setItem(FAILED_KEY, JSON.stringify(items))
}

export function enqueueOfflineItem(
  item: OfflineQueueItem,
  storage: StorageLike | null = defaultStorage(),
): OfflineQueueItem[] {
  const queue = loadOfflineQueue(storage)
  const dedupKey =
    item.kind === 'create_transaction'
      ? `tx:${item.payload.client_tx_id}`
      : item.payload.external_id
        ? `pending:${item.payload.external_id}`
        : null

  if (
    dedupKey &&
    queue.some((existing) => {
      if (existing.kind === 'create_transaction') {
        return `tx:${existing.payload.client_tx_id}` === dedupKey
      }
      return existing.payload.external_id
        ? `pending:${existing.payload.external_id}` === dedupKey
        : false
    })
  ) {
    return queue
  }

  const next = [...queue, item]
  saveOfflineQueue(next, storage)
  return next
}

export interface FlushResult {
  synced: number
  remaining: number
  failed: number
}

export async function flushOfflineQueue(
  executor: (item: OfflineQueueItem) => Promise<void>,
  classifyError: (err: unknown) => 'retryable' | 'permanent',
  storage: StorageLike | null = defaultStorage(),
): Promise<FlushResult> {
  const queue = loadOfflineQueue(storage)
  if (queue.length === 0) {
    return { synced: 0, remaining: 0, failed: loadFailedQueue(storage).length }
  }

  const processedIds = new Set<string>()
  const failed = loadFailedQueue(storage)
  let synced = 0

  for (let i = 0; i < queue.length; i += 1) {
    const item = queue[i]
    try {
      await executor(item)
      processedIds.add(item.id)
      synced += 1
    } catch (err) {
      if (classifyError(err) === 'permanent') {
        processedIds.add(item.id)
        failed.push({
          ...item,
          error: err instanceof Error ? err.message : 'Permanent sync error',
        })
      } else {
        break
      }
    }
  }

  const latestQueue = loadOfflineQueue(storage)
  const remaining = latestQueue.filter((item) => !processedIds.has(item.id))
  saveOfflineQueue(remaining, storage)
  saveFailedQueue(failed, storage)
  return { synced, remaining: remaining.length, failed: failed.length }
}
