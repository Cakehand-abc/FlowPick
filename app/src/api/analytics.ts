import type { AccountItem, AccountType, CategoryItem, CategoryType, TransactionType } from './bookkeeping'
import { apiClient } from './client'

export interface DailyStatsPoint {
  date: string
  expense_cents: number
  income_cents: number
}

export interface CategoryStatsItem {
  category_id: number | null
  category_name: string
  category_icon: string
  amount_cents: number
  tx_count: number
  ratio_bp: number
}

export interface MonthlyStatsResponse {
  year_month: string
  total_expense_cents: number
  total_income_cents: number
  net_cents: number
  tx_count: number
  daily_series: DailyStatsPoint[]
  expense_by_category: CategoryStatsItem[]
  income_by_category: CategoryStatsItem[]
}

export interface TrendMonthPoint {
  year_month: string
  expense_cents: number
  income_cents: number
  net_cents: number
}

export interface TrendStatsResponse {
  items: TrendMonthPoint[]
}

export type BudgetStatus = 'normal' | 'warning' | 'exceeded'

export interface BudgetProgressOut {
  id: number
  ledger_id: number
  category_id: number | null
  category_name: string | null
  category_icon: string | null
  year_month: string
  limit_cents: number
  spent_cents: number
  remaining_cents: number
  usage_percent: number
  status: BudgetStatus
  is_recurring: boolean
}

export interface BudgetListResponse {
  year_month: string
  total_budget: BudgetProgressOut | null
  category_budgets: BudgetProgressOut[]
}

export async function fetchMonthlyStatsApi(yearMonth: string): Promise<MonthlyStatsResponse> {
  const { data } = await apiClient.get<MonthlyStatsResponse>('/api/v1/stats/monthly', {
    params: { year_month: yearMonth },
  })
  return data
}

export async function fetchTrendStatsApi(
  endMonth: string,
  months = 6,
): Promise<TrendStatsResponse> {
  const { data } = await apiClient.get<TrendStatsResponse>('/api/v1/stats/trend', {
    params: { end_month: endMonth, months },
  })
  return data
}

export async function fetchBudgetsApi(yearMonth: string): Promise<BudgetListResponse> {
  const { data } = await apiClient.get<BudgetListResponse>('/api/v1/budgets', {
    params: { year_month: yearMonth },
  })
  return data
}

export async function upsertBudgetApi(payload: {
  year_month: string
  category_id: number | null
  limit_cents: number
}): Promise<BudgetProgressOut> {
  const { data } = await apiClient.put<BudgetProgressOut>('/api/v1/budgets', payload)
  return data
}

export async function deleteBudgetApi(budgetId: number): Promise<void> {
  await apiClient.delete(`/api/v1/budgets/${budgetId}`)
}

export async function createAccountApi(payload: {
  name: string
  type: AccountType
  balance_cents: number
  card_last4?: string | null
  sort_order?: number
}): Promise<AccountItem> {
  const { data } = await apiClient.post<AccountItem>('/api/v1/accounts', payload)
  return data
}

export async function updateAccountApi(
  accountId: number,
  payload: {
    name?: string
    type?: AccountType
    card_last4?: string | null
    sort_order?: number
    is_archived?: boolean
  },
): Promise<AccountItem> {
  const { data } = await apiClient.patch<AccountItem>(`/api/v1/accounts/${accountId}`, payload)
  return data
}

export async function calibrateAccountApi(
  accountId: number,
  payload: {
    actual_balance_cents: number
    note?: string
  },
): Promise<{ account: AccountItem; diff_cents: number; transaction_id: number | null }> {
  const { data } = await apiClient.post<{
    account: AccountItem
    diff_cents: number
    transaction_id: number | null
  }>(`/api/v1/accounts/${accountId}/calibrate`, payload)
  return data
}

export async function createCategoryApi(payload: {
  type: CategoryType
  name: string
  icon: string
  sort_order?: number
}): Promise<CategoryItem> {
  const { data } = await apiClient.post<CategoryItem>('/api/v1/categories', payload)
  return data
}

export async function updateCategoryApi(
  categoryId: number,
  payload: {
    name?: string
    icon?: string
    sort_order?: number
    is_archived?: boolean
  },
): Promise<CategoryItem> {
  const { data } = await apiClient.patch<CategoryItem>(`/api/v1/categories/${categoryId}`, payload)
  return data
}

export async function downloadTransactionsCsv(params: {
  year_month: string
  type?: TransactionType
  keyword?: string
}): Promise<void> {
  const response = await apiClient.get<Blob>('/api/v1/transactions/export', {
    params,
    responseType: 'blob',
  })
  const blob = new Blob([response.data], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `flowpick-${params.year_month}.csv`
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  setTimeout(() => {
    URL.revokeObjectURL(url)
  }, 1000)
}
