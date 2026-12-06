<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { showConfirmDialog, showToast } from 'vant'

import { fetchBudgetsApi, upsertBudgetApi, type BudgetProgressOut } from '@/api/analytics'
import {
  fetchReimbursementSuggestionsApi,
  offsetReimbursementApi,
  type ReimbursementSuggestion,
  type TransactionItem,
  type TransactionType,
} from '@/api/bookkeeping'
import { fetchInvestOverview, simulateMilestones } from '@/api/invest'
import { fetchPendingListApi } from '@/api/pending'
import { useAuthStore } from '@/stores/auth'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { useOfflineQueueStore } from '@/stores/offlineQueue'
import { formatYearMonthTitle, getBudgetColor, toShanghaiDateKey } from '@/utils/formatters'
import { notifyStrategyAlerts } from '@/utils/budgetAlerts'
import { resolveAccountIcon, resolveCategoryIcon } from '@/utils/icons'
import { formatCents, yuanToCents } from '@/utils/money'

const router = useRouter()
const authStore = useAuthStore()
const store = useBookkeepingStore()
const offlineStore = useOfflineQueueStore()
const totalBudget = ref<BudgetProgressOut | null>(null)
const categoryBudgets = ref<BudgetProgressOut[]>([])
const pendingCount = ref<number>(0)
const reimbSuggestions = ref<ReimbursementSuggestion[]>([])
const offsettingPairKey = ref<string | null>(null)
const DISMISSED_REIMB_KEY = 'flowpick_dismissed_reimbursements'
const showFailedPopup = ref(false)
const editingCatBudget = ref<BudgetProgressOut | null>(null)
const quickLimitInput = ref('')
const investAumCents = ref(0)
const investPnlCents = ref(0)
const cashBucketsCents = ref(0)
const investMode = ref('NO_OP')
const failedDcaCount = ref(0)
const nextMilestoneLabel = ref('20万')
const nextMilestonePct = ref('0.0%')
const triggeredRulesCount = ref(0)

const investStatusChip = computed(() => {
  if (failedDcaCount.value > 0) return { text: '定投异常', color: '#ee0a24' }
  if (investMode.value === 'REBALANCE') return { text: '蓝灯 · 需调仓', color: '#1677ff' }
  if (investMode.value === 'INCREMENTAL_REDIRECT') return { text: '橙灯 · 倾斜', color: '#ed6a0c' }
  return { text: '绿灯 · 正常', color: '#00a870' }
})

async function loadInvestSummary(): Promise<void> {
  try {
    const ov = await fetchInvestOverview()
    investAumCents.value = ov.total_active_aum_cents + ov.legacy_ignored_aum_cents
    investPnlCents.value = ov.total_unrealized_pnl_cents
    cashBucketsCents.value = ov.cash_buckets.reduce((s, b) => s + b.current_cents, 0)
    investMode.value = ov.default_plan.mode
    failedDcaCount.value = ov.recent_failed_dca_count
    triggeredRulesCount.value = ov.strategy_rules.filter((r) => r.triggered).length
    void notifyStrategyAlerts(ov.strategy_rules)
    try {
      const ms = await simulateMilestones({
        annual_return_bp: 720,
        monthly_contribution_cents: 200000,
      })
      const target = ms.items.find((i) => !i.reached) ?? ms.items[0]
      if (target) {
        nextMilestoneLabel.value = `${(target.target_cents / 1000000).toFixed(0)}万`
        nextMilestonePct.value = `${(target.progress_bp / 100).toFixed(1)}%`
      }
    } catch {
      // keep default milestone display
    }
  } catch {
    // ignore invest load errors on home
  }
}

async function loadBudgetBar(): Promise<void> {
  try {
    const bRes = await fetchBudgetsApi(store.yearMonth)
    totalBudget.value = bRes.total_budget
    categoryBudgets.value = bRes.category_budgets
  } catch {
    totalBudget.value = null
    categoryBudgets.value = []
  }
}

function openQuickCatBudget(b: BudgetProgressOut): void {
  editingCatBudget.value = b
  quickLimitInput.value = formatCents(b.limit_cents)
}

async function saveQuickCatBudget(): Promise<void> {
  if (!editingCatBudget.value) {
    return
  }
  let cents: number
  try {
    cents = yuanToCents(quickLimitInput.value.trim())
  } catch {
    showToast('金额格式无效或超出上限')
    return
  }
  try {
    await upsertBudgetApi({
      year_month: editingCatBudget.value.is_recurring ? 'default' : store.yearMonth,
      category_id: editingCatBudget.value.category_id,
      limit_cents: cents,
    })
    editingCatBudget.value = null
    showToast('已更新每月固定限额')
    await loadBudgetBar()
  } catch {
    showToast('保存失败，请检查网络')
  }
}

