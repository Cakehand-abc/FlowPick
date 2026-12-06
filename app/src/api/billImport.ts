import { apiClient } from './client'

export type BillPlatform = 'wechat' | 'alipay'

export interface BillImportItem {
  external_id: string
  platform: BillPlatform
  type: 'expense' | 'income'
  occurred_at: string
  merchant: string
  goods: string
  category_hint: string
  amount_cents: number
  partial_refund_cents: number
  payment_method: string
  card_last4: string | null
  note: string
  is_duplicate: boolean
}

export interface BillSkippedSample {
  occurred_at: string
  merchant: string
  goods: string
  amount_cents: number
  reason: string
}

export interface BillImportPreviewResponse {
  platform: BillPlatform
  filename: string
  total_rows: number
  expense_count: number
  income_count: number
  skipped_income_count: number
  skipped_neutral_count: number
  skipped_refund_count: number
  skipped_duplicate_count: number
  total_expense_cents: number
  total_income_cents: number
  date_from: string | null
  date_to: string | null
  items: BillImportItem[]
  skipped_samples: BillSkippedSample[]
}

export interface BillImportCommitRequest {
  platform: BillPlatform
  items: BillImportItem[]
  auto_confirm: boolean
  use_llm: boolean
  include_income: boolean
}

export interface BillImportCommitResponse {
  imported_confirmed_count: number
  imported_pending_count: number
  skipped_duplicate_count: number
  total_imported_cents: number
  total_imported_income_cents: number
}

export async function previewBillImportApi(
  file: File,
  password = '',
): Promise<BillImportPreviewResponse> {
  const form = new FormData()
  form.append('file', file)
  if (password.trim()) {
    form.append('password', password.trim())
  }
  const { data } = await apiClient.post<BillImportPreviewResponse>(
    '/api/v1/bill-import/preview',
    form,
    {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 60000,
    },
  )
  return data
}

export async function commitBillImportApi(
  payload: BillImportCommitRequest,
): Promise<BillImportCommitResponse> {
  const { data } = await apiClient.post<BillImportCommitResponse>(
    '/api/v1/bill-import/commit',
    payload,
    { timeout: 60000 },
  )
  return data
}
