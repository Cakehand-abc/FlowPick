import type { BudgetAlertItem, TransactionItem, TransactionType } from './bookkeeping'
import { apiClient } from './client'

export type PendingSource = 'email_imap' | 'android_notify' | 'manual_import'
export type PendingStatus = 'pending' | 'confirmed' | 'ignored' | 'merged'

export interface PendingTransactionItem {
  id: number
  user_id: number
  ledger_id: number
  source: PendingSource
  external_id: string | null
  fingerprint: string
  status: PendingStatus
  type: TransactionType
  amount_cents: number
  occurred_at: string
  card_last4: string | null
  matched_account_id: number | null
  matched_account_name: string | null
  suggested_category_id: number | null
  suggested_category_name: string | null
  suggested_category_icon: string | null
  merchant: string
  raw_subject: string
  raw_excerpt: string
  confirmed_tx_id: number | null
  merged_into_id: number | null
  classification_source: string
  classification_confidence: number
  classification_reason: string
  suggested_new_category_name: string | null
  suggested_new_category_icon: string | null
  budget_alerts?: BudgetAlertItem[]
  created_at: string
  updated_at: string
}

export interface PendingListResponse {
  pending_count: number
  items: PendingTransactionItem[]
}

export interface EmailSyncStatus {
  imap_enabled: boolean
  imap_host: string
  mailbox: string
  last_uid: number
  last_synced_at: string | null
  last_error: string | null
  total_email_captured: number
}

export interface EmailSyncTriggerResult {
  fetched: number
  created: number
  merged: number
  skipped: number
}

export async function fetchPendingListApi(status = 'pending'): Promise<PendingListResponse> {
  const { data } = await apiClient.get<PendingListResponse>('/api/v1/pending', {
    params: { status },
  })
  return data
}

export async function ingestPendingApi(payload: {
  source: PendingSource
  external_id?: string
  raw_subject: string
  raw_text: string
  occurred_at?: string
}): Promise<PendingTransactionItem> {
  const { data } = await apiClient.post<PendingTransactionItem>('/api/v1/pending/ingest', payload)
  return data
}

export async function confirmPendingApi(
  pendingId: number,
  payload: {
    account_id: number
    category_id?: number | null
    note?: string
    create_new_category?: boolean
    new_category_name?: string | null
    new_category_icon?: string | null
  },
): Promise<TransactionItem> {
  const { data } = await apiClient.post<TransactionItem>(
    `/api/v1/pending/${pendingId}/confirm`,
    payload,
  )
  return data
}

export async function ignorePendingApi(pendingId: number): Promise<void> {
  await apiClient.post(`/api/v1/pending/${pendingId}/ignore`)
}

export async function fetchEmailSyncStatusApi(): Promise<EmailSyncStatus> {
  const { data } = await apiClient.get<EmailSyncStatus>('/api/v1/email-sync/status')
  return data
}

export async function triggerEmailSyncApi(): Promise<EmailSyncTriggerResult> {
  const { data } = await apiClient.post<EmailSyncTriggerResult>('/api/v1/email-sync/trigger')
  return data
}