async function loadPendingCount(): Promise<void> {
  try {
    const pRes = await fetchPendingListApi('pending')
    pendingCount.value = pRes.pending_count
  } catch {
    // keep previous count on transient failure
  }
}

function getDismissedReimbSet(): Set<string> {
  try {
    const raw = localStorage.getItem(DISMISSED_REIMB_KEY)
    const parsed = raw ? (JSON.parse(raw) as unknown) : []
    return Array.isArray(parsed) ? new Set(parsed.map(String)) : new Set()
  } catch {
    return new Set()
  }
}

function reimbPairKey(s: ReimbursementSuggestion): string {
  return `${s.expense_tx.id}-${s.income_tx.id}`
}

async function loadReimbursementSuggestions(): Promise<void> {
  try {
    const res = await fetchReimbursementSuggestionsApi(store.yearMonth)
    const dismissed = getDismissedReimbSet()
    reimbSuggestions.value = res.items.filter((item) => !dismissed.has(reimbPairKey(item)))
  } catch {
    reimbSuggestions.value = []
  }
}

async function handleOffsetSuggestion(s: ReimbursementSuggestion): Promise<void> {
  const key = reimbPairKey(s)
  if (offsettingPairKey.value) return
  offsettingPairKey.value = key
  try {
    await offsetReimbursementApi({
      expense_tx_id: s.expense_tx.id,
      income_tx_id: s.income_tx.id,
    })
    reimbSuggestions.value = reimbSuggestions.value.filter((item) => reimbPairKey(item) !== key)
    await Promise.all([store.loadAll(), loadBudgetBar(), loadReimbursementSuggestions()])
    showToast(`已核销报销/AA 抵消 ¥${formatCents(s.offset_amount_cents)}`)
  } catch {
    showToast('抵消失败，请稍后重试')
  } finally {
    offsettingPairKey.value = null
  }
}

function handleDismissSuggestion(s: ReimbursementSuggestion): void {
  const key = reimbPairKey(s)
  const dismissed = getDismissedReimbSet()
  dismissed.add(key)
  try {
    localStorage.setItem(DISMISSED_REIMB_KEY, JSON.stringify(Array.from(dismissed).slice(-100)))
  } catch {
    // ignore storage errors
  }
  reimbSuggestions.value = reimbSuggestions.value.filter((item) => reimbPairKey(item) !== key)
}

const formattedMonthTitle = computed(() => formatYearMonthTitle(store.yearMonth))

interface DayGroup {
  dateKey: string
  dateLabel: string
  expenseCents: number
  incomeCents: number
  items: TransactionItem[]
}

function formatDayLabel(dateKey: string): string {
  const todayKey = toShanghaiDateKey(new Date().toISOString())
  const yesterdayKey = toShanghaiDateKey(new Date(Date.now() - 86_400_000).toISOString())
  if (dateKey === todayKey) {
    return `${dateKey} 今天`
  }
  if (dateKey === yesterdayKey) {
    return `${dateKey} 昨天`
  }
  return dateKey
}

const dayGroups = computed<DayGroup[]>(() => {
  const map = new Map<string, DayGroup>()
  for (const tx of store.transactions) {
    const dateKey = toShanghaiDateKey(tx.occurred_at)
    let group = map.get(dateKey)
    if (!group) {
      group = {
        dateKey,
        dateLabel: formatDayLabel(dateKey),
        expenseCents: 0,
        incomeCents: 0,
        items: [],
      }
      map.set(dateKey, group)
    }
    if (tx.type === 'expense') {
      group.expenseCents += tx.amount_cents
    } else if (tx.type === 'income') {
      group.incomeCents += tx.amount_cents
    }
    group.items.push(tx)
  }
  return Array.from(map.values())
})

function txIconMeta(tx: TransactionItem) {
  if (tx.type === 'transfer') {
    return resolveCategoryIcon('transfer')
  }
  return resolveCategoryIcon(tx.category_icon, tx.category_name)
}

function txTitle(tx: TransactionItem): string {
  if (tx.type === 'transfer') {
    return `${tx.account_name} → ${tx.target_account_name ?? ''}`
  }
  return tx.category_name ?? '未分类'
}

