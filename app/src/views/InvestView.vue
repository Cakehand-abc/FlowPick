<script setup lang="ts">
import * as echarts from 'echarts'
import { showFailToast, showSuccessToast } from 'vant'
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  commitReconcile,
  createCashBucket,
  createDcaSchedule,
  createFund,
  createManualTrade,
  createStrategyRule,
  deleteCashBucket,
  deleteDcaSchedule,
  deleteStrategyRule,
  evaluateRebalance,
  fetchInvestOverview,
  formatBp,
  formatCents,
  listDcaSchedules,
  reconcileScreenshot,
  simulateMilestones,
  suggestDcaSchedules,
  syncInvestNav,
  updateCashBucket,
  updateFund,
  type CashBucketItem,
  type DcaScheduleItem,
  type DcaSuggestResponse,
  type InvestFundItem,
  type InvestOverview,
  type MilestoneSimulateResponse,
  type RebalancePlan,
  type ReconcileDiffItem,
} from '@/api/invest'
import { notifyStrategyAlerts } from '@/utils/budgetAlerts'

const loading = ref(false)
const syncing = ref(false)
const overview = ref<InvestOverview | null>(null)
const evalPlan = ref<RebalancePlan | null>(null)
const dcaSchedules = ref<DcaScheduleItem[]>([])

// New cash evaluator
const showEvalSheet = ref(false)
const evalAmountYuan = ref('')
const evaluating = ref(false)

// Screenshot / manual reconcile
const showReconcileSheet = ref(false)
const reconciling = ref(false)
const reconcileDiffs = ref<ReconcileDiffItem[]>([])
const manualSharesMap = ref<Record<number, string>>({})
const manualCostMap = ref<Record<number, string>>({})

// Cash bucket modal
const showBucketSheet = ref(false)
const bucketName = ref('')
const bucketType = ref<'SHORT_TERM_BUDGET' | 'EMERGENCY_RESERVE'>('SHORT_TERM_BUDGET')
const bucketCurrentYuan = ref('')
const bucketTargetYuan = ref('')
const bucketNote = ref('')

// Quick update cash bucket balance
const showBucketEditSheet = ref(false)
const editingBucket = ref<CashBucketItem | null>(null)
const editingBucketYuan = ref('')

// DCA schedule modal
const showDcaSheet = ref(false)
const dcaFundId = ref<number | null>(null)
const dcaAmountYuan = ref('10')
const dcaFrequency = ref<'TRADING_DAILY' | 'BIWEEKLY' | 'MONTHLY_DAYS'>('TRADING_DAILY')
const dcaAnchorDate = ref('2026-12-03')
const dcaDaysText = ref('19')
const dcaKeyword = ref('')

// Milestones & DCA Tier Suggester
const milestoneReturnBp = ref<number>(720)
const milestoneMonthlyYuan = ref('2000')
const milestoneData = ref<MilestoneSimulateResponse | null>(null)
const showSuggestSheet = ref(false)
const suggestMonthlyYuan = ref('2000')
const suggestData = ref<DcaSuggestResponse | null>(null)

// Edit fund daily limit modal
const showFundLimitSheet = ref(false)
const editingFund = ref<InvestFundItem | null>(null)
const editingFundLimitYuan = ref('')

// Add new fund modal
const showAddFundSheet = ref(false)
const newFundGroupId = ref<number | null>(null)
const newFundCode = ref('')
const newFundName = ref('')
const newFundLimitYuan = ref('')

// Custom buy/sell strategy rule modal
const showRuleSheet = ref(false)
const ruleFundId = ref<number | null>(null)
const ruleType = ref<'TAKE_PROFIT' | 'BUY_DIP'>('TAKE_PROFIT')
const ruleTriggerPct = ref('15')
const ruleActionMode = ref<'PERCENT' | 'FIXED_CENTS'>('PERCENT')
const ruleActionVal = ref('50')
const ruleNote = ref('')

const activeCollapse = ref<string[]>([])
const chartEl = ref<HTMLDivElement | null>(null)
let chartInstance: echarts.ECharts | null = null

const activePlan = computed(() => evalPlan.value ?? overview.value?.default_plan ?? null)

const fundById = computed(() => {
  const map: Record<number, InvestFundItem> = {}
  for (const f of overview.value?.funds ?? []) {
    map[f.id] = f
  }
  return map
})

const diffByFundId = computed(() => {
  const map: Record<number, ReconcileDiffItem> = {}
  for (const d of reconcileDiffs.value) {
    if (d.fund_id !== null) {
      map[d.fund_id] = d
    }
  }
  return map
})

const emergencyBucketReached = computed(() =>
  (overview.value?.cash_buckets ?? []).some(
    (b) => b.bucket_type === 'EMERGENCY_RESERVE' && b.target_cents > 0 && b.current_cents >= b.target_cents,
  ),
)

const statusBadge = computed(() => {
  if (!overview.value) {
    return { text: '加载中', type: 'default' as const }
  }
  if (overview.value.recent_failed_dca_count > 0) {
    return {
      text: `近期有 ${overview.value.recent_failed_dca_count} 笔定投扣款失败`,
      type: 'danger' as const,
    }
  }
  const mode = activePlan.value?.mode ?? 'NO_OP'
  if (mode === 'NO_OP') return { text: '绿灯 · 无需操作', type: 'success' as const }
  if (mode === 'INCREMENTAL_REDIRECT') return { text: '橙灯 · 增量倾斜', type: 'warning' as const }
  return { text: `蓝灯 · ${mode}`, type: 'primary' as const }
})

function l1Label(ac: string): string {
  if (ac === 'EQUITY') return '股票'
  if (ac === 'GOLD') return '黄金'
  if (ac === 'BOND') return '债券'
  return ac
}

