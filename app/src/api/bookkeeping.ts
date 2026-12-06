import { apiClient } from './client'

export type AccountType = 'wechat' | 'alipay' | 'bank' | 'cash' | 'credit' | 'other'
export type CategoryType = 'expense' | 'income'
export type TransactionType = 'expense' | 'income' | 'transfer'

export interface AccountItem {
  id: number
  name: string
  type: AccountType
  card_last4: string | null
  balance_cents: number
  sort_order: number
  is_archived: boolean
  created_at: string
  updated_at: string
}

export interface AccountListResponse {
  total_balance_cents: number
  items: AccountItem[]
}

export interface CategoryItem {
  id: number
  user_id: number | null
  type: CategoryType
  name: string
  icon: string
  sort_order: number
  is_archived: boolean
  is_preset: boolean
}

export interface BudgetAlertItem {
  ledger_id: number
  category_id: number | null
  category_name: string | null
  year_month: string
  threshold: 80 | 100
  limit_cents: number
  spent_cents: number
  remaining_cents: number
  usage_percent: number
  title: string
  message: string
}

export interface TransactionItem {
  id: number
  client_tx_id: string
  ledger_id: number
  user_id: number
  account_id: number
  target_account_id: number | null
  category_id: number | null
  type: TransactionType
  amount_cents: number
  occurred_at: string
  note: string
  is_deleted: boolean
  created_at: string
  updated_at: string
  category_name: string | null
  category_icon: string | null
  account_name: string
  target_account_name: string | null
  budget_alerts?: BudgetAlertItem[]
}

export interface TransactionSummary {
  total_expense_cents: number
  total_income_cents: number
  net_cents: number
}

export interface TransactionListResponse {
  year_month: string
  summary: TransactionSummary
  total_count: number
  items: TransactionItem[]
}

export interface TransactionCreatePayload {
  client_tx_id: string
  ledger_id?: number
  type: TransactionType
  amount_cents: number
  account_id: number
  target_account_id?: number | null
  category_id?: number | null
  occurred_at?: string
  note?: string
}

export interface TransactionUpdatePayload {
  ledger_id?: number
  type?: TransactionType
  amount_cents?: number
  account_id?: number
  target_account_id?: number | null
  category_id?: number | null
  occurred_at?: string
  note?: string
}

export async function fetchAccountsApi(includeArchived = false): Promise<AccountListResponse> {
  const { data } = await apiClient.get<AccountListResponse>('/api/v1/accounts', {
    params: { include_archived: includeArchived },
  })
  return data
}

export async function fetchCategoriesApi(
  type?: CategoryType,
  includeArchived = false,
): Promise<CategoryItem[]> {
  const { data } = await apiClient.get<CategoryItem[]>('/api/v1/categories', {
    params: {
      ...(type ? { type } : {}),
      ...(includeArchived ? { include_archived: true } : {}),
    },
  })
  return data
}

export async function fetchTransactionsApi(params: {
  year_month?: string
  ledger_id?: number
  type?: TransactionType
  account_id?: number
  category_id?: number
  keyword?: string
  limit?: number
  offset?: number
}): Promise<TransactionListResponse> {
  const { data } = await apiClient.get<TransactionListResponse>('/api/v1/transactions', {
    params,
  })
  return data
}

export async function fetchTransactionByIdApi(id: number): Promise<TransactionItem> {
  const { data } = await apiClient.get<TransactionItem>(`/api/v1/transactions/${id}`)
  return data
}

export async function createTransactionApi(
  payload: TransactionCreatePayload,
): Promise<TransactionItem> {
  const { data } = await apiClient.post<TransactionItem>('/api/v1/transactions', payload)
  return data
}

export async function updateTransactionApi(
  id: number,
  payload: TransactionUpdatePayload,
): Promise<TransactionItem> {
  const { data } = await apiClient.patch<TransactionItem>(`/api/v1/transactions/${id}`, payload)
  return data
}

export interface ReimbursementSuggestion {
  expense_tx: TransactionItem
  income_tx: TransactionItem
  offset_amount_cents: number
  match_reason: string
  days_apart: number
}

export interface ReimbursementSuggestionListResponse {
  items: ReimbursementSuggestion[]
}

export interface OffsetReimbursementResponse {
  offset_amount_cents: number
  expense_action: 'deleted' | 'reduced'
  income_action: 'deleted' | 'reduced'
  remaining_expense_cents: number
  remaining_income_cents: number
}

export async function deleteTransactionApi(id: number): Promise<void> {
  await apiClient.delete(`/api/v1/transactions/${id}`)
}

export async function fetchReimbursementSuggestionsApi(
  yearMonth?: string,
): Promise<ReimbursementSuggestionListResponse> {
  const { data } = await apiClient.get<ReimbursementSuggestionListResponse>(
    '/api/v1/transactions/reimbursement-suggestions',
    { params: yearMonth ? { year_month: yearMonth } : undefined },
  )
  return data
}

export async function offsetReimbursementApi(payload: {
  expense_tx_id: number
  income_tx_id: number
  amount_cents?: number
}): Promise<OffsetReimbursementResponse> {
  const { data } = await apiClient.post<OffsetReimbursementResponse>(
    '/api/v1/transactions/offset-reimbursement',
    payload,
  )
  return data
}