function txSub(tx: TransactionItem): string {
  if (tx.type === 'transfer') {
    return tx.note ? `转账 · ${tx.note}` : '账户互转'
  }
  return tx.note ? `${tx.account_name} · ${tx.note}` : tx.account_name
}

function txAmountText(tx: TransactionItem): string {
  if (tx.type === 'expense') {
    return `-¥ ${formatCents(tx.amount_cents)}`
  }
  if (tx.type === 'income') {
    return `+¥ ${formatCents(tx.amount_cents)}`
  }
  return `¥ ${formatCents(tx.amount_cents)}`
}

async function handleChangeMonth(delta: number): Promise<void> {
  try {
    await store.changeMonth(delta)
    await Promise.all([loadBudgetBar(), loadReimbursementSuggestions()])
  } catch {
    showToast('切换月份失败，请重试')
  }
}

const isFiltered = computed(
  () => Boolean(store.filterKeyword.trim() || store.filterType),
)

const filterOptions: { value: TransactionType | ''; label: string }[] = [
  { value: '', label: '全部' },
  { value: 'expense', label: '支出' },
  { value: 'income', label: '收入' },
]

async function handleFlushOffline(): Promise<void> {
  const res = await offlineStore.flush()
  if (res.synced > 0) {
    showToast(`已同步 ${res.synced} 笔离线记录`)
    await Promise.all([store.loadAll(), loadBudgetBar(), loadPendingCount()])
  } else if (res.remaining > 0) {
    showToast('同步未完成，请检查网络连接')
  }
}
async function handleFilterSearch(): Promise<void> {
  try {
    await store.loadTransactions()
  } catch {
    showToast('筛选流水失败')
  }
}

async function handleSelectType(val: TransactionType | ''): Promise<void> {
  store.filterType = val
  await handleFilterSearch()
}

async function handleResetFilters(): Promise<void> {
  store.clearFilters()
  await handleFilterSearch()
}

async function handleDelete(tx: TransactionItem): Promise<void> {
  try {
    await showConfirmDialog({
      title: '确认删除',
      message: '删除后将自动恢复对应账户余额，是否继续？',
    })
  } catch {
    return
  }

  try {
    await store.deleteTransaction(tx.id)
    await loadBudgetBar()
    showToast('已删除')
  } catch {
    showToast('删除失败，请重试')
  }
}

function handleDataChanged(): void {
  void Promise.all([
    loadInvestSummary(),
    loadBudgetBar(),
    loadPendingCount(),
    loadReimbursementSuggestions(),
  ])
}

