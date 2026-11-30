import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import {
  createTransactionApi,
  deleteTransactionApi,
  fetchAccountsApi,
  fetchCategoriesApi,
  fetchTransactionsApi,
  updateTransactionApi,
  type AccountItem,
  type CategoryItem,
  type TransactionCreatePayload,
  type TransactionItem,
  type TransactionSummary,
  type TransactionType,
  type TransactionUpdatePayload,
} from '@/api/bookkeeping'

const LAST_ACCOUNT_KEY = 'flowpick_last_account_id'

function getCurrentYearMonth(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  return `${y}-${m}`
}

function shiftYearMonth(ym: string, deltaMonths: number): string {
  const [yStr, mStr] = ym.split('-')
  const d = new Date(Number(yStr), Number(mStr) - 1 + deltaMonths, 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

export const useBookkeepingStore = defineStore('bookkeeping', () => {
  const yearMonth = ref<string>(getCurrentYearMonth())
  const accounts = ref<AccountItem[]>([])
  const totalBalanceCents = ref<number>(0)
  const categories = ref<CategoryItem[]>([])
  const transactions = ref<TransactionItem[]>([])
  const summary = ref<TransactionSummary>({
    total_expense_cents: 0,
    total_income_cents: 0,
    net_cents: 0,
  })
  const totalCount = ref<number>(0)
  const loading = ref<boolean>(false)
  const filterKeyword = ref<string>('')
  const filterType = ref<TransactionType | ''>('')
  const lastAccountId = ref<number | null>(
    Number(localStorage.getItem(LAST_ACCOUNT_KEY)) || null,
  )

  const expenseCategories = computed(() =>
    categories.value.filter((c) => c.type === 'expense'),
  )
  const incomeCategories = computed(() =>
    categories.value.filter((c) => c.type === 'income'),
  )

  function rememberAccount(accountId: number): void {
    lastAccountId.value = accountId
    localStorage.setItem(LAST_ACCOUNT_KEY, String(accountId))
  }

  async function loadAccounts(): Promise<void> {
    const res = await fetchAccountsApi(false)
    accounts.value = res.items
    totalBalanceCents.value = res.total_balance_cents
  }

  async function loadCategories(): Promise<void> {
    categories.value = await fetchCategoriesApi()
  }

  async function loadTransactions(): Promise<void> {
    loading.value = true
    try {
      const res = await fetchTransactionsApi({
        year_month: yearMonth.value,
        type: filterType.value || undefined,
        keyword: filterKeyword.value.trim() || undefined,
      })
      transactions.value = res.items
      summary.value = res.summary
      totalCount.value = res.total_count
    } finally {
      loading.value = false
    }
  }

  async function loadAll(): Promise<void> {
    await Promise.all([loadAccounts(), loadCategories(), loadTransactions()])
  }

  function stepYearMonth(delta: number): void {
    yearMonth.value = shiftYearMonth(yearMonth.value, delta)
  }

  function clearFilters(): void {
    filterKeyword.value = ''
    filterType.value = ''
  }

  async function changeMonth(delta: number): Promise<void> {
    const prev = yearMonth.value
    yearMonth.value = shiftYearMonth(prev, delta)
    try {
      await loadTransactions()
    } catch (err) {
      yearMonth.value = prev
      throw err
    }
  }

  async function createTransaction(payload: TransactionCreatePayload): Promise<TransactionItem> {
    const created = await createTransactionApi(payload)
    rememberAccount(payload.account_id)
    clearFilters()
    await Promise.all([loadAccounts(), loadTransactions()])
    return created
  }

  async function updateTransaction(
    id: number,
    payload: TransactionUpdatePayload,
  ): Promise<TransactionItem> {
    const updated = await updateTransactionApi(id, payload)
    if (payload.account_id) {
      rememberAccount(payload.account_id)
    }
    await Promise.all([loadAccounts(), loadTransactions()])
    return updated
  }

  async function deleteTransaction(id: number): Promise<void> {
    await deleteTransactionApi(id)
    await Promise.all([loadAccounts(), loadTransactions()])
  }

  return {
    yearMonth,
    accounts,
    totalBalanceCents,
    categories,
    expenseCategories,
    incomeCategories,
    transactions,
    summary,
    totalCount,
    loading,
    filterKeyword,
    filterType,
    lastAccountId,
    rememberAccount,
    loadAccounts,
    loadCategories,
    loadTransactions,
    loadAll,
    stepYearMonth,
    clearFilters,
    changeMonth,
    createTransaction,
    updateTransaction,
    deleteTransaction,
  }
})