function bucketPercent(b: CashBucketItem): number {
  if (b.target_cents <= 0) return 0
  return Math.min(100, Math.round((b.current_cents * 100) / b.target_cents))
}

function formatSignedCents(cents: number): string {
  const sign = cents > 0 ? '+' : cents < 0 ? '-' : ''
  return `${sign}¥${formatCents(Math.abs(cents))}`
}

function renderChart(): void {
  if (!chartEl.value || !overview.value) return
  if (!chartInstance) {
    chartInstance = echarts.init(chartEl.value)
    chartInstance.getZr().on('click', (params) => {
      if (!params.target) {
        chartInstance?.dispatchAction({ type: 'hideTip' })
      }
    })
  }
  const rows = overview.value.l2_metrics
  chartInstance.setOption({
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    legend: { data: ['当前占比(%)', '目标占比(%)'], top: 0, textStyle: { fontSize: 11 } },
    grid: { left: 112, right: 20, top: 34, bottom: 24 },
    xAxis: { type: 'value', axisLabel: { formatter: '{value}%', fontSize: 10 } },
    yAxis: {
      type: 'category',
      data: rows.map((r) => r.name),
      inverse: true,
      axisLabel: { fontSize: 11 },
    },
    series: [
      {
        name: '当前占比(%)',
        type: 'bar',
        data: rows.map((r) => ({
          value: Number((r.current_weight_bp / 100).toFixed(2)),
          itemStyle: {
            color:
              Math.abs(r.deviation_bp) >= 500
                ? '#ee0a24'
                : Math.abs(r.deviation_bp) >= 300
                  ? '#ff976a'
                  : '#1989fa',
          },
        })),
      },
      {
        name: '目标占比(%)',
        type: 'bar',
        itemStyle: { color: '#dcdee0' },
        data: rows.map((r) => Number((r.target_weight_bp / 100).toFixed(2))),
      },
    ],
  })
}

function handleOutsideTap(evt: Event): void {
  const target = evt.target as Node | null
  if (target && chartEl.value && !chartEl.value.contains(target)) {
    chartInstance?.dispatchAction({ type: 'hideTip' })
  }
}

async function loadAll(): Promise<void> {
  loading.value = true
  try {
    const [ov, dca] = await Promise.all([fetchInvestOverview(), listDcaSchedules()])
    overview.value = ov
    dcaSchedules.value = dca
    if (ov.funds.length > 0) {
      if (dcaFundId.value === null) dcaFundId.value = ov.funds[0].id
      if (ruleFundId.value === null) ruleFundId.value = ov.funds[0].id
    }
    if (ov.l2_metrics.length > 0 && newFundGroupId.value === null) {
      newFundGroupId.value = ov.l2_metrics[0].group_id
    }
    const map: Record<number, string> = {}
    const costMap: Record<number, string> = {}
    for (const f of ov.funds) {
      map[f.id] = (f.confirmed_shares_1e2 / 100).toFixed(2)
      costMap[f.id] = ''
    }
    manualSharesMap.value = map
    manualCostMap.value = costMap
    void notifyStrategyAlerts(ov.strategy_rules)
    void loadMilestones()
    await nextTick()
    renderChart()
  } catch (err) {
    showFailToast(err instanceof Error ? err.message : '加载资产数据失败')
  } finally {
    loading.value = false
  }
}

async function handleSyncNav(): Promise<void> {
  syncing.value = true
  try {
    const res = await syncInvestNav()
    showSuccessToast(
      `已同步 ${res.synced_count} 只净值，结算买 ${res.settled_buy_count} / 卖 ${res.settled_sell_count}`,
    )
    await loadAll()
  } catch {
    showFailToast('净值同步失败')
  } finally {
    syncing.value = false
  }
}

async function handleEvaluate(): Promise<void> {
  const yuan = Number(evalAmountYuan.value || '0')
  if (!Number.isFinite(yuan) || yuan < 0) {
    showFailToast('请输入有效金额')
    return
  }
  evaluating.value = true
  try {
    evalPlan.value = await evaluateRebalance(Math.round(yuan * 100))
    showEvalSheet.value = false
    showSuccessToast('试算完成')
  } catch {
    showFailToast('试算失败')
  } finally {
    evaluating.value = false
  }
}

async function handleMarkOrdered(inst: {
  action: 'BUY' | 'SELL'
  fund_id: number
  amount_cents: number
}): Promise<void> {
  try {
    await createManualTrade({
      action: inst.action,
      fund_id: inst.fund_id,
      amount_cents: inst.amount_cents,
      source: 'REBALANCE',
    })
    showSuccessToast('已记入在途单，防止 T+N 重复下单')
    evalPlan.value = null
    await loadAll()
  } catch {
    showFailToast('记录在途单失败')
  }
}

async function handleScreenshotChange(evt: Event): Promise<void> {
  const input = evt.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  reconciling.value = true
  try {
    const res = await reconcileScreenshot(file)
    reconcileDiffs.value = res.diffs
    for (const d of res.diffs) {
      if (d.fund_id !== null) {
        manualSharesMap.value[d.fund_id] = (d.actual_shares_1e2 / 100).toFixed(2)
      }
    }
    showSuccessToast('截图识别完成，请核对份额后提交')
  } catch (err) {
    showFailToast(err instanceof Error ? err.message : '截图识别失败，可直接手动输入份额')
  } finally {
    reconciling.value = false
    input.value = ''
  }
}

