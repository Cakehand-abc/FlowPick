<script setup lang="ts">
import { showConfirmDialog, showFailToast, showSuccessToast } from 'vant'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  commitDcaImport,
  commitReconcile,
  createCashBucket,
  createDcaSchedule,
  createFund,
  createInvestGroup,
  createManualTrade,
  createStrategyRule,
  deleteCashBucket,
  deleteDcaSchedule,
  deleteFund,
  deleteStrategyRule,
  evaluateRebalance,
  fetchInvestOverview,
  formatBp,
  formatCents,
  importDcaScreenshot,
  listDcaSchedules,
  reconcileScreenshot,
  simulateMilestones,
  syncInvestNav,
  updateCashBucket,
  updateDcaSchedule,
  updateFund,
  type CashBucketItem,
  type DcaImportCommitItem,
  type DcaScheduleItem,
  type InvestFundItem,
  type InvestOverview,
  type L2Metric,
  type MilestoneSimulateResponse,
  type RebalancePlan,
  type ReconcileDiffItem,
} from '@/api/invest'
import { paymentBridge } from '@/native/paymentBridge'
import { notifyStrategyAlerts } from '@/utils/budgetAlerts'

const route = useRoute()
const router = useRouter()

const loading = ref(false)
const syncing = ref(false)
const activeTab = ref<'holdings' | 'plan'>('holdings')
const overview = ref<InvestOverview | null>(null)
const evalPlan = ref<RebalancePlan | null>(null)
const orderedInstructionKeys = ref<Record<string, boolean>>({})
const dcaSchedules = ref<DcaScheduleItem[]>([])

// New cash evaluator
const showEvalSheet = ref(false)
const evalAmountYuan = ref('')
const evaluating = ref(false)

// Screenshot / manual reconcile
const showReconcileSheet = ref(false)
const reconciling = ref(false)
const reconcileMode = ref<'amount' | 'shares'>('amount')
const reconcileDiffs = ref<ReconcileDiffItem[]>([])
const reconcileSummaryBanner = ref('')
const unmatchedReconcileNames = ref<string[]>([])
const manualSharesMap = ref<Record<number, string>>({})
const manualCostMap = ref<Record<number, string>>({})
const manualAmountMap = ref<Record<number, string>>({})
const manualProfitMap = ref<Record<number, string>>({})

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
const editingDcaId = ref<number | null>(null)
const dcaFundId = ref<number | null>(null)
const dcaAmountYuan = ref('10')
const dcaFrequency = ref<'TRADING_DAILY' | 'BIWEEKLY' | 'MONTHLY_DAYS'>('TRADING_DAILY')
const dcaAnchorDate = ref('2026-12-03')
const dcaDaysText = ref('19')
const dcaKeyword = ref('')

// Holdings filter toggle
const showHiddenEmptyFunds = ref(false)

// DCA screenshot import state
interface EditableDcaImportRow {
  selected: boolean
  fund_id: number
  fund_code: string | null
  fund_name: string
  auto_created: boolean
  amountYuan: string
  frequency: 'TRADING_DAILY' | 'BIWEEKLY' | 'MONTHLY_DAYS'
  anchorDate: string
  daysText: string
  matchKeyword: string
  existing_schedule_id: number | null
  raw_freq_text: string
}
const showDcaImportSheet = ref(false)
const dcaImporting = ref(false)
const dcaCommitting = ref(false)
const dcaImportRows = ref<EditableDcaImportRow[]>([])
const dcaImportUnmatched = ref<string[]>([])

// Milestones
const milestoneReturnPctInput = ref('7.2')
const milestoneMonthlyYuan = ref('2000')
const milestoneData = ref<MilestoneSimulateResponse | null>(null)

// Edit fund fees & daily limit modal
const showFundLimitSheet = ref(false)
const editingFund = ref<InvestFundItem | null>(null)
const editingFundBuyFeePct = ref('')
const editingFundAnnualFeePct = ref('')
const editingFundLimitYuan = ref('')

// Add new fund modal
const showAddFundSheet = ref(false)
const newFundGroupId = ref<number | null>(null)
const newFundCode = ref('')
const newFundName = ref('')
const newFundLimitYuan = ref('')
const showCustomGroupCreator = ref(false)
const customGroupName = ref('')
const customGroupAssetClass = ref<'EQUITY' | 'GOLD' | 'BOND'>('EQUITY')
const creatingGroup = ref(false)

// Custom buy/sell strategy rule modal
const showRuleSheet = ref(false)
const ruleFundId = ref<number | null>(null)
const ruleType = ref<'TAKE_PROFIT' | 'BUY_DIP'>('TAKE_PROFIT')
const ruleTriggerPct = ref('15')
const ruleActionMode = ref<'PERCENT' | 'FIXED_CENTS'>('PERCENT')
const ruleActionVal = ref('50')
const ruleNote = ref('')

// Fund row action sheet & scroll target
interface FundSheetAction {
  name: string
  color?: string
  key: 'limit' | 'dividend' | 'toggle' | 'dca' | 'delete'
}
const selectedFundForSheet = ref<InvestFundItem | null>(null)
const showFundActionSheet = ref(false)
const rulesCardRef = ref<HTMLElement | null>(null)

const activePlan = computed(() => evalPlan.value ?? overview.value?.default_plan ?? null)

const totalPendingCents = computed(() =>
  (overview.value?.funds ?? []).reduce(
    (acc, f) => acc + (f.pending_buy_cents ?? 0) + (f.pending_sell_cents ?? 0),
    0,
  ),
)

const dcaFundIdSet = computed(() => new Set(dcaSchedules.value.map((d) => d.fund_id)))

function isActiveHoldingOrDca(f: InvestFundItem): boolean {
  return (
    f.effective_value_cents > 0 ||
    f.confirmed_shares_1e2 > 0 ||
    f.pending_buy_cents > 0 ||
    f.pending_sell_cents > 0 ||
    dcaFundIdSet.value.has(f.id)
  )
}

const visibleHoldingFunds = computed(() =>
  (overview.value?.funds ?? []).filter(isActiveHoldingOrDca),
)

const hiddenEmptyFunds = computed(() =>
  (overview.value?.funds ?? []).filter((f) => !isActiveHoldingOrDca(f)),
)

const estimatedMonthlyDcaCents = computed(() =>
  dcaSchedules.value.reduce((acc, d) => {
    if (d.frequency === 'TRADING_DAILY') return acc + d.amount_cents * 21
    if (d.frequency === 'BIWEEKLY') return acc + d.amount_cents * 2
    return acc + d.amount_cents * Math.max(1, d.schedule_days.length)
  }, 0),
)

const hasTriggeredRules = computed(() =>
  (overview.value?.strategy_rules ?? []).some((r) => r.triggered),
)

const fundActionSheetActions = computed<FundSheetAction[]>(() => {
  const f = selectedFundForSheet.value
  if (!f) return []
  return [
    { name: '修改费率与限购', key: 'limit' },
    {
      name: f.dividend_mode === 'CASH' ? '分红方式：现金分红（点此改红利再投）' : '分红方式：红利再投（点此改现金分红）',
      key: 'dividend',
    },
    { name: f.status === 'ACTIVE' ? '切换为遗留隔离' : '恢复主仓参与', key: 'toggle' },
    { name: '为该基金新增定投', key: 'dca' },
    { name: '删除该基金', color: '#ee0a24', key: 'delete' },
  ]
})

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

const totalHoldingsCents = computed(() => {
  if (!overview.value) return 0
  return (overview.value.total_active_aum_cents ?? 0) + (overview.value.legacy_ignored_aum_cents ?? 0)
})

const totalHeldDailyPnlCents = computed(() => {
  if (!overview.value) return 0
  return (overview.value.funds ?? []).reduce((acc, f) => acc + (f.daily_pnl_cents ?? 0), 0)
})

const totalHeldUnrealizedPnlCents = computed(() => {
  if (!overview.value) return 0
  return (overview.value.funds ?? []).reduce((acc, f) => acc + (f.unrealized_pnl_cents ?? 0), 0)
})

const platformBreakdownText = computed(() => {
  const funds = overview.value?.funds ?? []
  const byAcc: Record<string, number> = {}
  for (const f of funds) {
    if (f.effective_value_cents <= 0) continue
    const label = (f.account_id || 'CMB').toUpperCase() === 'CMB' ? '招行' : f.account_id!
    byAcc[label] = (byAcc[label] ?? 0) + f.effective_value_cents
  }
  const entries = Object.entries(byAcc)
  if (entries.length <= 1) return ''
  return entries.map(([k, v]) => `${k} ¥${formatCents(v)}`).join(' · ')
})

const overallReturnPct = computed(() => {
  if (!overview.value) {
    return null
  }
  const funds = overview.value.funds ?? []
  const confirmedCost = funds.reduce(
    (acc, f) => acc + Math.max(0, (f.cost_cents ?? 0) - (f.pending_buy_cents ?? 0)),
    0,
  )
  if (confirmedCost <= 0) {
    return null
  }
  return ((totalHeldUnrealizedPnlCents.value * 100) / confirmedCost).toFixed(2)
})