onMounted(async () => {
  window.addEventListener('flowpick:data-changed', handleDataChanged)
  try {
    await Promise.all([
      store.loadAll(),
      loadBudgetBar(),
      loadPendingCount(),
      loadInvestSummary(),
      loadReimbursementSuggestions(),
    ])
  } catch {
    showToast('拉取账务数据失败，请检查后端连接')
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('flowpick:data-changed', handleDataChanged)
})
</script>

<template>
  <div class="fp-page home-page">
    <div class="month-bar">
      <van-button size="mini" icon="arrow-left" round @click="handleChangeMonth(-1)" />
      <span class="month-title">{{ formattedMonthTitle }}</span>
      <van-button size="mini" icon="arrow" round @click="handleChangeMonth(1)" />
      <van-button
        size="mini"
        icon="plus"
        round
        plain
        aria-label="补记一笔"
        @click="router.push('/record')"
      />
    </div>

    <div class="summary-card">
      <div class="summary-top">
        <span>日常账本 · {{ authStore.me?.username ?? '离线模式' }}</span>
        <span>总资产 ¥ {{ formatCents(store.totalBalanceCents + investAumCents + cashBucketsCents) }}</span>
      </div>
      <div class="summary-expense-label">{{ isFiltered ? '筛选结果支出' : '本月支出' }}</div>
      <div class="summary-amount">¥ {{ formatCents(store.summary.total_expense_cents) }}</div>
      <div class="summary-bottom">
        <span>基金市值 ¥ {{ formatCents(investAumCents) }}</span>
        <span>
          基金浮盈
          {{ investPnlCents >= 0 ? '+' : '-' }}¥{{ formatCents(Math.abs(investPnlCents)) }}
        </span>
      </div>
    </div>

    <div class="cockpit-strip" @click="router.push('/invest')">
      <span class="cockpit-dot" :style="{ backgroundColor: investStatusChip.color }" />
      <span :style="{ color: investStatusChip.color, fontWeight: 600 }">{{ investStatusChip.text }}</span>
      <span class="cockpit-sep">·</span>
      <span>冲刺{{ nextMilestoneLabel }} {{ nextMilestonePct }}</span>
      <span class="cockpit-sep">·</span>
      <span>隔离池 ¥{{ formatCents(cashBucketsCents) }} ›</span>
    </div>

    <div class="budget-mini" @click="router.push('/manage/budgets')">
      <template v-if="totalBudget">
        <div class="budget-mini-top">
          <span>本月预算 ¥{{ formatCents(totalBudget.spent_cents) }} / ¥{{ formatCents(totalBudget.limit_cents) }}</span>
          <span :style="{ color: getBudgetColor(totalBudget.status), fontWeight: 600 }">
            {{ totalBudget.usage_percent }}%
          </span>
        </div>
        <van-progress
          :percentage="Math.min(100, totalBudget.usage_percent)"
          :color="getBudgetColor(totalBudget.status)"
          :show-pivot="false"
          stroke-width="6"
          style="margin-top: 6px"
        />
      </template>
      <div v-else class="budget-mini-empty">本月尚未设置预算，点击快速设置 ›</div>
    </div>

    <div
      v-for="cb in categoryBudgets"
      :key="cb.id"
      class="budget-mini"
      @click="openQuickCatBudget(cb)"
    >
      <div class="budget-mini-top">
        <span>
          {{ cb.category_name ?? '分类' }}
          <van-tag v-if="cb.is_recurring" type="primary" plain style="margin-left: 4px">
            每月固定
          </van-tag>
        </span>
        <span :style="{ color: getBudgetColor(cb.status), fontWeight: 600 }">
          ¥{{ formatCents(cb.spent_cents) }} / ¥{{ formatCents(cb.limit_cents) }} ({{ cb.usage_percent }}%)
        </span>
      </div>
      <van-progress
        :percentage="Math.min(100, cb.usage_percent)"
        :color="getBudgetColor(cb.status)"
        :show-pivot="false"
        stroke-width="6"
        style="margin-top: 6px"
      />
    </div>

    <div
      v-if="triggeredRulesCount > 0"
      class="failed-banner"
      @click="router.push('/invest')"
    >
      <span>有 {{ triggeredRulesCount }} 条基金止盈/加仓策略已触发</span>
      <span>去查看 ›</span>
    </div>

    <div
      v-if="pendingCount > 0"
      class="pending-banner"
      @click="router.push('/pending')"
    >
      <span>有 {{ pendingCount }} 笔自动捕获账单待确认</span>
      <span>去处理 ›</span>
    </div>

    <div
      v-for="s in reimbSuggestions"
      :key="reimbPairKey(s)"
      class="reimb-banner"
    >
      <div class="reimb-banner-text">
        <div class="reimb-banner-title">
          疑似报销/AA：{{ s.income_tx.account_name }}「{{ s.income_tx.note || '收入' }}」+¥{{
            formatCents(s.offset_amount_cents)
          }}
        </div>
        <div class="reimb-banner-sub">
          可抵消 {{ s.expense_tx.account_name }}「{{ s.expense_tx.note || '支出' }}」-{{
            formatCents(s.expense_tx.amount_cents)
          }}（{{ s.match_reason }}）
        </div>
      </div>
      <div class="reimb-banner-actions">
        <van-button size="mini" plain round @click="handleDismissSuggestion(s)">忽略</van-button>
        <van-button
          size="mini"
          type="primary"
          round
          :loading="offsettingPairKey === reimbPairKey(s)"
          @click="handleOffsetSuggestion(s)"
        >
          抵消
        </van-button>
      </div>
    </div>

    <div
      v-if="offlineStore.pendingCount > 0"
      class="offline-banner"
      @click="handleFlushOffline"
    >
      <span>有 {{ offlineStore.pendingCount }} 笔离线记录待同步</span>
      <span>{{ offlineStore.syncing ? '同步中...' : '立即同步 ›' }}</span>
    </div>

    <div
      v-if="offlineStore.failedItems.length > 0"
      class="failed-banner"
      @click="showFailedPopup = true"
    >
      <span>有 {{ offlineStore.failedItems.length }} 笔离线记录同步失败</span>
      <span>查看详情 ›</span>
    </div>

    <van-popup v-model:show="showFailedPopup" position="bottom" round>
      <div style="padding: 16px">
        <div style="font-size: 16px; font-weight: 600; text-align: center; margin-bottom: 12px">
          离线同步失败记录
        </div>
        <van-cell-group inset>
          <van-cell
            v-for="f in offlineStore.failedItems"
            :key="f.id"
            :title="f.kind === 'create_transaction' ? '记账同步失败' : '通知上报失败'"
            :label="f.error || '业务校验未通过'"
          />
        </van-cell-group>
        <div style="padding-top: 14px">
          <van-button
            type="danger"
            plain
            block
            round
            @click="offlineStore.clearFailed(); showFailedPopup = false"
          >
            一键清除失败记录
          </van-button>
        </div>
      </div>
    </van-popup>

    <div class="filter-bar">
      <van-search
        v-model="store.filterKeyword"
        placeholder="搜索备注关键词"
        shape="round"
        background="transparent"
        style="flex: 1; padding: 0"
        @search="handleFilterSearch"
        @clear="handleFilterSearch"
      />
      <van-button v-if="isFiltered" size="mini" plain round @click="handleResetFilters">
        清空
      </van-button>
    </div>

    <div class="filter-pills">
      <van-tag
        v-for="opt in filterOptions"
        :key="opt.value || 'all'"
        :type="store.filterType === opt.value ? 'primary' : 'default'"
        size="medium"
        style="cursor: pointer"
        @click="handleSelectType(opt.value)"
      >
        {{ opt.label }}
      </van-tag>
    </div>

    <div v-if="store.accounts.length > 0" class="account-strip">
      <div v-for="acc in store.accounts" :key="acc.id" class="account-chip">
        <div class="account-chip-head">
          <van-icon
            :name="resolveAccountIcon(acc.type).icon"
            :color="resolveAccountIcon(acc.type).color"
            size="16"
          />
          <span class="account-chip-name">{{ acc.name }}</span>
          <span v-if="acc.card_last4" class="account-last4">*{{ acc.card_last4 }}</span>
        </div>
        <div class="account-chip-bal">¥ {{ formatCents(acc.balance_cents) }}</div>
      </div>
    </div>

    <div v-if="dayGroups.length === 0 && !store.loading" class="empty-wrap">
      <van-empty description="本月暂无流水，消费后将自动记账，也可点右上角 + 补记" />
    </div>

    <div v-for="group in dayGroups" :key="group.dateKey" class="day-group">
      <div class="day-header">
        <span>{{ group.dateLabel }}</span>
        <span class="day-sub">
          <template v-if="group.expenseCents > 0">支 ¥{{ formatCents(group.expenseCents) }}</template>
          <template v-if="group.expenseCents > 0 && group.incomeCents > 0"> · </template>
          <template v-if="group.incomeCents > 0">收 ¥{{ formatCents(group.incomeCents) }}</template>
        </span>
      </div>

      <div class="day-card">
        <van-swipe-cell v-for="tx in group.items" :key="tx.id">
          <van-cell
            clickable
            center
            :title="txTitle(tx)"
            :label="txSub(tx)"
            @click="router.push(`/record/${tx.id}`)"
          >
            <template #icon>
              <div
                class="tx-icon"
                :style="{ backgroundColor: `${txIconMeta(tx).color}1a`, color: txIconMeta(tx).color }"
              >
                <van-icon :name="txIconMeta(tx).icon" size="18" />
              </div>
            </template>
            <template #value>
              <span
                class="tx-amount"
                :class="{
                  'tx-amount--expense': tx.type === 'expense',
                  'tx-amount--income': tx.type === 'income',
                }"
              >
                {{ txAmountText(tx) }}
              </span>
            </template>
          </van-cell>
          <template #right>
            <van-button
              square
              type="danger"
              text="删除"
              style="height: 100%"
              @click="handleDelete(tx)"
            />
          </template>
        </van-swipe-cell>
      </div>
    </div>

    <van-popup
      :show="Boolean(editingCatBudget)"
      position="bottom"
      round
      @update:show="(v) => !v && (editingCatBudget = null)"
    >
      <div style="padding: 16px 0 20px">
        <div style="text-align: center; font-size: 16px; font-weight: 600; margin-bottom: 12px">
          修改「{{ editingCatBudget?.category_name }}」每月固定限额
        </div>
        <van-cell-group inset>
          <van-field v-model="quickLimitInput" label="限额(元)" placeholder="如：200.00" />
        </van-cell-group>
        <div style="padding: 16px">
          <van-button type="primary" block round @click="saveQuickCatBudget">保存限额</van-button>
        </div>
      </div>
    </van-popup>
  </div>