async function handleCommitReconcile(): Promise<void> {
  if (!overview.value) return
  const items: { fund_id: number; actual_shares_1e2: number; actual_cost_cents?: number | null }[] = []
  for (const f of overview.value.funds) {
    const val = Number(manualSharesMap.value[f.id] ?? '')
    if (!Number.isFinite(val) || val < 0) {
      showFailToast(`${f.fund_name} 份额无效`)
      return
    }
    const costText = (manualCostMap.value[f.id] ?? '').trim()
    let actualCostCents: number | null = null
    if (costText !== '') {
      const costVal = Number(costText)
      if (!Number.isFinite(costVal) || costVal < 0) {
        showFailToast(`${f.fund_name} 持仓成本无效`)
        return
      }
      actualCostCents = Math.round(costVal * 100)
    }
    items.push({
      fund_id: f.id,
      actual_shares_1e2: Math.round(val * 100),
      actual_cost_cents: actualCostCents,
    })
  }
  try {
    const res = await commitReconcile(items)
    showSuccessToast(`校准完成，已调整 ${res.adjusted_count} 只基金`)
    showReconcileSheet.value = false
    reconcileDiffs.value = []
    await loadAll()
  } catch {
    showFailToast('校准提交失败')
  }
}

async function handleCreateBucket(): Promise<void> {
  if (!bucketName.value.trim()) {
    showFailToast('请输入专款名称')
    return
  }
  try {
    await createCashBucket({
      name: bucketName.value.trim(),
      bucket_type: bucketType.value,
      current_cents: Math.round(Number(bucketCurrentYuan.value || '0') * 100),
      target_cents: Math.round(Number(bucketTargetYuan.value || '0') * 100),
      liquidity_note: bucketNote.value.trim(),
    })
    bucketName.value = ''
    bucketCurrentYuan.value = ''
    bucketTargetYuan.value = ''
    bucketNote.value = ''
    showBucketSheet.value = false
    await loadAll()
  } catch {
    showFailToast('新增现金池失败')
  }
}

function openBucketEdit(b: CashBucketItem): void {
  editingBucket.value = b
  editingBucketYuan.value = (b.current_cents / 100).toFixed(2)
  showBucketEditSheet.value = true
}

async function handleUpdateBucketBalance(): Promise<void> {
  if (!editingBucket.value) return
  const val = Number(editingBucketYuan.value)
  if (!Number.isFinite(val) || val < 0) {
    showFailToast('请输入有效金额')
    return
  }
  try {
    await updateCashBucket(editingBucket.value.id, {
      current_cents: Math.round(val * 100),
    })
    showBucketEditSheet.value = false
    await loadAll()
  } catch {
    showFailToast('更新余额失败')
  }
}

async function handleDeleteBucket(id: number): Promise<void> {
  await deleteCashBucket(id)
  await loadAll()
}

async function loadMilestones(): Promise<void> {
  const yuan = Number(milestoneMonthlyYuan.value || '2000')
  const monthlyCents = Number.isFinite(yuan) && yuan >= 0 ? Math.round(yuan * 100) : 200000
  try {
    milestoneData.value = await simulateMilestones({
      annual_return_bp: milestoneReturnBp.value,
      monthly_contribution_cents: monthlyCents,
    })
  } catch {
    // non-fatal
  }
}

async function handleRunSuggest(presetYuan?: string): Promise<void> {
  if (presetYuan !== undefined) {
    suggestMonthlyYuan.value = presetYuan
  }
  const yuan = Number(suggestMonthlyYuan.value)
  if (!Number.isFinite(yuan) || yuan < 100) {
    showFailToast('月定投总额至少 100 元')
    return
  }
  try {
    suggestData.value = await suggestDcaSchedules(Math.round(yuan * 100))
  } catch {
    showFailToast('测算档位失败')
  }
}

async function handleCreateDca(): Promise<void> {
  if (dcaFundId.value === null) {
    showFailToast('请选择定投基金')
    return
  }
  const days =
    dcaFrequency.value === 'MONTHLY_DAYS'
      ? dcaDaysText.value
          .split(',')
          .map((s) => Number(s.trim()))
          .filter((n) => Number.isInteger(n) && n >= 1 && n <= 31)
      : []
  if (dcaFrequency.value === 'MONTHLY_DAYS' && days.length === 0) {
    showFailToast('请输入有效每月扣款日（1-31）')
    return
  }
  if (dcaFrequency.value === 'BIWEEKLY' && !/^\d{4}-\d{2}-\d{2}$/.test(dcaAnchorDate.value.trim())) {
    showFailToast('双周定投请填写起始日期 YYYY-MM-DD')
    return
  }
  try {
    await createDcaSchedule({
      fund_id: dcaFundId.value,
      amount_cents: Math.round(Number(dcaAmountYuan.value || '10') * 100),
      frequency: dcaFrequency.value,
      anchor_date: dcaFrequency.value === 'BIWEEKLY' ? dcaAnchorDate.value.trim() : null,
      schedule_days: days,
      match_keyword: dcaKeyword.value.trim(),
    })
    showDcaSheet.value = false
    await loadAll()
  } catch {
    showFailToast('新增定投计划失败')
  }
}

async function handleDeleteDca(id: number): Promise<void> {
  await deleteDcaSchedule(id)
  await loadAll()
}

async function handleToggleFundStatus(f: InvestFundItem): Promise<void> {
  const nextStatus = f.status === 'ACTIVE' ? 'LEGACY_HOLD' : 'ACTIVE'
  try {
    await updateFund(f.id, { status: nextStatus })
    showSuccessToast(`已切换为 ${nextStatus === 'ACTIVE' ? '主仓参与' : '遗留隔离'}`)
    await loadAll()
  } catch {
    showFailToast('切换基金状态失败')
  }
}