const statusBadge = computed(() => {
  if (!overview.value) {
    return { text: '加载中', type: 'default' as const }
  }
  if (overview.value.recent_failed_dca_count > 0) {
    return {
      text: `近期有 ${overview.value.recent_failed_dca_count} 笔扣款失败`,
      type: 'danger' as const,
    }
  }
  const mode = activePlan.value?.mode ?? 'NO_OP'
  if (mode === 'NO_OP') return { text: '绿灯 · 无需操作', type: 'success' as const }
  if (mode === 'INCREMENTAL_REDIRECT') return { text: '橙灯 · 增量倾斜', type: 'warning' as const }
  return { text: '蓝灯 · 建议执行', type: 'primary' as const }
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

function pnlClass(cents: number): string {
  if (cents > 0) return 'pnl-up'
  if (cents < 0) return 'pnl-down'
  return 'pnl-flat'
}

function isMetricBreached(g: L2Metric): boolean {
  const up = g.upper_threshold_bp ?? 500
  const low = -Math.abs(g.lower_threshold_bp ?? -500)
  return g.deviation_bp >= up || (g.target_weight_bp > 0 && g.deviation_bp <= low)
}

function barColor(g: L2Metric): string {
  if (isMetricBreached(g)) return '#ee0a24'
  if (Math.abs(g.deviation_bp) >= 300) return '#ff976a'
  return '#1677ff'
}

function devTagClass(g: L2Metric): string {
  if (isMetricBreached(g)) return 'dev-tag--red'
  if (Math.abs(g.deviation_bp) >= 300) return 'dev-tag--orange'
  return 'dev-tag--muted'
}

function instructionKey(inst: { action: string; fund_id: number; amount_cents: number }): string {
  return `${inst.action}-${inst.fund_id}-${inst.amount_cents}`
}

function formatDcaFreqTitle(d: DcaScheduleItem): string {
  if (d.frequency === 'TRADING_DAILY') return '每天定投(元)'
  if (d.frequency === 'BIWEEKLY') return '每两周定投(元)'
  return `每月${d.schedule_days.join(',')}日定投(元)`
}

function openFundActions(f: InvestFundItem): void {
  selectedFundForSheet.value = f
  showFundActionSheet.value = true
}

function onSelectFundAction(action: FundSheetAction): void {
  const f = selectedFundForSheet.value
  if (!f) return
  if (action.key === 'limit') {
    openFundLimitEdit(f)
  } else if (action.key === 'toggle') {
    void handleToggleFundStatus(f)
  } else if (action.key === 'dividend') {
    const nextMode = f.dividend_mode === 'CASH' ? 'REINVEST' : 'CASH'
    void updateFund(f.id, { dividend_mode: nextMode }).then(() => {
      showSuccessToast(`已切换为 ${nextMode === 'CASH' ? '现金分红' : '红利再投'}`)
      return loadAll()
    })
  } else if (action.key === 'dca') {
    dcaFundId.value = f.id
    dcaKeyword.value = f.fund_name.slice(0, 6)
    showDcaSheet.value = true
  } else if (action.key === 'delete') {
    void handleDeleteFund(f)
  }
}

async function handleJumpToRules(): Promise<void> {
  activeTab.value = 'holdings'
  await nextTick()
  rulesCardRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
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
    const amountMap: Record<number, string> = {}
    const profitMap: Record<number, string> = {}
    for (const f of ov.funds) {
      map[f.id] = (f.confirmed_shares_1e2 / 100).toFixed(2)
      costMap[f.id] = ''
      amountMap[f.id] = (f.effective_value_cents / 100).toFixed(2)
      profitMap[f.id] =
        f.cost_cents > 0 ? (f.unrealized_pnl_cents / 100).toFixed(2) : ''
    }
    manualSharesMap.value = map
    manualCostMap.value = costMap
    manualAmountMap.value = amountMap
    manualProfitMap.value = profitMap
    void notifyStrategyAlerts(ov.strategy_rules)
    void loadMilestones()
  } catch (err) {
    showFailToast(err instanceof Error ? err.message : '加载资产数据失败')
  } finally {
    loading.value = false
  }
}

async function loadMilestones(): Promise<void> {
  const yuan = Number(milestoneMonthlyYuan.value || '2000')
  const monthlyCents = Number.isFinite(yuan) && yuan >= 0 ? Math.round(yuan * 100) : 200000
  const pct = Number(milestoneReturnPctInput.value)
  const bp = Number.isFinite(pct) && pct >= 0 && pct <= 50 ? Math.round(pct * 100) : 720
  try {
    milestoneData.value = await simulateMilestones({
      annual_return_bp: bp,
      monthly_contribution_cents: monthlyCents,
    })
  } catch {
    // non-fatal
  }
}

function applyMilestonePreset(pctText: string): void {
  milestoneReturnPctInput.value = pctText
  void loadMilestones()
}

function openNewDcaSheet(fund?: InvestFundItem): void {
  editingDcaId.value = null
  const target = fund ?? overview.value?.funds[0] ?? null
  if (target) {
    dcaFundId.value = target.id
    dcaKeyword.value = target.fund_name.slice(0, 6)
  }
  showDcaSheet.value = true
}

function openEditDcaSheet(d: DcaScheduleItem): void {
  editingDcaId.value = d.id
  dcaFundId.value = d.fund_id
  dcaAmountYuan.value = (d.amount_cents / 100).toFixed(2).replace(/\.00$/, '')
  dcaFrequency.value = d.frequency
  dcaAnchorDate.value = d.anchor_date ?? defaultTodayIso()
  dcaDaysText.value = d.schedule_days.length > 0 ? d.schedule_days.join(',') : '17'
  dcaKeyword.value = d.match_keyword ?? ''
  showDcaSheet.value = true
}

function defaultTodayIso(): string {
  const d = new Date()
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

async function handleDcaScreenshotChange(e: Event): Promise<void> {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  dcaImporting.value = true
  dcaImportUnmatched.value = []
  try {
    const res = await importDcaScreenshot(file)
    if (res.items.some((x) => x.auto_created)) {
      await loadAll()
    }
    const todayIso = defaultTodayIso()
    dcaImportRows.value = res.items
      .filter((x): x is typeof x & { fund_id: number } => x.fund_id !== null)
      .map((x) => ({
        selected: true,
        fund_id: x.fund_id,
        fund_code: x.fund_code,
        fund_name: x.fund_name,
        auto_created: x.auto_created,
        amountYuan: (x.amount_cents / 100).toFixed(2).replace(/\.00$/, ''),
        frequency: x.frequency,
        anchorDate: x.anchor_date ?? todayIso,
        daysText: x.schedule_days.length > 0 ? x.schedule_days.join(',') : '7',
        matchKeyword: x.match_keyword,
        existing_schedule_id: x.existing_schedule_id,
        raw_freq_text: x.raw_freq_text,
      }))
    dcaImportUnmatched.value = res.unmatched_names
    if (dcaImportRows.value.length === 0) {
      showFailToast('未在截图中识别到有效的定投计划')
    } else {
      showSuccessToast(`已识别 ${dcaImportRows.value.length} 个定投计划，请核对后写入`)
    }
  } catch (err: unknown) {
    const msg =
      (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail ??
      '定投截图识别失败，请重试'
    showFailToast(msg)
  } finally {
    dcaImporting.value = false
  }
}

async function handleCommitDcaImport(): Promise<void> {
  const chosen = dcaImportRows.value.filter((r) => r.selected)
  if (chosen.length === 0) {
    showFailToast('请至少勾选一条定投计划')
    return
  }
  const payload: DcaImportCommitItem[] = []
  for (const row of chosen) {
    const amtYuan = Number(row.amountYuan)
    if (!Number.isFinite(amtYuan) || amtYuan <= 0) {
      showFailToast(`请填写「${row.fund_name}」的有效定投金额`)
      return
    }
    const days =
      row.frequency === 'MONTHLY_DAYS'
        ? row.daysText
            .split(',')
            .map((s) => Number(s.trim()))
            .filter((n) => Number.isInteger(n) && n >= 1 && n <= 31)
        : []
    if (row.frequency === 'MONTHLY_DAYS' && days.length === 0) {
      showFailToast(`请填写「${row.fund_name}」的有效每月扣款日（1-31）`)
      return
    }
    if (row.frequency === 'BIWEEKLY' && !/^\d{4}-\d{2}-\d{2}$/.test(row.anchorDate.trim())) {
      showFailToast(`请填写「${row.fund_name}」的双周起始日期 YYYY-MM-DD`)
      return
    }
    payload.push({
      fund_id: row.fund_id,
      amount_cents: Math.round(amtYuan * 100),
      frequency: row.frequency,
      anchor_date: row.frequency === 'BIWEEKLY' ? row.anchorDate.trim() : null,
      schedule_days: days,
      match_keyword: row.matchKeyword.trim(),
    })
  }
  dcaCommitting.value = true
  try {
    const res = await commitDcaImport(payload)
    showDcaImportSheet.value = false
    dcaImportRows.value = []
    showSuccessToast(`导入完成：新增 ${res.created_count} 条，更新 ${res.updated_count} 条`)
    await loadAll()
  } catch {
    showFailToast('写入定投计划失败')
  } finally {
    dcaCommitting.value = false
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
    orderedInstructionKeys.value = {}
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
  const key = instructionKey(inst)
  if (orderedInstructionKeys.value[key]) return
  try {
    await createManualTrade({
      action: inst.action,
      fund_id: inst.fund_id,
      amount_cents: inst.amount_cents,
      source: 'REBALANCE',
    })
    orderedInstructionKeys.value[key] = true
    showSuccessToast('已记入在途单，可继续标记其余指令')
    await loadAll()
  } catch {
    showFailToast('记录在途单失败')
  }
}

function handleCloseEvalPlan(): void {
  evalPlan.value = null
  orderedInstructionKeys.value = {}
}

async function runReconcileFile(file: File): Promise<void> {
  reconciling.value = true
  reconcileSummaryBanner.value = ''
  unmatchedReconcileNames.value = []
  try {
    const res = await reconcileScreenshot(file)
    if (res.diffs.some((d) => d.auto_created)) {
      await loadAll()
    }
    reconcileDiffs.value = res.diffs
    const unmatched: string[] = []
    let matchedCount = 0
    let autoCreatedCount = 0
    for (const d of res.diffs) {
      if (d.fund_id !== null) {
        matchedCount += 1
        if (d.auto_created) {
          autoCreatedCount += 1
        }
        manualSharesMap.value[d.fund_id] = (d.actual_shares_1e2 / 100).toFixed(2)
        if (d.actual_value_cents !== null && d.actual_value_cents !== undefined) {
          manualAmountMap.value[d.fund_id] = (d.actual_value_cents / 100).toFixed(2)
        }
        if (d.actual_cost_cents !== null && d.actual_cost_cents !== undefined) {
          manualCostMap.value[d.fund_id] = (d.actual_cost_cents / 100).toFixed(2)
          if (d.actual_value_cents !== null && d.actual_value_cents !== undefined) {
            manualProfitMap.value[d.fund_id] = (
              (d.actual_value_cents - d.actual_cost_cents) /
              100
            ).toFixed(2)
          }
        }
      } else if (d.fund_name) {
        unmatched.push(d.fund_name)
      }
    }
    unmatchedReconcileNames.value = unmatched
    if (matchedCount > 0) {
      reconcileSummaryBanner.value =
        autoCreatedCount > 0
          ? `已自动识别 ${matchedCount} 只基金（含自动新增 ${autoCreatedCount} 只），核对后点击下方「确认写入持仓」`
          : `已自动识别 ${matchedCount} 只基金，核对金额与收益后点击下方「确认写入持仓」`
    }
    showSuccessToast('截图识别完成，请核对后写入持仓')
  } catch (err) {
    showFailToast(err instanceof Error ? err.message : '截图识别失败，可直接手动输入金额')
  } finally {
    reconciling.value = false
  }
}

async function handleScreenshotChange(evt: Event): Promise<void> {
  const input = evt.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  await runReconcileFile(file)
  input.value = ''
}

async function tryAutoReconcileShared(): Promise<void> {
  let raw = sessionStorage.getItem('flowpick_shared_image_json')
  let payload: { base64: string; mimeType: string } | null = null
  if (raw) {
    sessionStorage.removeItem('flowpick_shared_image_json')
    try {
      payload = JSON.parse(raw)
    } catch {
      payload = null
    }
  } else {
    payload = await paymentBridge.consumeSharedImage()
  }
  if (!payload || !payload.base64) {
    return
  }
  const binary = atob(payload.base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  const file = new File([bytes], 'shared-holdings.png', {
    type: payload.mimeType || 'image/png',
  })
  activeTab.value = 'holdings'
  showReconcileSheet.value = true
  if (route.query.reconcile) {
    void router.replace({ path: '/invest' })
  }
  await runReconcileFile(file)
}

async function handleCommitReconcile(): Promise<void> {
  if (!overview.value) return
  const items: {
    fund_id: number
    actual_shares_1e2?: number | null
    actual_value_cents?: number | null
    actual_cost_cents?: number | null
  }[] = []
  for (const f of overview.value.funds) {
    if (reconcileMode.value === 'amount') {
      const amountVal = Number(manualAmountMap.value[f.id] ?? '')
      if (!Number.isFinite(amountVal) || amountVal < 0) {
        showFailToast(`${f.fund_name} 持仓金额无效`)
        return
      }
      const actualValueCents = Math.round(amountVal * 100)
      const profitText = (manualProfitMap.value[f.id] ?? '').trim()
      let actualCostCents: number | null = null
      if (profitText !== '') {
        const profitVal = Number(profitText)
        if (!Number.isFinite(profitVal)) {
          showFailToast(`${f.fund_name} 持仓收益无效`)
          return
        }
        actualCostCents = Math.max(0, actualValueCents - Math.round(profitVal * 100))
      }
      items.push({
        fund_id: f.id,
        actual_value_cents: actualValueCents,
        actual_cost_cents: actualCostCents,
      })
    } else {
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
  }
  try {
    const res = await commitReconcile(items)
    showSuccessToast(`校准完成，已调整 ${res.adjusted_count} 只基金`)
    showReconcileSheet.value = false
    reconcileDiffs.value = []
    reconcileSummaryBanner.value = ''
    unmatchedReconcileNames.value = []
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
    const amountCents = Math.round(Number(dcaAmountYuan.value || '10') * 100)
    if (editingDcaId.value !== null) {
      await updateDcaSchedule(editingDcaId.value, {
        amount_cents: amountCents,
        frequency: dcaFrequency.value,
        anchor_date: dcaFrequency.value === 'BIWEEKLY' ? dcaAnchorDate.value.trim() : null,
        schedule_days: days,
        match_keyword: dcaKeyword.value.trim(),
      })
      showSuccessToast('已更新定投计划')
    } else {
      await createDcaSchedule({
        fund_id: dcaFundId.value,
        amount_cents: amountCents,
        frequency: dcaFrequency.value,
        anchor_date: dcaFrequency.value === 'BIWEEKLY' ? dcaAnchorDate.value.trim() : null,
        schedule_days: days,
        match_keyword: dcaKeyword.value.trim(),
      })
      showSuccessToast('已保存定投计划')
    }
    editingDcaId.value = null
    showDcaSheet.value = false
    await loadAll()
  } catch {
    showFailToast(editingDcaId.value !== null ? '更新定投计划失败' : '新增定投计划失败')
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
    showFailToast('切换基金状态失败，请先确认已绑定配置分组')
  }
}

async function handleDeleteFund(f: InvestFundItem): Promise<void> {
  try {
    await showConfirmDialog({
      title: '删除基金',
      message: `确认删除「${f.fund_name} (${f.fund_code})」？其关联持仓与定投计划将一并删除。`,
    })
  } catch {
    return
  }
  try {
    await deleteFund(f.id)
    showSuccessToast('已删除基金')
    await loadAll()
  } catch {
    showFailToast('删除基金失败')
  }
}

function openFundLimitEdit(f: InvestFundItem): void {
  editingFund.value = f
  editingFundBuyFeePct.value = (f.buy_fee_bp / 100).toFixed(2)
  editingFundAnnualFeePct.value = (f.annual_fee_bp / 100).toFixed(2)
  editingFundLimitYuan.value =
    f.daily_purchase_limit_cents !== null ? (f.daily_purchase_limit_cents / 100).toFixed(0) : ''
  showFundLimitSheet.value = true
}

async function handleSaveFundLimit(): Promise<void> {
  if (!editingFund.value) return
  const rawBuy = editingFundBuyFeePct.value.trim()
  const rawAnnual = editingFundAnnualFeePct.value.trim()
  const buyFeeBp = rawBuy === '' ? 0 : Math.round(Number(rawBuy) * 100)
  const annualFeeBp = rawAnnual === '' ? 0 : Math.round(Number(rawAnnual) * 100)
  if (!Number.isFinite(buyFeeBp) || buyFeeBp < 0 || buyFeeBp > 1000) {
    showFailToast('申购费率需在 0% ~ 10% 之间')
    return
  }
  if (!Number.isFinite(annualFeeBp) || annualFeeBp < 0 || annualFeeBp > 1000) {
    showFailToast('管托年费需在 0% ~ 10% 之间')
    return
  }
  const raw = editingFundLimitYuan.value.trim()
  const limitCents = raw === '' ? null : Math.round(Number(raw) * 100)
  if (limitCents !== null && (!Number.isFinite(limitCents) || limitCents < 100)) {
    showFailToast('限购额需 >= 1 元，或留空表示不限购')
    return
  }
  try {
    await updateFund(editingFund.value.id, {
      buy_fee_bp: buyFeeBp,
      annual_fee_bp: annualFeeBp,
      daily_purchase_limit_cents: limitCents,
    })
    showFundLimitSheet.value = false
    showSuccessToast('已更新费率与限购')
    await loadAll()
  } catch {
    showFailToast('更新费率或限购失败')
  }
}

async function handleCreateCustomGroup(): Promise<void> {
  const gname = customGroupName.value.trim()
  if (!gname) {
    showFailToast('请输入自定义分组名称')
    return
  }
  creatingGroup.value = true
  try {
    const grp = await createInvestGroup({
      asset_class: customGroupAssetClass.value,
      name: gname,
      target_weight_bp: 0,
    })
    customGroupName.value = ''
    showCustomGroupCreator.value = false
    await loadAll()
    newFundGroupId.value = grp.id
    showSuccessToast(`已创建分组「${grp.name}」`)
  } catch {
    showFailToast('创建分组失败')
  } finally {
    creatingGroup.value = false
  }
}

async function handleCreateFund(): Promise<void> {
  const isSatellite = newFundGroupId.value === -1
  if (!isSatellite && newFundGroupId.value === null) {
    showFailToast('请选择所属分组')
    return
  }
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
      group_id: isSatellite ? null : newFundGroupId.value,
      fund_code: code,
      fund_name: name,
      daily_purchase_limit_cents: limitCents,
      status: isSatellite ? 'LEGACY_HOLD' : 'ACTIVE',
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

watch(
  () => route.query.reconcile,
  (val) => {
    if (val === 'shared') {
      void tryAutoReconcileShared()
    }
  },
)

function handleDataChanged(): void {
  void loadAll()
}

onMounted(async () => {
  window.addEventListener('flowpick:data-changed', handleDataChanged)
  await loadAll()
  await tryAutoReconcileShared()
})

onBeforeUnmount(() => {
  window.removeEventListener('flowpick:data-changed', handleDataChanged)
})
</script>

<template>
  <div class="invest-page">
    <!-- 招行基金风格暖红渐变顶栏 + 悬浮总资产白卡 -->
    <div class="cmb-header">
      <div class="cmb-topbar">
        <span class="cmb-topbar-title">基金</span>
        <button class="cmb-sync-pill" :disabled="syncing" @click="handleSyncNav">
          <van-icon name="replay" :class="{ 'spin-icon': syncing }" />
          <span>{{ syncing ? '同步中' : '同步净值' }}</span>
        </button>
      </div>

      <div v-if="overview" class="cmb-hero-card">
        <div class="cmb-hero-head">
          <div>
            <div class="cmb-hero-label">总持有金额(元)</div>
            <div class="cmb-aum-value">{{ formatCents(totalHoldingsCents) }}</div>
          </div>
          <span class="cmb-status-pill" :class="`cmb-status-pill--${statusBadge.type}`">
            {{ statusBadge.text }}
          </span>
        </div>

        <div class="cmb-transit-pill">
          <span v-if="totalPendingCents > 0">含在途 ¥{{ formatCents(totalPendingCents) }}</span>
          <span v-else>在持 {{ overview.funds.length }} 只基金</span>
          <span v-if="platformBreakdownText"> · {{ platformBreakdownText }}</span>
          <span v-if="overview.legacy_ignored_aum_cents > 0">
            · 遗留隔离 ¥{{ formatCents(overview.legacy_ignored_aum_cents) }}
          </span>
        </div>

        <div class="cmb-hero-metrics">
          <div class="cmb-metric-cell">
            <strong
              class="cmb-metric-val"
              :class="pnlClass(totalHeldDailyPnlCents)"
            >
              {{ formatSignedCents(totalHeldDailyPnlCents) }}
            </strong>
            <span class="cmb-metric-label">
              <span :class="{ 'cmb-hero-today-pill': overview.total_daily_pnl_is_today }">
                {{ overview.total_daily_pnl_is_today ? '今日收益' : '昨日收益' }}
              </span>
            </span>
          </div>
          <div class="cmb-metric-cell">
            <strong class="cmb-metric-val" :class="pnlClass(totalHeldUnrealizedPnlCents)">
              {{ formatSignedCents(totalHeldUnrealizedPnlCents) }}
            </strong>
            <span class="cmb-metric-label">持仓收益</span>
          </div>
          <div class="cmb-metric-cell cmb-metric-cell--right">
            <strong
              class="cmb-metric-val"
              :class="pnlClass(totalHeldUnrealizedPnlCents)"
            >
              {{ overallReturnPct !== null ? `${Number(overallReturnPct) > 0 ? '+' : ''}${overallReturnPct}%` : '--' }}
            </strong>
            <span class="cmb-metric-label">持仓收益率</span>
          </div>
        </div>
      </div>
    </div>

    <div v-if="overview" class="invest-content">
      <!-- 招行四宫格快捷入口 -->
      <div class="card cmb-quick-grid">
        <button type="button" class="cmb-quick-item" @click="showReconcileSheet = true">
          <van-icon name="scan" size="22" color="#2b2f36" />
          <span>校准持仓</span>
        </button>
        <button type="button" class="cmb-quick-item" @click="activeTab = 'plan'">
          <van-icon name="calendar-o" size="22" color="#2b2f36" />
          <span>我的定投</span>
        </button>
        <button type="button" class="cmb-quick-item" @click="showEvalSheet = true">
          <van-icon name="balance-list-o" size="22" color="#2b2f36" />
          <span>闲钱试算</span>
        </button>
        <button type="button" class="cmb-quick-item" @click="handleJumpToRules">
          <van-icon name="bell" size="22" color="#2b2f36" :dot="hasTriggeredRules" />
          <span>策略提醒</span>
        </button>
      </div>

      <!-- 引擎状态与交易指令提示条 -->
      <div v-if="activePlan" class="card cmb-status-strip">
        <div class="cmb-strip-row">
          <span class="status-dot" :class="`status-dot--${statusBadge.type}`" />
          <span class="cmb-strip-text">{{ activePlan.summary }}</span>
          <van-button
            v-if="evalPlan"
            size="mini"
            plain
            round
            type="danger"
            @click="handleCloseEvalPlan"
          >
            关闭试算
          </van-button>
        </div>

        <div v-if="activePlan.park_cash_cents > 0" class="park-banner">
          货币过渡资金：<strong>¥{{ formatCents(activePlan.park_cash_cents) }}</strong>
        </div>

        <div v-if="activePlan.notes.length > 0" class="notes-list">
          <div v-for="(n, idx) in activePlan.notes" :key="idx" class="note-item">
            {{ n }}
          </div>
        </div>

        <div v-if="activePlan.instructions.length > 0" class="instructions-box">
          <div v-for="(inst, idx) in activePlan.instructions" :key="idx" class="inst-item">
            <div class="inst-main">
              <van-tag :type="inst.action === 'BUY' ? 'danger' : 'warning'" plain>
                {{ inst.action === 'BUY' ? '买入' : '卖出' }}
              </van-tag>
              <span class="inst-name">{{ inst.fund_name }}</span>
              <span class="inst-amt">¥{{ formatCents(inst.amount_cents) }}</span>
            </div>
            <div class="inst-foot">
              <span class="muted small">{{ inst.execution_note }}</span>
              <van-button
                size="mini"
                round
                :plain="!orderedInstructionKeys[instructionKey(inst)]"
                :type="orderedInstructionKeys[instructionKey(inst)] ? 'default' : 'danger'"
                :disabled="Boolean(orderedInstructionKeys[instructionKey(inst)])"
                @click="handleMarkOrdered(inst)"
              >
                {{ orderedInstructionKeys[instructionKey(inst)] ? '已记入在途 ✓' : '我已下单' }}
              </van-button>
            </div>
          </div>
        </div>

        <div
          v-if="activePlan.instructions.length > 0 && activePlan.comparison_rows.length > 0"
          class="comp-table"
        >
          <div class="comp-header muted small">
            <span>分组</span>
            <span>变动额</span>
            <span>占比 (目标)</span>
          </div>
          <div v-for="row in activePlan.comparison_rows" :key="row.group_id" class="comp-row small">
            <span>{{ row.name }}</span>
            <span :class="pnlClass(row.delta_cents)">{{ formatSignedCents(row.delta_cents) }}</span>
            <span>
              {{ formatBp(row.before_weight_bp) }} → {{ formatBp(row.after_weight_bp) }}
              <span class="muted">({{ formatBp(row.target_weight_bp) }})</span>
            </span>
          </div>
        </div>
      </div>

      <!-- 招行底划线双 Tab -->
      <van-tabs
        v-model:active="activeTab"
        color="#df4244"
        title-active-color="#1d2129"
        title-inactive-color="#86909c"
        :line-width="22"
        :line-height="3"
        background="transparent"
        class="cmb-tabs"
      >
        <van-tab title="持仓基金" name="holdings" />
        <van-tab title="定投专区" name="plan" />
      </van-tabs>

      <!-- Tab 1: 持仓基金 -->
      <template v-if="activeTab === 'holdings'">
        <!-- 单只基金视图（类招行 3 列宽松卡片） -->
        <div class="card cmb-fund-list-card">
          <div class="section-header">
            <span class="section-title">单只基金视图</span>
            <button type="button" class="cmb-text-action" @click="showAddFundSheet = true">
              + 新增基金
            </button>
          </div>

          <div v-if="overview.funds.length === 0" class="muted small rule-empty">
            暂无基金，点击右上角「+ 新增基金」或通过「持仓校准」截图建账。
          </div>
          <div
            v-else-if="visibleHoldingFunds.length === 0 && !showHiddenEmptyFunds"
            class="muted small rule-empty"
          >
            当前暂无持仓或定投中的基金，可点击「持仓校准」或去「定投专区」导入计划。
          </div>

          <div
            v-for="f in showHiddenEmptyFunds ? overview.funds : visibleHoldingFunds"
            :key="f.id"
            class="cmb-fund-row"
            @click="openFundActions(f)"
          >
            <div class="cmb-fund-top">
              <div class="fund-name-wrap">
                <span class="fund-title">{{ f.fund_name }}</span>
                <span v-if="dcaFundIdSet.has(f.id)" class="pill-dca">定投</span>
                <span v-if="f.status === 'LEGACY_HOLD'" class="pill-muted">遗留隔离</span>
                <span v-if="f.dividend_mode === 'CASH'" class="pill-muted">现金分红</span>
                <span v-if="!f.latest_nav_date" class="pill-warn">待同步净值</span>
                <span v-if="f.daily_purchase_limit_cents !== null" class="pill-muted">
                  限{{ (f.daily_purchase_limit_cents / 100).toFixed(0) }}元/日
                </span>
              </div>
              <van-icon name="arrow" size="14" class="row-arrow" />
            </div>

            <div class="fund-grid">
              <div class="fund-col">
                <span class="muted small">金额</span>
                <strong class="cmb-col-amount">{{ formatCents(f.effective_value_cents) }}</strong>
              </div>
              <div class="fund-col">
                <span :class="f.daily_pnl_is_today ? 'cmb-today-tag' : 'muted small'">
                  {{ f.daily_pnl_is_today ? '今日收益' : '昨日收益' }}
                </span>
                <strong
                  v-if="f.daily_pnl_cents !== null && f.daily_pnl_cents !== undefined"
                  class="cmb-col-amount"
                  :class="pnlClass(f.daily_pnl_cents)"
                >
                  {{ formatSignedCents(f.daily_pnl_cents) }}
                </strong>
                <span v-else class="cmb-col-cost">0.00</span>
              </div>
              <div class="fund-col fund-col--right">
                <span class="muted small">持仓收益/率</span>
                <strong class="cmb-col-pnl" :class="pnlClass(f.unrealized_pnl_cents)">
                  {{ formatSignedCents(f.unrealized_pnl_cents) }}
                </strong>
                <span class="cmb-col-rate" :class="pnlClass(f.unrealized_pnl_cents)">
                  {{ f.unrealized_pnl_bp > 0 ? '+' : '' }}{{ formatBp(f.unrealized_pnl_bp) }}
                </span>
              </div>
            </div>
          </div>

          <button
            v-if="hiddenEmptyFunds.length > 0"
            type="button"
            class="hidden-funds-toggle"
            @click="showHiddenEmptyFunds = !showHiddenEmptyFunds"
          >
            {{
              showHiddenEmptyFunds
                ? '收起无持仓且无定投的备选基金'
                : `已隐藏 ${hiddenEmptyFunds.length} 只无持仓且无定投的备选基金 · 展开查看`
            }}
          </button>
        </div>

        <!-- 资产分布与偏离 -->
        <div class="card">
          <div class="section-header">
            <span class="section-title">资产分布与偏离</span>
            <span class="muted small">竖线为目标占比</span>
          </div>

          <div class="l1-row">
            <div v-for="l1 in overview.l1_metrics" :key="l1.asset_class" class="l1-chip">
              <span class="muted small">{{ l1Label(l1.asset_class) }}</span>
              <strong class="l1-val">{{ formatBp(l1.current_weight_bp) }}</strong>
              <span class="l1-sub">目标 {{ formatBp(l1.target_weight_bp) }}</span>
            </div>
          </div>

          <div class="alloc-list">
            <div
              v-for="g in overview.l2_metrics.filter((m) => m.target_weight_bp > 0 || m.effective_value_cents > 0)"
              :key="g.group_id"
              class="alloc-row"
            >
              <div class="alloc-head">
                <span class="alloc-name">
                  {{ g.name }}
                  <span class="muted small">
                    ({{ ((g.upper_threshold_bp ?? 500) / 100).toFixed(0) }}%/-{{ (Math.abs(g.lower_threshold_bp ?? -500) / 100).toFixed(0) }}%)
                  </span>
                </span>
                <div class="alloc-nums">
                  <strong class="alloc-cur">{{ formatBp(g.current_weight_bp) }}</strong>
                  <span class="muted small">/ 目标 {{ formatBp(g.target_weight_bp) }}</span>
                  <span class="dev-pill" :class="devTagClass(g)">
                    {{ g.deviation_bp > 0 ? '+' : '' }}{{ (g.deviation_bp / 100).toFixed(1) }}%
                  </span>
                </div>
              </div>
              <div class="alloc-track">
                <div
                  class="alloc-fill"
                  :style="{
                    width: `${Math.min(100, g.current_weight_bp / 100)}%`,
                    backgroundColor: barColor(g),
                  }"
                />
                <div
                  class="alloc-target-tick"
                  :style="{ left: `${Math.min(100, g.target_weight_bp / 100)}%` }"
                />
              </div>
            </div>
          </div>

          <div class="alloc-footer muted small">
            <span>底层 AI/科技穿透敞口：{{ formatBp(overview.ai_penetration_bp) }}</span>
            <span v-if="overview.legacy_ignored_aum_cents > 0">
              遗留隔离 ¥{{ formatCents(overview.legacy_ignored_aum_cents) }}
            </span>
          </div>
        </div>

        <!-- 止盈 / 加仓策略规则 -->
        <div ref="rulesCardRef" class="card">
          <div class="section-header">
            <span class="section-title">自定义止盈 / 加仓策略</span>
            <button type="button" class="cmb-text-action" @click="showRuleSheet = true">
              + 新增规则
            </button>
          </div>
          <div v-if="overview.strategy_rules.length === 0" class="muted small rule-empty">
            暂无策略规则，可设置涨超止盈卖出或跌超逢低加仓提醒。
          </div>
          <div v-for="r in overview.strategy_rules" :key="r.id" class="list-row">
            <div class="list-info">
              <div class="row-title">
                <span>{{ r.fund_name }}</span>
                <van-tag :type="r.triggered ? 'danger' : 'primary'" plain>
                  {{ r.triggered ? '已触发' : r.rule_type === 'TAKE_PROFIT' ? '止盈' : '加仓' }}
                </van-tag>
              </div>
              <div class="muted small">
                {{ r.rule_type === 'TAKE_PROFIT' ? '涨超' : '跌超' }}
                {{ formatBp(r.trigger_return_bp) }} · 动作
                {{ r.action_mode === 'PERCENT' ? `${r.action_value}%` : `¥${formatCents(r.action_value)}` }}
                · {{ r.trigger_message }}
              </div>
            </div>
            <van-button size="mini" plain type="danger" round @click="handleDeleteRule(r.id)">
              删除
            </van-button>
          </div>
        </div>
      </template>

      <!-- Tab 2: 定投专区 -->
      <template v-else>
        <!-- 招行定投专区暖橙粉概览卡 -->
        <div class="card cmb-dca-hero">
          <div class="section-header" style="margin-bottom: 12px">
            <span class="section-title">正在执行 {{ dcaSchedules.length }} 个定投计划</span>
            <div class="fund-actions">
              <van-button size="mini" plain round icon="photograph" @click="showDcaImportSheet = true">
                截图导入
              </van-button>
              <van-button size="mini" type="danger" round @click="openNewDcaSheet()">
                + 新增定投
              </van-button>
            </div>
          </div>
          <div class="cmb-dca-hero-metrics">
            <div class="cmb-metric-cell">
              <span class="cmb-metric-label">预估月定投(元)</span>
              <strong class="cmb-dca-big">{{ formatCents(estimatedMonthlyDcaCents) }}</strong>
            </div>
            <div class="cmb-metric-cell cmb-metric-cell--right">
              <span class="cmb-metric-label">主仓总持仓(元)</span>
              <strong class="cmb-dca-big">{{ formatCents(overview.total_active_aum_cents) }}</strong>
            </div>
          </div>
        </div>

        <div v-if="dcaSchedules.length === 0" class="card muted small rule-empty">
          暂无定投计划，点击「截图导入」上传招行/支付宝定投截图，或在首页右下角直接告诉「AI 助手」（如“每天定投摩根标普500十元，每两周周四投华夏沪深300一百元”）。
        </div>
        <div v-else class="dca-ai-hint muted small">
          提示：可点上方「截图导入」批量识别定投计划，或直接在「AI 助手」里语音/打字录入。
        </div>

        <!-- 每条定投计划独立白卡（招行定投专区样式） -->
        <div v-for="d in dcaSchedules" :key="d.id" class="card cmb-dca-card">
          <div class="cmb-dca-card-head">
            <span class="fund-title">
              {{ fundById[d.fund_id] ? fundById[d.fund_id].fund_name : `基金#${d.fund_id}` }}
            </span>
            <div class="dca-head-actions">
              <button type="button" class="cmb-edit-link" @click="openEditDcaSheet(d)">编辑</button>
              <button type="button" class="cmb-del-link" @click="handleDeleteDca(d.id)">删除</button>
            </div>
          </div>

          <div class="cmb-dca-card-cols">
            <div class="fund-col">
              <span class="muted small">{{ formatDcaFreqTitle(d) }}</span>
              <strong class="cmb-dca-amt">{{ formatCents(d.amount_cents) }}</strong>
            </div>
            <div class="fund-col fund-col--right">
              <span class="muted small">当前持仓(元)</span>
              <strong class="cmb-dca-amt">
                {{ formatCents(fundById[d.fund_id]?.effective_value_cents ?? 0) }}
              </strong>
            </div>
          </div>

          <div class="cmb-dca-pill">
            <span>
              当前持仓金额 ¥{{ formatCents(fundById[d.fund_id]?.effective_value_cents ?? 0) }}，持仓收益率
            </span>
            <strong
              v-if="fundById[d.fund_id]"
              :class="pnlClass(fundById[d.fund_id].unrealized_pnl_cents)"
            >
              {{ fundById[d.fund_id].unrealized_pnl_bp > 0 ? '+' : ''
              }}{{ formatBp(fundById[d.fund_id].unrealized_pnl_bp) }}
            </strong>
            <span v-else>--</span>
          </div>
        </div>

        <!-- 阶段里程碑推演 -->
        <div class="card">
          <div class="section-header">
            <span class="section-title">阶段里程碑推演</span>
            <div class="fund-actions">
              <van-button
                size="mini"
                round
                :type="milestoneReturnPctInput === '7.2' ? 'danger' : 'default'"
                plain
                @click="applyMilestonePreset('7.2')"
              >
                7.2%
              </van-button>
              <van-button
                size="mini"
                round
                :type="milestoneReturnPctInput === '5.0' ? 'danger' : 'default'"
                plain
                @click="applyMilestonePreset('5.0')"
              >
                5.0%
              </van-button>
              <van-button
                v-if="overallReturnPct !== null && Number(overallReturnPct) >= 0"
                size="mini"
                round
                :type="milestoneReturnPctInput === overallReturnPct ? 'danger' : 'default'"
                plain
                @click="applyMilestonePreset(overallReturnPct!)"
              >
                当前 {{ overallReturnPct }}%
              </van-button>
            </div>
          </div>

          <div class="milestone-controls">
            <label class="ctrl-item">
              <span class="muted small">预期年化(%)</span>
              <input
                v-model="milestoneReturnPctInput"
                type="number"
                step="0.1"
                class="mini-input"
                @change="loadMilestones()"
              />
            </label>
            <label class="ctrl-item">
              <span class="muted small">月均投入(元)</span>
              <input
                v-model="milestoneMonthlyYuan"
                type="number"
                class="mini-input"
                @change="loadMilestones()"
              />
            </label>
            <van-button size="mini" plain type="danger" round @click="loadMilestones()">
              推演
            </van-button>
          </div>

          <div v-if="milestoneData" class="milestone-list">
            <div v-for="m in milestoneData.items" :key="m.target_cents" class="milestone-row">
              <div class="milestone-head">
                <span class="row-title">
                  {{ (m.target_cents / 1000000).toFixed(0) }} 万目标
                  <span class="milestone-pct">{{ (m.progress_bp / 100).toFixed(1) }}%</span>
                </span>
                <span class="muted small">
                  <template v-if="m.reached">已达成</template>
                  <template v-else-if="m.estimated_year_month">
                    {{ m.estimated_year_month }}（{{ (m.months_needed! / 12).toFixed(1) }}年）
                  </template>
                  <template v-else>超50年</template>
                </span>
              </div>
              <van-progress
                :percentage="Math.round(m.progress_bp / 100)"
                :show-pivot="false"
                color="#df4244"
                stroke-width="6"
              />
              <div class="muted small">
                本金 ¥{{ formatCents(m.principal_cents) }} · 复利收益 ¥{{ formatCents(m.compound_gain_cents) }}
              </div>
            </div>
          </div>
        </div>

        <!-- 独立现金隔离池 -->
        <div class="card">
          <div class="section-header">
            <span class="section-title">独立现金隔离池</span>
            <button type="button" class="cmb-text-action" @click="showBucketSheet = true">
              + 新增
            </button>
          </div>
          <div v-if="emergencyBucketReached" class="park-banner mb-8">
            安全备用金池已达标，建议评估上调月定投档位。
          </div>
          <div v-if="overview.cash_buckets.length === 0" class="muted small rule-empty">
            暂无隔离现金池（可用于追踪旅行专款、毕业备用金，不参与基金权重）。
          </div>
          <div v-for="b in overview.cash_buckets" :key="b.id" class="milestone-row">
            <div class="list-row" style="border-top: none; padding: 0">
              <div>
                <div class="row-title">
                  {{ b.name }}
                  <van-tag plain type="danger">
                    {{ b.bucket_type === 'EMERGENCY_RESERVE' ? '备用金' : '专款' }}
                  </van-tag>
                </div>
                <div class="muted small">
                  ¥{{ formatCents(b.current_cents) }} / 目标 ¥{{ formatCents(b.target_cents) }}
                </div>
              </div>
              <div class="fund-actions">
                <van-button size="mini" plain type="primary" round @click="openBucketEdit(b)">
                  改余额
                </van-button>
                <van-button size="mini" plain type="danger" round @click="handleDeleteBucket(b.id)">
                  删除
                </van-button>
              </div>
            </div>
            <van-progress
              v-if="b.target_cents > 0"
              :percentage="bucketPercent(b)"
              :show-pivot="false"
              color="#df4244"
              stroke-width="6"
            />
          </div>
        </div>
      </template>
    </div>

    <van-loading v-else-if="loading" class="center-loading" vertical>加载中...</van-loading>

    <!-- 偶发闲钱分配试算弹窗 -->
    <van-dialog
      v-model:show="showEvalSheet"
      title="偶发闲钱分配试算"
      show-cancel-button
      @confirm="handleEvaluate"
    >
      <van-field v-model="evalAmountYuan" type="number" label="投入金额(元)" placeholder="例如 2000" />
    </van-dialog>

    <!-- 截图/手动校准底部弹出层（招行质感，零手动建账负担） -->
    <van-popup
      v-model:show="showReconcileSheet"
      position="bottom"
      round
      closeable
      class="reconcile-popup"
    >
      <div class="reconcile-shell">
        <div class="reconcile-header">
          <div class="reconcile-title">持仓校准</div>
          <div class="muted small">支持招行 / 支付宝 / 天天基金截图，未添加基金自动创建并写入</div>
        </div>

        <div class="reconcile-body">
          <label class="upload-dropzone">
            <input
              type="file"
              accept="image/*"
              class="sr-only-input"
              @change="handleScreenshotChange"
            />
            <van-loading v-if="reconciling" size="24" color="#df4244" />
            <van-icon v-else name="photograph" size="26" color="#df4244" />
            <div class="upload-main-text">
              {{ reconciling ? '正在识别截图并自动匹配基金...' : '点击选择持仓截图，AI 自动识别并建账' }}
            </div>
            <div class="upload-sub-text">识别后自动匹配并补全持仓，无需手工新增基金</div>
          </label>

          <div class="mode-switch">
            <button
              type="button"
              class="mode-pill"
              :class="{ active: reconcileMode === 'amount' }"
              @click="reconcileMode = 'amount'"
            >
              按金额+收益（推荐）
            </button>
            <button
              type="button"
              class="mode-pill"
              :class="{ active: reconcileMode === 'shares' }"
              @click="reconcileMode = 'shares'"
            >
              按份额+成本
            </button>
          </div>

          <div v-if="reconcileSummaryBanner" class="reconcile-ok-banner">
            {{ reconcileSummaryBanner }}
          </div>
          <div v-if="unmatchedReconcileNames.length > 0" class="note-item small">
            未能自动归类的条目：{{ unmatchedReconcileNames.join('、') }}
          </div>

          <div v-if="overview" class="reconcile-cards">
            <div v-for="f in overview.funds" :key="f.id" class="reconcile-fund-card">
              <div class="reconcile-fund-head">
                <div class="fund-name-wrap">
                  <strong class="reconcile-fund-name">{{ f.fund_name }}</strong>
                  <span class="muted small">{{ f.fund_code }}</span>
                </div>
                <span v-if="diffByFundId[f.id]?.auto_created" class="pill-ok">自动新增</span>
                <span v-else-if="diffByFundId[f.id]?.matched" class="pill-ok">已识别</span>
              </div>

              <div v-if="reconcileMode === 'amount'" class="reconcile-input-grid">
                <label class="reconcile-field">
                  <span class="muted small">持仓金额(元)</span>
                  <input
                    v-model="manualAmountMap[f.id]"
                    type="number"
                    step="0.01"
                    class="reconcile-input"
                    placeholder="0.00"
                  />
                </label>
                <label class="reconcile-field">
                  <span class="muted small">持仓收益(元)</span>
                  <input
                    v-model="manualProfitMap[f.id]"
                    type="text"
                    inputmode="decimal"
                    class="reconcile-input"
                    placeholder="可正可负，留空估算"
                  />
                </label>
              </div>

              <div v-else class="reconcile-input-grid">
                <label class="reconcile-field">
                  <span class="muted small">实际份额</span>
                  <input
                    v-model="manualSharesMap[f.id]"
                    type="number"
                    step="0.01"
                    class="reconcile-input"
                    placeholder="0.00"
                  />
                </label>
                <label class="reconcile-field">
                  <span class="muted small">持仓成本(元)</span>
                  <input
                    v-model="manualCostMap[f.id]"
                    type="number"
                    step="0.01"
                    class="reconcile-input"
                    placeholder="留空按净值估算"
                  />
                </label>
              </div>
            </div>
          </div>
        </div>

        <div class="reconcile-footer">
          <van-button type="danger" block round :disabled="reconciling" @click="handleCommitReconcile">
            确认写入持仓
          </van-button>
        </div>
      </div>
    </van-popup>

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

    <!-- 定投截图智能识别导入弹窗 -->
    <van-popup
      v-model:show="showDcaImportSheet"
      position="bottom"
      round
      :style="{ height: '84vh' }"
    >
      <div class="reconcile-shell">
        <div class="reconcile-header">
          <div class="reconcile-title">定投截图批量导入</div>
          <div class="muted small">支持招行定投专区 / 支付宝 / 天天基金截图，自动匹配基金与扣款周期</div>
        </div>

        <div class="reconcile-body">
          <label class="upload-dropzone">
            <input
              type="file"
              accept="image/*"
              class="sr-only-input"
              @change="handleDcaScreenshotChange"
            />
            <van-loading v-if="dcaImporting" size="24" color="#df4244" />
            <van-icon v-else name="photograph" size="26" color="#df4244" />
            <div class="upload-main-text">
              {{ dcaImporting ? '正在识别定投计划截图...' : '点击选择定投计划截图' }}
            </div>
            <div class="upload-sub-text">识别后可逐条修改金额、周期或勾选是否导入</div>
          </label>

          <div v-if="dcaImportUnmatched.length > 0" class="note-item small">
            未匹配条目：{{ dcaImportUnmatched.join('、') }}
          </div>

          <div v-if="dcaImportRows.length > 0" class="reconcile-cards">
            <div v-for="(row, idx) in dcaImportRows" :key="`${row.fund_id}-${idx}`" class="reconcile-fund-card">
              <div class="reconcile-fund-head">
                <label class="dca-import-check">
                  <input v-model="row.selected" type="checkbox" class="dca-native-checkbox" />
                  <span class="reconcile-fund-name">{{ row.fund_name }}</span>
                </label>
                <span v-if="row.existing_schedule_id" class="pill-warn">覆盖已有</span>
                <span v-else-if="row.auto_created" class="pill-ok">自动建档</span>
                <span v-else class="pill-ok">新增定投</span>
              </div>
              <div v-if="row.raw_freq_text" class="muted small mb-4">
                截图原文：{{ row.raw_freq_text }}
              </div>
              <div class="freq-pills mb-8">
                <button
                  type="button"
                  class="freq-pill"
                  :class="{ active: row.frequency === 'TRADING_DAILY' }"
                  @click="row.frequency = 'TRADING_DAILY'"
                >
                  每交易日
                </button>
                <button
                  type="button"
                  class="freq-pill"
                  :class="{ active: row.frequency === 'BIWEEKLY' }"
                  @click="row.frequency = 'BIWEEKLY'"
                >
                  每两周
                </button>
                <button
                  type="button"
                  class="freq-pill"
                  :class="{ active: row.frequency === 'MONTHLY_DAYS' }"
                  @click="row.frequency = 'MONTHLY_DAYS'"
                >
                  每月指定日
                </button>
              </div>
              <div class="reconcile-input-grid">
                <label class="reconcile-field">
                  <span class="muted small">每期金额(元)</span>
                  <input v-model="row.amountYuan" type="number" step="0.01" class="reconcile-input" />
                </label>
                <label v-if="row.frequency === 'BIWEEKLY'" class="reconcile-field">
                  <span class="muted small">下次/起始扣款日</span>
                  <input v-model="row.anchorDate" type="date" class="reconcile-input" />
                </label>
                <label v-else-if="row.frequency === 'MONTHLY_DAYS'" class="reconcile-field">
                  <span class="muted small">每月扣款日(1-31)</span>
                  <input v-model="row.daysText" type="text" class="reconcile-input" placeholder="如 7" />
                </label>
                <label v-else class="reconcile-field">
                  <span class="muted small">短信/通知匹配词</span>
                  <input v-model="row.matchKeyword" type="text" class="reconcile-input" />
                </label>
              </div>
            </div>
          </div>
        </div>

        <div class="reconcile-footer">
          <van-button
            type="danger"
            block
            round
            :loading="dcaCommitting"
            :disabled="dcaImporting || dcaImportRows.filter((r) => r.selected).length === 0"
            @click="handleCommitDcaImport"
          >
            确认导入 {{ dcaImportRows.filter((r) => r.selected).length }} 个定投计划
          </van-button>
        </div>
      </div>
    </van-popup>

    <!-- 新增定投计划弹窗（底部卡片） -->
    <van-popup v-model:show="showDcaSheet" position="bottom" round closeable>
      <div class="modern-sheet">
        <div class="modern-sheet-title">
          {{ editingDcaId !== null ? '编辑定投计划' : '新增定投计划' }}
        </div>

        <div class="sheet-field">
          <div class="sheet-label">定投基金</div>
          <select v-model="dcaFundId" class="sheet-select" :disabled="editingDcaId !== null">
            <option v-for="f in overview?.funds ?? []" :key="f.id" :value="f.id">
              {{ f.fund_name }} ({{ f.fund_code }})
            </option>
          </select>
        </div>

        <div class="sheet-field">
          <div class="sheet-label">定投周期</div>
          <div class="freq-pills">
            <button
              type="button"
              class="freq-pill"
              :class="{ active: dcaFrequency === 'TRADING_DAILY' }"
              @click="dcaFrequency = 'TRADING_DAILY'"
            >
              每交易日
            </button>
            <button
              type="button"
              class="freq-pill"
              :class="{ active: dcaFrequency === 'BIWEEKLY' }"
              @click="dcaFrequency = 'BIWEEKLY'"
            >
              每两周
            </button>
            <button
              type="button"
              class="freq-pill"
              :class="{ active: dcaFrequency === 'MONTHLY_DAYS' }"
              @click="dcaFrequency = 'MONTHLY_DAYS'"
            >
              每月指定日
            </button>
          </div>
        </div>

        <div v-if="dcaFrequency === 'BIWEEKLY'" class="sheet-field">
          <div class="sheet-label">起始 / 下次扣款日期</div>
          <input v-model="dcaAnchorDate" type="date" class="sheet-input" />
        </div>

        <div v-if="dcaFrequency === 'MONTHLY_DAYS'" class="sheet-field">
          <div class="sheet-label">每月扣款日（多个用逗号隔开，如 7,19）</div>
          <input v-model="dcaDaysText" type="text" class="sheet-input" placeholder="如 7 或 1,15" />
        </div>

        <div class="sheet-field">
          <div class="sheet-label">每期金额（元）</div>
          <div class="amount-box">
            <span class="amount-prefix">¥</span>
            <input
              v-model="dcaAmountYuan"
              type="number"
              step="0.01"
              class="amount-input"
              placeholder="100"
            />
          </div>
          <div class="preset-chips">
            <button
              v-for="preset in ['10', '50', '100', '200', '500']"
              :key="preset"
              type="button"
              class="preset-chip"
              :class="{ active: dcaAmountYuan === preset }"
              @click="dcaAmountYuan = preset"
            >
              ¥{{ preset }}
            </button>
          </div>
        </div>

        <div class="sheet-field">
          <div class="sheet-label">自动匹配词（选填，用于识别扣款邮件/通知）</div>
          <input v-model="dcaKeyword" type="text" class="sheet-input" placeholder="如：沪深300" />
        </div>

        <van-button type="danger" block round class="sheet-submit-btn" @click="handleCreateDca">
          保存定投计划
        </van-button>
      </div>
    </van-popup>

    <!-- 新增基金弹窗（底部卡片） -->
    <van-popup v-model:show="showAddFundSheet" position="bottom" round closeable>
      <div class="modern-sheet">
        <div class="modern-sheet-title">新增基金</div>
        <div class="muted small mb-8">
          前 6 个为核心资产配置权重桶（总目标 100%）；若不纳入权重平衡可选择“独立/卫星仓”，也可自建分组。
        </div>

        <div class="sheet-field">
          <div class="sheet-label-row">
            <span class="sheet-label">所属配置分组</span>
            <button
              type="button"
              class="cmb-text-action"
              @click="showCustomGroupCreator = !showCustomGroupCreator"
            >
              {{ showCustomGroupCreator ? '取消新建分组' : '+ 新建自定义分组' }}
            </button>
          </div>
          <select v-model="newFundGroupId" class="sheet-select">
            <option v-for="g in overview?.l2_metrics ?? []" :key="g.group_id" :value="g.group_id">
              {{ g.name }}（{{ l1Label(g.asset_class) }} · 目标 {{ formatBp(g.target_weight_bp) }}）
            </option>
            <option :value="-1">独立 / 卫星仓（不占核心目标权重）</option>
          </select>
        </div>

        <div v-if="showCustomGroupCreator" class="custom-group-box">
          <div class="freq-pills mb-8">
            <button
              type="button"
              class="freq-pill"
              :class="{ active: customGroupAssetClass === 'EQUITY' }"
              @click="customGroupAssetClass = 'EQUITY'"
            >
              权益类
            </button>
            <button
              type="button"
              class="freq-pill"
              :class="{ active: customGroupAssetClass === 'GOLD' }"
              @click="customGroupAssetClass = 'GOLD'"
            >
              黄金类
            </button>
            <button
              type="button"
              class="freq-pill"
              :class="{ active: customGroupAssetClass === 'BOND' }"
              @click="customGroupAssetClass = 'BOND'"
            >
              债券类
            </button>
          </div>
          <div class="custom-group-row">
            <input
              v-model="customGroupName"
              type="text"
              class="sheet-input"
              placeholder="新分组名，如：消费医药 / 海外科技"
            />
            <van-button
              size="small"
              type="primary"
              round
              :loading="creatingGroup"
              @click="handleCreateCustomGroup"
            >
              创建
            </van-button>
          </div>
        </div>

        <div class="sheet-field">
          <div class="sheet-label">基金代码</div>
          <input v-model="newFundCode" type="text" class="sheet-input" placeholder="6位基金代码，如 000051" />
        </div>

        <div class="sheet-field">
          <div class="sheet-label">基金名称</div>
          <input v-model="newFundName" type="text" class="sheet-input" placeholder="如：华夏沪深300ETF联接A" />
        </div>

        <div class="sheet-field">
          <div class="sheet-label">单日限购额度（元，选填）</div>
          <input v-model="newFundLimitYuan" type="number" class="sheet-input" placeholder="留空表示不限购" />
        </div>

        <van-button type="danger" block round class="sheet-submit-btn" @click="handleCreateFund">
          确认添加基金
        </van-button>
      </div>
    </van-popup>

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

    <!-- 修改基金费率与单日限购额弹窗 -->
    <van-dialog
      v-model:show="showFundLimitSheet"
      :title="`费率与限购 · ${editingFund?.fund_name ?? ''}`"
      show-cancel-button
      @confirm="handleSaveFundLimit"
    >
      <div class="dialog-body">
        <van-field
          v-model="editingFundBuyFeePct"
          type="number"
          label="申购费率(%)"
          placeholder="如 0.12（即购买费率）"
        />
        <van-field
          v-model="editingFundAnnualFeePct"
          type="number"
          label="管托年费(%)"
          placeholder="管理+托管年费，如 0.60"
        />
        <van-field
          v-model="editingFundLimitYuan"
          type="number"
          label="单日限购(元)"
          placeholder="留空表示不限购"
        />
      </div>
    </van-dialog>

    <!-- 单只基金操作菜单 -->
    <van-action-sheet
      v-model:show="showFundActionSheet"
      :title="selectedFundForSheet?.fund_name"
      :description="
        selectedFundForSheet
          ? `${selectedFundForSheet.fund_code} · 申购 ${(selectedFundForSheet.buy_fee_bp / 100).toFixed(2)}% · 管托 ${(selectedFundForSheet.annual_fee_bp / 100).toFixed(2)}%`
          : ''
      "
      :actions="fundActionSheetActions"
      cancel-text="取消"
      close-on-click-action
      @select="(action) => onSelectFundAction(action as FundSheetAction)"
    />
  </div>
</template>

<style scoped>
.invest-page {
  padding-bottom: 84px;
  background: #f5f6f8;
  min-height: 100vh;
}

/* 招行暖红渐变顶栏 */
.cmb-header {
  background: linear-gradient(180deg, #df4244 0%, #eb5c57 58%, #f5f6f8 100%);
  padding: 12px 14px 4px;
}

.cmb-topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  height: 36px;
  margin-bottom: 10px;
}

.cmb-topbar-title {
  font-size: 18px;
  font-weight: 600;
  color: #ffffff;
  letter-spacing: 0.5px;
}

.cmb-sync-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 5px 12px;
  border-radius: 99px;
  border: 1px solid rgba(255, 255, 255, 0.35);
  background: rgba(255, 255, 255, 0.18);
  color: #ffffff;
  font-size: 12px;
  font-weight: 500;
  backdrop-filter: blur(4px);
}

.cmb-sync-pill:disabled {
  opacity: 0.7;
}

.spin-icon {
  animation: cmb-spin 1s linear infinite;
}

@keyframes cmb-spin {
  to {
    transform: rotate(360deg);
  }
}

/* 悬浮总资产白卡 */
.cmb-hero-card {
  position: relative;
  background: radial-gradient(circle at top right, #fff6f3 0%, #ffffff 48%);
  border-radius: 16px;
  padding: 18px 16px 16px;
  box-shadow: 0 6px 20px rgba(223, 66, 68, 0.1);
}

.cmb-hero-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
}

.cmb-hero-label {
  font-size: 13px;
  color: #86909c;
}

.cmb-aum-value {
  font-size: 34px;
  line-height: 1.15;
  font-weight: 700;
  color: #1a1d24;
  margin-top: 4px;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.5px;
}

.cmb-status-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 99px;
  white-space: nowrap;
}

.cmb-status-pill--success {
  background: #edf9f3;
  color: #00a870;
}

.cmb-status-pill--warning {
  background: #fff4ea;
  color: #ed6a0c;
}

.cmb-status-pill--primary {
  background: #eff5ff;
  color: #1677ff;
}

.cmb-status-pill--danger {
  background: #fff0ef;
  color: #e53935;
}

.cmb-status-pill--default {
  background: #f2f3f5;
  color: #4e5969;
}

.cmb-transit-pill {
  margin-top: 10px;
  padding: 6px 12px;
  border-radius: 8px;
  background: #f6f7f9;
  color: #6b7280;
  font-size: 12px;
}

.cmb-hero-metrics {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
  margin-top: 16px;
}

.cmb-metric-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.cmb-metric-cell--right {
  text-align: right;
}

.cmb-metric-label {
  font-size: 12px;
  color: #86909c;
}

.cmb-metric-val {
  font-size: 16px;
  font-weight: 600;
  color: #1d2129;
  font-variant-numeric: tabular-nums;
}

.invest-content {
  padding: 10px 14px 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.card {
  background: #ffffff;
  border-radius: 14px;
  padding: 16px;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.03);
}

/* 招行四宫格快捷入口 */
.cmb-quick-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  padding: 14px 8px;
  gap: 4px;
}

.cmb-quick-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 7px;
  background: transparent;
  border: none;
  padding: 4px 0;
  color: #2b2f36;
  font-size: 12px;
  font-weight: 500;
}

/* 单行状态提示条 */
.cmb-status-strip {
  padding: 12px 14px;
}

.cmb-strip-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}

.status-dot--success {
  background: #00a870;
}

.status-dot--warning {
  background: #ed6a0c;
}

.status-dot--primary {
  background: #1677ff;
}

.status-dot--danger {
  background: #e53935;
}

.status-dot--default {
  background: #86909c;
}

.cmb-strip-text {
  flex: 1;
  font-size: 13px;
  color: #374151;
  line-height: 1.45;
}

.cmb-tabs {
  margin: 0 -2px;
}

.cmb-text-action {
  border: none;
  background: transparent;
  color: #df4244;
  font-size: 13px;
  font-weight: 500;
  padding: 2px 4px;
}

/* 单只基金视图（招行宽松 3 列行排版） */
.cmb-fund-list-card {
  padding-bottom: 6px;
}

.cmb-fund-row {
  padding: 16px 0;
  border-top: 1px solid #f2f3f5;
  cursor: pointer;
}

.cmb-fund-row:active {
  opacity: 0.72;
}

.cmb-fund-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.row-arrow {
  color: #c9cdd4;
  flex-shrink: 0;
}

.pill-dca {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 4px;
  background: #ebf3ff;
  color: #2f7ef7;
  font-weight: 500;
}

.pill-muted {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 4px;
  background: #f2f3f5;
  color: #6b7280;
}

.pill-warn {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 4px;
  background: #fff7e6;
  color: #d46b08;
}

.cmb-col-amount {
  font-size: 16px;
  font-weight: 700;
  color: #1d2129;
  font-variant-numeric: tabular-nums;
}

.cmb-col-cost {
  font-size: 15px;
  color: #4e5969;
  font-variant-numeric: tabular-nums;
}

.cmb-col-pnl {
  font-size: 15px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.cmb-col-rate {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

/* 定投专区 */
.cmb-dca-hero {
  background: linear-gradient(135deg, #fff4ef 0%, #ffffff 100%);
  border: 1px solid #ffe7dd;
}

.cmb-dca-hero-metrics {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.cmb-dca-big {
  font-size: 22px;
  font-weight: 700;
  color: #1d2129;
  font-variant-numeric: tabular-nums;
}

.cmb-dca-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.cmb-dca-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.cmb-del-link {
  border: none;
  background: transparent;
  color: #86909c;
  font-size: 12px;
  padding: 2px 6px;
}

.dca-head-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.cmb-edit-link {
  border: none;
  background: transparent;
  color: #1677ff;
  font-size: 12px;
  padding: 2px 6px;
}

.fund-daily-strip {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 8px;
  padding-top: 6px;
  border-top: 1px dashed #f2f3f5;
}

.cmb-dca-card-cols {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.cmb-dca-amt {
  font-size: 17px;
  font-weight: 700;
  color: #1d2129;
  font-variant-numeric: tabular-nums;
}

.cmb-dca-pill {
  background: #f6f7f9;
  border-radius: 8px;
  padding: 8px 10px;
  font-size: 12px;
  color: #6b7280;
}

.pnl-up {
  color: #e53935;
}

.pnl-down {
  color: #00a870;
}

.pnl-flat {
  color: #4e5969;
}

.park-banner {
  background: #fffbe8;
  color: #ed6a0c;
  padding: 8px 10px;
  border-radius: 8px;
  margin-top: 8px;
  font-size: 12px;
}

.notes-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 8px;
}

.note-item {
  background: #fff7e6;
  color: #d46b08;
  padding: 8px 10px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.4;
}

.instructions-box {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.inst-item {
  background: #f7f8fa;
  padding: 10px;
  border-radius: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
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

.inst-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.comp-table {
  margin-top: 10px;
  border-top: 1px solid #f2f3f5;
  padding-top: 8px;
}

.comp-header,
.comp-row {
  display: grid;
  grid-template-columns: 1fr 0.9fr 1.4fr;
  padding: 5px 0;
  gap: 4px;
}

.section-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.section-title {
  font-size: 15px;
  font-weight: 600;
  color: #1d2129;
}

.l1-row {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
  margin-bottom: 12px;
}

.l1-chip {
  background: #f7f8fa;
  border-radius: 10px;
  padding: 10px 8px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
}

.l1-val {
  font-size: 15px;
  color: #1d2129;
}

.l1-sub {
  font-size: 11px;
  color: #86909c;
}

.alloc-list {
  display: flex;
  flex-direction: column;
}

.alloc-row {
  padding: 10px 0;
  border-top: 1px solid #f2f3f5;
}

.alloc-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}

.alloc-name {
  font-size: 13px;
  font-weight: 500;
  color: #1d2129;
}

.alloc-nums {
  display: flex;
  align-items: center;
  gap: 5px;
}

.alloc-cur {
  font-size: 13px;
  color: #1d2129;
  font-variant-numeric: tabular-nums;
}

.dev-pill {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 99px;
  font-weight: 500;
}

.dev-tag--red {
  background: #fff1f0;
  color: #cf1322;
}

.dev-tag--orange {
  background: #fff7e6;
  color: #d46b08;
}

.dev-tag--muted {
  background: #f2f3f5;
  color: #4e5969;
}

.alloc-track {
  position: relative;
  height: 6px;
  background: #f0f2f5;
  border-radius: 99px;
  overflow: visible;
}

.alloc-fill {
  height: 100%;
  border-radius: 99px;
  transition: width 0.25s ease;
}

.alloc-target-tick {
  position: absolute;
  top: -2px;
  width: 2px;
  height: 10px;
  background: #4e5969;
  border-radius: 1px;
  transform: translateX(-1px);
}

.alloc-footer {
  display: flex;
  justify-content: space-between;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid #f2f3f5;
}

.cmb-today-tag {
  display: inline-block;
  width: fit-content;
  padding: 1px 5px;
  border-radius: 4px;
  background: #fff3e6;
  color: #d47a1c;
  font-size: 11px;
  line-height: 1.3;
}

.cmb-hero-today-pill {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(255, 255, 255, 0.22);
  color: #fff;
}

.fund-name-wrap {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.fund-title {
  font-size: 15px;
  font-weight: 600;
  color: #1d2129;
}

.fund-grid {
  display: grid;
  grid-template-columns: 1fr 1fr 1.2fr;
  gap: 8px;
}

.fund-col {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}

.fund-col--right {
  text-align: right;
}

.list-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 10px 0;
  border-top: 1px solid #f2f3f5;
}

.list-info {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.row-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: #1d2129;
}

.rule-empty {
  line-height: 1.5;
}

.milestone-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.ctrl-item {
  display: flex;
  align-items: center;
  gap: 6px;
}

.mini-input {
  width: 70px;
  padding: 4px 8px;
  border: 1px solid #e5e6eb;
  border-radius: 6px;
  font-size: 12px;
  background: #fff;
}

.milestone-list {
  display: flex;
  flex-direction: column;
}

.milestone-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 0;
  border-top: 1px solid #f2f3f5;
}

.milestone-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.milestone-pct {
  font-size: 12px;
  color: #df4244;
  font-weight: 500;
}

.fund-actions {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}

.muted {
  color: #86909c;
}

.small {
  font-size: 12px;
}

.dialog-pad {
  padding: 12px;
}

.reconcile-shell {
  display: flex;
  flex-direction: column;
  height: 84vh;
  max-height: 84vh;
  background: #f5f6f8;
}

.reconcile-header {
  background: #ffffff;
  padding: 16px 40px 12px 16px;
  border-bottom: 1px solid #f2f3f5;
  flex-shrink: 0;
}

.reconcile-title {
  font-size: 16px;
  font-weight: 700;
  color: #1d2129;
  margin-bottom: 4px;
}

.reconcile-body {
  flex: 1;
  overflow-y: auto;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.upload-dropzone {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 16px 12px;
  border-radius: 12px;
  border: 1.5px dashed #f3b5b5;
  background: linear-gradient(180deg, #fff7f6 0%, #ffffff 100%);
  text-align: center;
  cursor: pointer;
}

.sr-only-input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  overflow: hidden;
  pointer-events: none;
}

.upload-main-text {
  font-size: 13px;
  font-weight: 600;
  color: #1d2129;
}

.upload-sub-text {
  font-size: 11px;
  color: #86909c;
}

.mode-switch {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  background: #ebedf0;
  padding: 3px;
  border-radius: 10px;
}

.mode-pill {
  border: none;
  background: transparent;
  padding: 7px 8px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 500;
  color: #4e5969;
}

.mode-pill.active {
  background: #ffffff;
  color: #df4244;
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.06);
}

.reconcile-ok-banner {
  background: #edf9f3;
  color: #008a5b;
  padding: 9px 12px;
  border-radius: 10px;
  font-size: 12px;
  line-height: 1.45;
}

.reconcile-cards {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.reconcile-fund-card {
  background: #ffffff;
  border-radius: 12px;
  padding: 12px;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.03);
}

.reconcile-fund-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.reconcile-fund-name {
  font-size: 13px;
  font-weight: 600;
  color: #1d2129;
}

.pill-ok {
  font-size: 10px;
  padding: 2px 7px;
  border-radius: 99px;
  background: #edf9f3;
  color: #00a870;
  font-weight: 600;
  flex-shrink: 0;
}

.reconcile-input-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.reconcile-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.reconcile-input {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 10px;
  border: 1px solid #e5e6eb;
  border-radius: 8px;
  font-size: 13px;
  color: #1d2129;
  background: #fafbfc;
  font-variant-numeric: tabular-nums;
}

.reconcile-footer {
  background: #ffffff;
  padding: 10px 14px 16px;
  border-top: 1px solid #f2f3f5;
  flex-shrink: 0;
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

.center-loading {
  margin-top: 48px;
}

.hidden-funds-toggle {
  display: block;
  width: 100%;
  margin-top: 10px;
  padding: 9px 12px;
  border: 1px dashed #e5e6eb;
  border-radius: 10px;
  background: #fafbfc;
  color: #4e5969;
  font-size: 12px;
  text-align: center;
}

.dca-ai-hint {
  margin: 0 12px 10px;
  padding: 6px 10px;
  border-radius: 8px;
  background: #fff7f6;
  color: #86909c;
  text-align: center;
}

.dca-import-check {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.dca-native-checkbox {
  width: 16px;
  height: 16px;
  accent-color: #df4244;
  flex-shrink: 0;
}

.modern-sheet {
  padding: 18px 16px 22px;
  max-height: 82vh;
  overflow-y: auto;
  background: #ffffff;
}

.modern-sheet-title {
  font-size: 17px;
  font-weight: 700;
  color: #1d2129;
  margin-bottom: 12px;
}

.sheet-field {
  margin-bottom: 14px;
}

.sheet-label {
  font-size: 12px;
  font-weight: 600;
  color: #4e5969;
  margin-bottom: 6px;
}

.sheet-label-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}

.sheet-select,
.sheet-input {
  width: 100%;
  box-sizing: border-box;
  height: 40px;
  padding: 0 12px;
  border: 1px solid #e5e6eb;
  border-radius: 10px;
  font-size: 14px;
  color: #1d2129;
  background: #f7f8fa;
}

.freq-pills {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
}

.freq-pill {
  height: 36px;
  border-radius: 10px;
  border: 1px solid #e5e6eb;
  background: #f7f8fa;
  color: #4e5969;
  font-size: 13px;
  font-weight: 500;
}

.freq-pill.active {
  border-color: #df4244;
  background: #fff1f0;
  color: #df4244;
  font-weight: 600;
}

.amount-box {
  display: flex;
  align-items: center;
  height: 48px;
  padding: 0 12px;
  border: 1.5px solid #f3b5b5;
  border-radius: 12px;
  background: #fffafa;
}

.amount-prefix {
  font-size: 20px;
  font-weight: 700;
  color: #df4244;
  margin-right: 6px;
}

.amount-input {
  width: 100%;
  border: none;
  outline: none;
  background: transparent;
  font-size: 22px;
  font-weight: 700;
  color: #1d2129;
  font-variant-numeric: tabular-nums;
}

.preset-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}

.preset-chip {
  padding: 5px 12px;
  border-radius: 99px;
  border: 1px solid #e5e6eb;
  background: #f7f8fa;
  color: #4e5969;
  font-size: 12px;
}

.preset-chip.active {
  border-color: #df4244;
  background: #df4244;
  color: #ffffff;
  font-weight: 600;
}

.custom-group-box {
  padding: 10px;
  margin-bottom: 14px;
  border-radius: 10px;
  background: #f7f8fa;
  border: 1px solid #ebedf0;
}

.custom-group-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.sheet-submit-btn {
  margin-top: 6px;
  height: 44px;
  font-size: 15px;
  font-weight: 600;
}
</style>