</template>

<style scoped>
.home-page {
  padding-bottom: 84px;
}

.month-bar {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 16px;
  margin-bottom: 12px;
}

.month-title {
  font-size: 16px;
  font-weight: 600;
  color: #1d2129;
}

.summary-card {
  background: linear-gradient(135deg, #1677ff, #3b9bff);
  color: #fff;
  border-radius: 16px;
  padding: 18px;
}

.summary-top {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  opacity: 0.9;
}

.summary-expense-label {
  font-size: 12px;
  opacity: 0.85;
  margin-top: 12px;
}

.summary-amount {
  font-size: 30px;
  font-weight: 700;
  margin: 4px 0 10px;
}

.summary-bottom {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
  opacity: 0.95;
}

.account-strip {
  display: flex;
  gap: 10px;
  overflow-x: auto;
  padding: 12px 0 4px;
  scrollbar-width: none;
  -ms-overflow-style: none;
}

.account-strip::-webkit-scrollbar {
  display: none;
}

.budget-mini {
  background: #ffffff;
  border-radius: 12px;
  padding: 10px 12px;
  margin-top: 10px;
  cursor: pointer;
}

.cockpit-strip {
  margin-top: 10px;
  background: #ffffff;
  border-radius: 12px;
  padding: 9px 12px;
  font-size: 12px;
  color: #4e5969;
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  overflow: hidden;
  white-space: nowrap;
}

.cockpit-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}