function openFundLimitEdit(f: InvestFundItem): void {
  editingFund.value = f
  editingFundLimitYuan.value =
    f.daily_purchase_limit_cents !== null ? (f.daily_purchase_limit_cents / 100).toFixed(0) : ''
  showFundLimitSheet.value = true
}

async function handleSaveFundLimit(): Promise<void> {
  if (!editingFund.value) return
  const raw = editingFundLimitYuan.value.trim()
  const limitCents = raw === '' ? null : Math.round(Number(raw) * 100)
  if (limitCents !== null && (!Number.isFinite(limitCents) || limitCents < 100)) {
    showFailToast('限购额需 >= 1 元，或留空表示不限购')
    return
  }
  try {
    await updateFund(editingFund.value.id, { daily_purchase_limit_cents: limitCents })
    showFundLimitSheet.value = false
    await loadAll()
  } catch {
    showFailToast('更新限购额失败')
  }
}

async function handleCreateFund(): Promise<void> {
  if (newFundGroupId.value === null) return
  const code = newFundCode.value.trim()
  const name = newFundName.value.trim()
  if (code.length < 4 || !name) {
    showFailToast('请填写正确的基金代码与名称')
    return
  }
  const rawLimit = newFundLimitYuan.value.trim()
  const limitCents = rawLimit ? Math.round(Number(rawLimit) * 100) : null
  try {
    await createFund({
      group_id: newFundGroupId.value,
      fund_code: code,
      fund_name: name,
      daily_purchase_limit_cents: limitCents,
    })
    newFundCode.value = ''
    newFundName.value = ''
    newFundLimitYuan.value = ''
    showAddFundSheet.value = false
    showSuccessToast('已添加基金并尝试拉取净值')
    await loadAll()
  } catch {
    showFailToast('新增基金失败')
  }
}

async function handleCreateRule(): Promise<void> {
  if (ruleFundId.value === null) {
    showFailToast('请选择基金')
    return
  }
  const pct = Number(ruleTriggerPct.value)
  const valNum = Number(ruleActionVal.value)
  if (!Number.isFinite(pct) || pct <= 0 || !Number.isFinite(valNum) || valNum <= 0) {
    showFailToast('请输入大于 0 的阈值和动作数值')
    return
  }
  const actionValue =
    ruleActionMode.value === 'PERCENT' ? Math.round(valNum) : Math.round(valNum * 100)
  try {
    await createStrategyRule({
      fund_id: ruleFundId.value,
      rule_type: ruleType.value,
      trigger_return_bp: Math.round(pct * 100),
      action_mode: ruleActionMode.value,
      action_value: actionValue,
      note: ruleNote.value.trim(),
    })
    ruleNote.value = ''
    showRuleSheet.value = false
    showSuccessToast('已新增策略规则')
    await loadAll()
  } catch {
    showFailToast('新增规则失败')
  }
}

async function handleDeleteRule(id: number): Promise<void> {
  await deleteStrategyRule(id)
  await loadAll()
}

onMounted(() => {
  void loadAll()
})

onBeforeUnmount(() => {
  chartInstance?.dispose()
  chartInstance = null
})
</script>

