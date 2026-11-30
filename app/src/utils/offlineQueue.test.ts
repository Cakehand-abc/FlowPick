import assert from 'node:assert/strict'
import test from 'node:test'

import {
  enqueueOfflineItem,
  flushOfflineQueue,
  loadFailedQueue,
  loadOfflineQueue,
  type StorageLike,
} from './offlineQueue.ts'

function createMemoryStorage(): StorageLike {
  const map = new Map<string, string>()
  return {
    getItem: (k) => map.get(k) ?? null,
    setItem: (k, v) => {
      map.set(k, v)
    },
  }
}

test('enqueue deduplicates by client_tx_id and external_id', () => {
  const storage = createMemoryStorage()
  enqueueOfflineItem(
    {
      id: '1',
      kind: 'create_transaction',
      createdAt: '2026-11-30T00:00:00Z',
      payload: {
        client_tx_id: 'uuid-1',
        type: 'expense',
        amount_cents: 1000,
        account_id: 1,
        category_id: 1,
      },
    },
    storage,
  )
  enqueueOfflineItem(
    {
      id: '2',
      kind: 'create_transaction',
      createdAt: '2026-11-30T00:01:00Z',
      payload: {
        client_tx_id: 'uuid-1',
        type: 'expense',
        amount_cents: 1000,
        account_id: 1,
        category_id: 1,
      },
    },
    storage,
  )
  enqueueOfflineItem(
    {
      id: '3',
      kind: 'ingest_pending',
      createdAt: '2026-11-30T00:02:00Z',
      payload: {
        source: 'android_notify',
        external_id: 'ext-1',
        raw_subject: '微信支付',
        raw_text: '消费10元',
      },
    },
    storage,
  )
  enqueueOfflineItem(
    {
      id: '4',
      kind: 'ingest_pending',
      createdAt: '2026-11-30T00:03:00Z',
      payload: {
        source: 'android_notify',
        external_id: 'ext-1',
        raw_subject: '微信支付',
        raw_text: '消费10元',
      },
    },
    storage,
  )

  assert.equal(loadOfflineQueue(storage).length, 2)
})

test('flush preserves FIFO order, stops on retryable 5xx, and isolates permanent 422', async () => {
  const storage = createMemoryStorage()
  enqueueOfflineItem(
    {
      id: 'a',
      kind: 'create_transaction',
      createdAt: '2026-11-30T00:00:00Z',
      payload: {
        client_tx_id: 'u-a',
        type: 'expense',
        amount_cents: 100,
        account_id: 1,
        category_id: 1,
      },
    },
    storage,
  )
  enqueueOfflineItem(
    {
      id: 'b',
      kind: 'create_transaction',
      createdAt: '2026-11-30T00:01:00Z',
      payload: {
        client_tx_id: 'u-b',
        type: 'expense',
        amount_cents: 200,
        account_id: 1,
        category_id: 1,
      },
    },
    storage,
  )
  enqueueOfflineItem(
    {
      id: 'c',
      kind: 'create_transaction',
      createdAt: '2026-11-30T00:02:00Z',
      payload: {
        client_tx_id: 'u-c',
        type: 'expense',
        amount_cents: 300,
        account_id: 1,
        category_id: 1,
      },
    },
    storage,
  )

  const order: string[] = []
  const res1 = await flushOfflineQueue(
    async (item) => {
      order.push(item.id)
      if (item.id === 'b') {
        throw new Error('503')
      }
    },
    (err) => (err instanceof Error && err.message === '422' ? 'permanent' : 'retryable'),
    storage,
  )
  assert.deepEqual(order, ['a', 'b'])
  assert.deepEqual(res1, { synced: 1, remaining: 2, failed: 0 })

  // Now 'b' fails permanently (422) and 'c' succeeds
  const res2 = await flushOfflineQueue(
    async (item) => {
      if (item.id === 'b') {
        throw new Error('422')
      }
    },
    (err) => (err instanceof Error && err.message === '422' ? 'permanent' : 'retryable'),
    storage,
  )
  assert.deepEqual(res2, { synced: 1, remaining: 0, failed: 1 })
  assert.equal(loadOfflineQueue(storage).length, 0)
  assert.equal(loadFailedQueue(storage).length, 1)
  assert.equal(loadFailedQueue(storage)[0].id, 'b')
})

test('flush preserves items concurrently enqueued during async sync', async () => {
  const storage = createMemoryStorage()
  enqueueOfflineItem(
    {
      id: 'first',
      kind: 'create_transaction',
      createdAt: '2026-11-30T00:00:00Z',
      payload: {
        client_tx_id: 'u-first',
        type: 'expense',
        amount_cents: 100,
        account_id: 1,
        category_id: 1,
      },
    },
    storage,
  )

  const res = await flushOfflineQueue(
    async (item) => {
      if (item.id === 'first') {
        enqueueOfflineItem(
          {
            id: 'concurrent',
            kind: 'create_transaction',
            createdAt: '2026-11-30T00:00:01Z',
            payload: {
              client_tx_id: 'u-concurrent',
              type: 'expense',
              amount_cents: 200,
              account_id: 1,
              category_id: 1,
            },
          },
          storage,
        )
      }
    },
    () => 'retryable',
    storage,
  )

  assert.deepEqual(res, { synced: 1, remaining: 1, failed: 0 })
  const remaining = loadOfflineQueue(storage)
  assert.equal(remaining.length, 1)
  assert.equal(remaining[0].id, 'concurrent')
})

test('401 error is treated as retryable so queue is preserved for re-login', async () => {
  const storage = createMemoryStorage()
  enqueueOfflineItem(
    {
      id: 'auth-1',
      kind: 'create_transaction',
      createdAt: '2026-11-30T00:00:00Z',
      payload: {
        client_tx_id: 'u-auth-1',
        type: 'expense',
        amount_cents: 500,
        account_id: 1,
        category_id: 1,
      },
    },
    storage,
  )

  const res = await flushOfflineQueue(
    async () => {
      throw new Error('401')
    },
    (err) => (err instanceof Error && err.message === '401' ? 'retryable' : 'permanent'),
    storage,
  )

  assert.deepEqual(res, { synced: 0, remaining: 1, failed: 0 })
  assert.equal(loadOfflineQueue(storage).length, 1)
  assert.equal(loadFailedQueue(storage).length, 0)
})