.cockpit-sep {
  color: #c9cdd4;
}

.budget-mini-top {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #4e5969;
}

.budget-mini-empty {
  font-size: 12px;
  color: #86909c;
  text-align: center;
}

.pending-banner {
  margin-top: 10px;
  background: #fff7e6;
  color: #d46b08;
  border: 1px solid #ffd591;
  border-radius: 12px;
  padding: 10px 14px;
  font-size: 13px;
  font-weight: 600;
  display: flex;
  justify-content: space-between;
  align-items: center;
  cursor: pointer;
}

.offline-banner {
  margin-top: 10px;
  background: #e8f3ff;
  color: #1677ff;
  border: 1px solid #91caff;
  border-radius: 12px;
  padding: 10px 14px;
  font-size: 13px;
  font-weight: 600;
  display: flex;
  justify-content: space-between;
  align-items: center;
  cursor: pointer;
}

.failed-banner {
  margin-top: 10px;
  background: #fff1f0;
  color: #cf1322;
  border: 1px solid #ffa39e;
  border-radius: 12px;
  padding: 10px 14px;
  font-size: 13px;
  font-weight: 600;
  display: flex;
  justify-content: space-between;
  align-items: center;
  cursor: pointer;
}

.reimb-banner {
  margin-top: 10px;
  background: #f0f7ff;
  border: 1px solid #bae0ff;
  border-radius: 12px;
  padding: 10px 12px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}

.reimb-banner-text {
  min-width: 0;
  flex: 1;
}

.reimb-banner-title {
  font-size: 12px;
  font-weight: 600;
  color: #0958d9;
}

.reimb-banner-sub {
  font-size: 11px;
  color: #4e5969;
  margin-top: 2px;
}

.reimb-banner-actions {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}

.filter-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}

.filter-pills {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
}

.account-chip {
  background: #ffffff;
  border-radius: 12px;
  padding: 10px 12px;
  min-width: 118px;
  flex-shrink: 0;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.04);
}

.account-chip-head {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: #4e5969;
}

.account-chip-name {
  font-weight: 500;
}

.account-last4 {
  color: #86909c;
  font-size: 11px;
}

.account-chip-bal {
  margin-top: 6px;
  font-size: 14px;
  font-weight: 600;
  color: #1d2129;
}

.day-group {
  margin-top: 14px;
}

.day-header {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #86909c;
  padding: 0 4px 6px;
}

.day-card {
  background: #ffffff;
  border-radius: 12px;
  overflow: hidden;
}

.tx-icon {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-right: 10px;
}

.tx-amount {
  font-size: 15px;
  font-weight: 600;
  color: #1d2129;
}

.tx-amount--expense {
  color: #1d2129;
}

.tx-amount--income {
  color: #00b42a;
}

.empty-wrap {
  margin-top: 24px;
}

.fab-add {
  position: fixed;
  right: 20px;
  bottom: 72px;
  width: 54px;
  height: 54px;
  border-radius: 50%;
  border: none;
  background: #1677ff;
  color: #ffffff;
  box-shadow: 0 6px 16px rgba(22, 119, 255, 0.35);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  z-index: 99;
}

.fab-add:active {
  transform: scale(0.95);
}
</style>