<template>
  <div class="invest-page" @click="handleOutsideTap">
    <van-nav-bar title="资产配置与再平衡">
      <template #right>
        <van-button size="mini" type="primary" :loading="syncing" @click="handleSyncNav">
          同步净值
        </van-button>
      </template>
    </van-nav-bar>

    <div v-if="overview" class="invest-content">
      <!-- 1. 状态灯与一句结论卡 -->
      <div class="card hero-card">
        <div class="hero-top">
          <div>
            <div class="muted">投资主仓总市值</div>
            <div class="aum-value">¥{{ formatCents(overview.total_active_aum_cents) }}</div>
            <div class="small">
              累计成本 ¥{{ formatCents(overview.total_cost_cents) }} · 浮盈
              <span
                :class="
                  overview.total_unrealized_pnl_cents >= 0 ? 'pnl-up' : 'pnl-down'
                "
              >
                {{ formatSignedCents(overview.total_unrealized_pnl_cents) }}
              </span>
            </div>
            <div v-if="overview.legacy_ignored_aum_cents > 0" class="muted small">
              已隔离遗留小仓：¥{{ formatCents(overview.legacy_ignored_aum_cents) }}
            </div>
          </div>
          <van-tag :type="statusBadge.type" size="medium">{{ statusBadge.text }}</van-tag>
        </div>

        <p v-if="activePlan" class="summary-text">{{ activePlan.summary }}</p>

        <div
          v-if="activePlan && activePlan.park_cash_cents > 0"
          class="park-banner small"
        >
          货币过渡资金（PARK_CASH）：<strong>¥{{ formatCents(activePlan.park_cash_cents) }}</strong>
        </div>

        <div v-if="activePlan && activePlan.notes.length > 0" class="notes-list">
          <div v-for="(n, idx) in activePlan.notes" :key="idx" class="note-item small">
            {{ n }}
          </div>
        </div>

        <div class="action-row">
          <van-button size="small" type="primary" plain @click="showEvalSheet = true">
            自定义试算
          </van-button>
          <van-button size="small" plain @click="showReconcileSheet = true">
            截图/手动校准
          </van-button>
          <van-button v-if="evalPlan" size="small" plain @click="evalPlan = null">
            重置试算
          </van-button>
        </div>

        <div v-if="activePlan && activePlan.instructions.length > 0" class="instructions-box">
          <div
            v-for="(inst, idx) in activePlan.instructions"
            :key="idx"
            class="inst-item"
          >
            <div class="inst-main">
              <van-tag :type="inst.action === 'BUY' ? 'primary' : 'warning'">
                {{ inst.action === 'BUY' ? '买入' : '卖出' }}
              </van-tag>
              <span class="inst-name">{{ inst.fund_name }} ({{ inst.fund_code }})</span>
              <span class="inst-amt">¥{{ formatCents(inst.amount_cents) }}</span>
            </div>
            <div class="muted small">{{ inst.execution_note }}</div>
            <van-button size="mini" plain type="success" @click="handleMarkOrdered(inst)">
              我已下单
            </van-button>
          </div>
        </div>

        <!-- 执行前 vs 模拟执行后对照表 -->
        <div
          v-if="activePlan && activePlan.instructions.length > 0 && activePlan.comparison_rows.length > 0"
          class="comp-table"
        >
          <div class="comp-header small muted">
            <span>分组</span>
            <span>变动额</span>
            <span>占比变化 (目标)</span>
          </div>
          <div v-for="row in activePlan.comparison_rows" :key="row.group_id" class="comp-row small">
            <span>{{ row.name }}</span>
            <span>
              {{ row.delta_cents >= 0 ? '+' : '' }}¥{{ formatCents(row.delta_cents) }}
            </span>
            <span>
              {{ formatBp(row.before_weight_bp) }} → {{ formatBp(row.after_weight_bp) }}
              <span class="muted">({{ formatBp(row.target_weight_bp) }})</span>
            </span>
          </div>
        </div>
      </div>

      <!-- 2. L1 汇总 & ECharts L2 权重偏离图 -->
      <div class="card">
        <div class="section-title">资产分布与偏离</div>
        <div class="l1-row">
          <div v-for="l1 in overview.l1_metrics" :key="l1.asset_class" class="l1-chip">
            <span>{{ l1Label(l1.asset_class) }}</span>
            <strong>{{ formatBp(l1.current_weight_bp) }}</strong>
            <span class="muted small">目标 {{ formatBp(l1.target_weight_bp) }}</span>
          </div>
        </div>
        <div ref="chartEl" class="chart-box" />

        <van-collapse v-model="activeCollapse">
          <van-collapse-item
            :title="`底层 AI 穿透敞口 ${formatBp(overview.ai_penetration_bp)} · 基金明细`"
            name="funds"
          >
            <div class="mb-8">
              <van-button size="mini" type="primary" plain @click="showAddFundSheet = true">
                + 新增基金（自动同步净值算浮亏）
              </van-button>
            </div>
            <div v-for="f in overview.funds" :key="f.id" class="fund-row">
              <div class="fund-info">
                <div class="fund-title">
                  {{ f.fund_name }} ({{ f.fund_code }})
                  <van-tag v-if="f.status === 'LEGACY_HOLD'" type="default">遗留隔离</van-tag>
                  <van-tag v-if="!f.latest_nav_date" type="warning" plain>待同步净值</van-tag>
                </div>
                <div class="muted small">
                  有效 ¥{{ formatCents(f.effective_value_cents) }} · 成本
                  ¥{{ formatCents(f.cost_cents) }} · 浮盈
                  <span :class="f.unrealized_pnl_cents >= 0 ? 'pnl-up' : 'pnl-down'">
                    {{ formatSignedCents(f.unrealized_pnl_cents) }}
                    ({{ formatBp(f.unrealized_pnl_bp) }})
                  </span>
                </div>
                <div class="muted small">
                  免赎回可卖 ¥{{ formatCents(f.sellable_free_value_cents) }} · 在途买
                  ¥{{ formatCents(f.pending_buy_cents) }}
                  <span v-if="f.daily_purchase_limit_cents !== null">
                    · 日限购 ¥{{ formatCents(f.daily_purchase_limit_cents) }}
                  </span>
                </div>
              </div>
              <div class="fund-actions">
                <van-button size="mini" plain @click="openFundLimitEdit(f)">限购</van-button>
                <van-button size="mini" plain @click="handleToggleFundStatus(f)">
                  {{ f.status === 'ACTIVE' ? '隔离' : '启用' }}
                </van-button>
              </div>
            </div>
          </van-collapse-item>
        </van-collapse>
      </div>

      <!-- 3. 自定义止盈 / 加仓策略规则 -->
      <div class="card">
        <div class="section-header">
          <span class="section-title">自定义买卖 / 止盈加仓策略</span>
          <van-button size="mini" plain type="primary" @click="showRuleSheet = true">
            + 新增规则
          </van-button>
        </div>
        <div v-if="overview.strategy_rules.length === 0" class="muted small">
          暂无策略规则（可设置“涨超 +X% 卖出 Y%”或“跌超 -X% 加仓 Y 元”）
        </div>
        <div v-for="r in overview.strategy_rules" :key="r.id" class="bucket-row">
          <div class="fund-info">
            <div class="bucket-name">
              <span>{{ r.fund_name }} ({{ r.fund_code }})</span>
              <van-tag :type="r.triggered ? 'danger' : 'default'">
                {{ r.triggered ? '已触发' : r.rule_type === 'TAKE_PROFIT' ? '止盈' : '逢低加仓' }}
              </van-tag>
            </div>
            <div class="muted small">
              {{
                r.rule_type === 'TAKE_PROFIT'
                  ? `涨超 +${formatBp(r.trigger_return_bp)} 卖出`
                  : `跌超 -${formatBp(r.trigger_return_bp)} 加仓`
              }}
              {{ r.action_mode === 'PERCENT' ? `${r.action_value}%` : `¥${formatCents(r.action_value)}` }}
              · {{ r.trigger_message }}
            </div>
          </div>
          <van-button size="mini" plain type="danger" @click="handleDeleteRule(r.id)">
            删除
          </van-button>
        </div>
      </div>

      <!-- 4. 阶段里程碑复利推演卡 -->
      <div class="card">
        <div class="section-header">
          <span class="section-title">阶段里程碑推演</span>
          <div class="fund-actions">
            <van-button
              size="mini"
              :type="milestoneReturnBp === 720 ? 'primary' : 'default'"
              plain
              @click="milestoneReturnBp = 720; loadMilestones()"
            >
              名义 7.2%
            </van-button>
            <van-button
              size="mini"
              :type="milestoneReturnBp === 500 ? 'primary' : 'default'"
              plain
              @click="milestoneReturnBp = 500; loadMilestones()"
            >
              实际 5.0%
            </van-button>
          </div>
        </div>
        <div class="milestone-input-row">
          <span class="small muted">月均投入(元)</span>
          <input
            v-model="milestoneMonthlyYuan"
            type="number"
            class="mini-input"
            @change="loadMilestones()"
          />
          <van-button size="mini" plain type="primary" @click="loadMilestones()">刷新推演</van-button>
        </div>
        <div v-if="milestoneData" class="milestone-list">
          <div v-for="m in milestoneData.items" :key="m.target_cents" class="bucket-block">
            <div class="bucket-row">
              <strong class="small">{{ (m.target_cents / 1000000).toFixed(0) }} 万目标</strong>
              <span class="small muted">
                <template v-if="m.reached">已达成</template>
                <template v-else-if="m.estimated_year_month">
                  预计 {{ m.estimated_year_month }}（{{ (m.months_needed! / 12).toFixed(1) }}年）
                </template>
                <template v-else>超50年未达标</template>
              </span>
            </div>
            <van-progress :percentage="Math.round(m.progress_bp / 100)" stroke-width="6" />
            <div class="small muted">
              本金 ¥{{ formatCents(m.principal_cents) }} · 复利收益 ¥{{ formatCents(m.compound_gain_cents) }}
            </div>
          </div>
        </div>
      </div>

      <!-- 5. 独立现金隔离池 & 定投计划 -->
      <div class="card">
        <div class="section-header">
          <span class="section-title">独立现金隔离池（不计入投资仓）</span>
          <van-button size="mini" plain type="primary" @click="showBucketSheet = true">
            + 新增
          </van-button>
        </div>
        <div v-if="emergencyBucketReached" class="park-banner small mb-8">
          安全备用金池已达标，建议评估上调月定投档位。
        </div>
        <div v-if="overview.cash_buckets.length === 0" class="muted small">
          暂无隔离现金池
        </div>
        <div v-for="b in overview.cash_buckets" :key="b.id" class="bucket-block">
          <div class="bucket-row">
            <div>
              <div class="bucket-name">
                {{ b.name }}
                <van-tag plain type="primary">
                  {{ b.bucket_type === 'EMERGENCY_RESERVE' ? '备用金' : '专款' }}
                </van-tag>
              </div>
              <div class="muted small">
                ¥{{ formatCents(b.current_cents) }} / 目标 ¥{{ formatCents(b.target_cents) }}
              </div>
            </div>
            <div class="fund-actions">
              <van-button size="mini" plain type="primary" @click="openBucketEdit(b)">
                更新余额
              </van-button>
              <van-button size="mini" plain type="danger" @click="handleDeleteBucket(b.id)">
                删除
              </van-button>
            </div>
          </div>
          <van-progress
            v-if="b.target_cents > 0"
            :percentage="bucketPercent(b)"
            stroke-width="6"
          />
        </div>
      </div>

      <div class="card">
        <div class="section-header">
          <span class="section-title">定投计划</span>
          <div class="fund-actions">
            <van-button
              size="mini"
              plain
              @click="showSuggestSheet = true; handleRunSuggest()"
            >
              档位换算
            </van-button>
            <van-button size="mini" plain type="primary" @click="showDcaSheet = true">
              + 新增
            </van-button>
          </div>
        </div>
        <div v-if="dcaSchedules.length === 0" class="muted small">暂无定投计划</div>
        <div v-for="d in dcaSchedules" :key="d.id" class="bucket-row">
          <div class="small">
            {{
              fundById[d.fund_id]
                ? `${fundById[d.fund_id].fund_name} (${fundById[d.fund_id].fund_code})`
                : `基金#${d.fund_id}`
            }}
            · ¥{{ formatCents(d.amount_cents) }} ·
            {{
              d.frequency === 'TRADING_DAILY'
                ? '每交易日'
                : d.frequency === 'BIWEEKLY'
                  ? `每两周 (${d.anchor_date ?? ''})`
                  : `每月 ${d.schedule_days.join(',')} 号`
            }}
          </div>
          <van-button size="mini" plain type="danger" @click="handleDeleteDca(d.id)">
            删除
          </van-button>
        </div>
      </div>
    </div>

    <van-loading v-else-if="loading" class="center-loading" vertical>加载中...</van-loading>

    <!-- 自定义买入试算弹窗 -->
    <van-dialog
      v-model:show="showEvalSheet"
      title="自定义买入试算"
      show-cancel-button
      @confirm="handleEvaluate"
    >
      <van-field v-model="evalAmountYuan" type="number" label="投入金额(元)" placeholder="例如 2000" />
    </van-dialog>

    <!-- 截图/手动校准弹窗 -->
    <van-dialog
      v-model:show="showReconcileSheet"
      title="招行持仓校准"
      show-cancel-button
      confirm-button-text="提交校准"
      @confirm="handleCommitReconcile"
    >
      <div class="dialog-pad">
        <input type="file" accept="image/*" @change="handleScreenshotChange" />
        <div v-if="reconciling" class="muted small">正在识别截图...</div>
        <div v-if="overview" class="reconcile-list">
          <div v-for="f in overview.funds" :key="f.id" class="reconcile-item">
            <div class="small">
              <strong>{{ f.fund_name }}</strong> ({{ f.fund_code }}) · 账面
              {{ (f.confirmed_shares_1e2 / 100).toFixed(2) }} 份
              <span v-if="diffByFundId[f.id]" class="diff-tag">
                · 识别差异
                {{ diffByFundId[f.id].diff_shares_1e2 >= 0 ? '+' : '' }}
                {{ (diffByFundId[f.id].diff_shares_1e2 / 100).toFixed(2) }} 份
              </span>
            </div>
            <van-field
              v-model="manualSharesMap[f.id]"
              type="number"
              label="实际份额"
              placeholder="0.00"
            />
            <van-field
              v-model="manualCostMap[f.id]"
              type="number"
              label="新增成本(元)"
              placeholder="留空按最新净值自动估算"
            />
          </div>
        </div>
      </div>
    </van-dialog>

    <!-- 新增现金池弹窗 -->
    <van-dialog
      v-model:show="showBucketSheet"
      title="新增独立现金池"
      show-cancel-button
      @confirm="handleCreateBucket"
    >
      <div class="dialog-pad">
        <van-radio-group v-model="bucketType" direction="horizontal" class="mb-8">
          <van-radio name="SHORT_TERM_BUDGET">短期专款</van-radio>
          <van-radio name="EMERGENCY_RESERVE">安全备用金</van-radio>
        </van-radio-group>
        <van-field v-model="bucketName" label="名称" placeholder="如：旅行专款" />
        <van-field v-model="bucketCurrentYuan" type="number" label="当前(元)" placeholder="0" />
        <van-field v-model="bucketTargetYuan" type="number" label="目标(元)" placeholder="5000" />
        <van-field v-model="bucketNote" label="备注" placeholder="可选" />
      </div>
    </van-dialog>

    <!-- 更新现金池余额弹窗 -->
    <van-dialog
      v-model:show="showBucketEditSheet"
      :title="`更新余额 · ${editingBucket?.name ?? ''}`"
      show-cancel-button
      @confirm="handleUpdateBucketBalance"
    >
      <van-field v-model="editingBucketYuan" type="number" label="当前(元)" />
    </van-dialog>

    <!-- 新增定投计划弹窗 -->
    <van-dialog
      v-model:show="showDcaSheet"
      title="新增定投计划"
      show-cancel-button
      @confirm="handleCreateDca"
    >
      <div class="dialog-pad">
        <div class="small muted mb-4">选择基金</div>
        <select v-model="dcaFundId" class="native-select mb-8">
          <option v-for="f in overview?.funds ?? []" :key="f.id" :value="f.id">
            {{ f.fund_name }} ({{ f.fund_code }})
          </option>
        </select>
        <van-radio-group v-model="dcaFrequency" direction="horizontal" class="mb-8">
          <van-radio name="TRADING_DAILY">每交易日</van-radio>
          <van-radio name="BIWEEKLY">每两周</van-radio>
          <van-radio name="MONTHLY_DAYS">每月指定日</van-radio>
        </van-radio-group>
        <van-field
          v-if="dcaFrequency === 'BIWEEKLY'"
          v-model="dcaAnchorDate"
          label="起始日期"
          placeholder="YYYY-MM-DD 如 2026-12-03"
        />
        <van-field
          v-if="dcaFrequency === 'MONTHLY_DAYS'"
          v-model="dcaDaysText"
          label="扣款日"
          placeholder="如 19"
        />
        <van-field v-model="dcaAmountYuan" type="number" label="每期(元)" />
        <van-field v-model="dcaKeyword" label="匹配词" placeholder="如：标普500" />
      </div>
    </van-dialog>

    <!-- 新增基金弹窗 -->
    <van-dialog
      v-model:show="showAddFundSheet"
      title="新增基金（自动算浮亏）"
      show-cancel-button
      @confirm="handleCreateFund"
    >
      <div class="dialog-pad">
        <div class="small muted mb-4">所属配置分组</div>
        <select v-model="newFundGroupId" class="native-select mb-8">
          <option v-for="g in overview?.l2_metrics ?? []" :key="g.group_id" :value="g.group_id">
            {{ g.name }}
          </option>
        </select>
        <van-field v-model="newFundCode" label="基金代码" placeholder="如 110011" />
        <van-field v-model="newFundName" label="基金名称" placeholder="如 易方达中小盘" />
        <van-field v-model="newFundLimitYuan" type="number" label="日限购(元)" placeholder="留空不限" />
      </div>
    </van-dialog>

    <!-- 新增止盈/加仓策略规则弹窗 -->
    <van-dialog
      v-model:show="showRuleSheet"
      title="新增自定义策略规则"
      show-cancel-button
      @confirm="handleCreateRule"
    >
      <div class="dialog-pad">
        <div class="small muted mb-4">选择基金</div>
        <select v-model="ruleFundId" class="native-select mb-8">
          <option v-for="f in overview?.funds ?? []" :key="f.id" :value="f.id">
            {{ f.fund_name }} ({{ f.fund_code }})
          </option>
        </select>
        <van-radio-group v-model="ruleType" direction="horizontal" class="mb-8">
          <van-radio name="TAKE_PROFIT">涨超止盈</van-radio>
          <van-radio name="BUY_DIP">跌超加仓</van-radio>
        </van-radio-group>
        <van-field v-model="ruleTriggerPct" type="number" label="触发幅度(%)" placeholder="如 15" />
        <van-radio-group v-model="ruleActionMode" direction="horizontal" class="mb-8">
          <van-radio name="PERCENT">按仓位比例(%)</van-radio>
          <van-radio name="FIXED_CENTS">固定金额(元)</van-radio>
        </van-radio-group>
        <van-field
          v-model="ruleActionVal"
          type="number"
          :label="ruleActionMode === 'PERCENT' ? '比例(%)' : '金额(元)'"
        />
        <van-field v-model="ruleNote" label="备注" placeholder="可选" />
      </div>
    </van-dialog>

    <!-- 修改基金单日限购额弹窗 -->
    <van-dialog
      v-model:show="showFundLimitSheet"
      :title="`单日限购 · ${editingFund?.fund_name ?? ''}`"
      show-cancel-button
      @confirm="handleSaveFundLimit"
    >
      <van-field
        v-model="editingFundLimitYuan"
        type="number"
        label="限购(元)"
        placeholder="留空表示不限购"
      />
    </van-dialog>

    <!-- 定投档位一键换算弹窗 -->
    <van-dialog
      v-model:show="showSuggestSheet"
      title="月定投档位一键换算"
      confirm-button-text="关闭"
    >
      <div class="dialog-pad">
        <div class="fund-actions mb-8">
          <van-button size="mini" plain @click="handleRunSuggest('1000')">1000元</van-button>
          <van-button size="mini" plain @click="handleRunSuggest('2000')">2000元</van-button>
          <van-button size="mini" plain @click="handleRunSuggest('3000')">3000元</van-button>
          <van-button size="mini" plain @click="handleRunSuggest('5800')">5800元</van-button>
        </div>
        <div class="milestone-input-row mb-8">
          <span class="small muted">目标月投(元)</span>
          <input v-model="suggestMonthlyYuan" type="number" class="mini-input" />
          <van-button size="mini" type="primary" plain @click="handleRunSuggest()">换算</van-button>
        </div>
        <div v-if="suggestData" class="reconcile-list">
          <div v-for="(w, idx) in suggestData.warnings" :key="idx" class="note-item small mb-8">
            {{ w }}
          </div>
          <div v-for="item in suggestData.items" :key="item.fund_id" class="reconcile-item small">
            <div>
              <strong>{{ item.fund_name }}</strong> ({{ item.fund_code }})
            </div>
            <div class="muted">
              每次 ¥{{ formatCents(item.suggested_amount_cents) }} · {{ item.note }}
            </div>
          </div>
        </div>
      </div>
    </van-dialog>
  </div>
</template>

<style scoped>
.invest-page {
  padding-bottom: 72px;
  background: #f7f8fa;
  min-height: 100vh;
}
.invest-content {
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.card {
  background: #fff;
  border-radius: 12px;
  padding: 14px;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.04);
}
.hero-top,
.section-header,
.bucket-row,
.fund-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.aum-value {
  font-size: 24px;
  font-weight: 700;
  margin: 4px 0;
}
.pnl-up {
  color: #ee0a24;
  font-weight: 600;
}
.pnl-down {
  color: #07c160;
  font-weight: 600;
}
.summary-text {
  font-size: 13px;
  color: #323233;
  margin: 10px 0;
}
.park-banner {
  background: #ecf5ff;
  color: #1989fa;
  padding: 6px 10px;
  border-radius: 6px;
  margin-bottom: 8px;
}
.notes-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 8px;
}
.note-item {
  background: #fff7e6;
  color: #ed6a0c;
  padding: 6px 10px;
  border-radius: 6px;
}
.action-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.instructions-box {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.inst-item {
  background: #f7f8fa;
  padding: 8px 10px;
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.inst-main {
  display: flex;
  align-items: center;
  gap: 6px;
}
.inst-name {
  flex: 1;
  font-size: 13px;
  font-weight: 500;
}
.inst-amt {
  font-weight: 600;
}
.comp-table {
  margin-top: 12px;
  border-top: 1px solid #f2f3f5;
  padding-top: 8px;
}
.comp-header,
.comp-row {
  display: grid;
  grid-template-columns: 1fr 1fr 1.4fr;
  padding: 4px 0;
  gap: 4px;
}
.section-title {
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 8px;
}
.l1-row {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
  margin-bottom: 8px;
}
.l1-chip {
  background: #f7f8fa;
  border-radius: 8px;
  padding: 8px;
  display: flex;
  flex-direction: column;
  align-items: center;
  font-size: 12px;
}
.chart-box {
  width: 100%;
  height: 260px;
}
.muted {
  color: #969799;
}
.small {
  font-size: 12px;
}
.fund-row,
.bucket-row {
  padding: 8px 0;
  border-top: 1px solid #f2f3f5;
}
.bucket-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-bottom: 6px;
}
.bucket-name {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 500;
}
.fund-info {
  flex: 1;
}
.fund-actions {
  display: flex;
  gap: 4px;
}
.fund-title {
  font-size: 13px;
  font-weight: 500;
}
.dialog-pad {
  padding: 12px;
}
.reconcile-list {
  max-height: 260px;
  overflow-y: auto;
  margin-top: 8px;
}
.reconcile-item {
  padding: 6px 0;
  border-top: 1px solid #f2f3f5;
}
.diff-tag {
  color: #ed6a0c;
  font-weight: 500;
}
.native-select {
  width: 100%;
  padding: 8px;
  border: 1px solid #ebedf0;
  border-radius: 6px;
  font-size: 13px;
  background: #fff;
}
.mb-4 {
  margin-bottom: 4px;
}
.mb-8 {
  margin-bottom: 8px;
}
.milestone-input-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.mini-input {
  width: 90px;
  padding: 4px 8px;
  border: 1px solid #ebedf0;
  border-radius: 6px;
  font-size: 12px;
}
.milestone-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.center-loading {
  margin-top: 48px;
}
</style>
