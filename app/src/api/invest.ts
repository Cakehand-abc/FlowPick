import { apiClient as http } from './client'

export interface InvestConfig {
  cold_start_min_aum_cents: number
  rebalance_min_aum_cents: number
  weight_deviation_bp: number
  min_trade_amount_cents: number
  min_sell_amount_cents?: number
  qdii_sell_buffer_bp?: number
  monthly_trading_days: number
  annual_check_mmdd: string
}

export interface L1Metric {
  asset_class: string
  target_weight_bp: number
  current_weight_bp: number
  deviation_bp: number
  effective_value_cents: number
}

export interface L2Metric {
  group_id: number
  asset_class: string
  code: string
  name: string
  target_weight_bp: number
  current_weight_bp: number
  deviation_bp: number
  effective_value_cents: number
  target_value_cents: number
  sellable_free_value_cents: number
  is_qdii?: boolean
  upper_threshold_bp?: number
  lower_threshold_bp?: number
}

export interface InvestFundItem {
  id: number
  group_id: number | null
  group_code: string
  account_id?: string
  fund_code: string
  fund_name: string
  buy_fee_bp: number
  annual_fee_bp: number
  daily_purchase_limit_cents: number | null
  free_redemption_days: number
  settle_days: number
  buy_priority?: number
  sell_priority?: number
  ai_exposure_bp: number
  status: 'ACTIVE' | 'LEGACY_HOLD'
  dividend_mode?: 'REINVEST' | 'CASH'
  latest_nav_1e4: number
  latest_nav_date: string | null
  confirmed_shares_1e2: number
  effective_value_cents: number
  sellable_free_value_cents: number
  pending_buy_cents: number
  pending_sell_cents: number
  cost_cents: number
  unrealized_pnl_cents: number
  unrealized_pnl_bp: number
  daily_pnl_cents?: number | null
  daily_return_bp?: number | null
  daily_pnl_is_today?: boolean
  prev_nav_date?: string | null
}

export interface StrategyRuleItem {
  id: number
  fund_id: number
  fund_code: string
  fund_name: string
  rule_type: 'TAKE_PROFIT' | 'BUY_DIP'
  trigger_return_bp: number
  action_mode: 'PERCENT' | 'FIXED_CENTS'
  action_value: number
  note: string
  is_active: boolean
  current_return_bp: number
  triggered: boolean
  trigger_message: string
}

export interface TradeInstruction {
  action: 'BUY' | 'SELL'
  group_id: number
  group_code: string
  fund_id: number
  fund_code: string
  fund_name: string
  account_id?: string
  amount_cents: number
  split_days: number | null
  reason: string
  execution_note: string
}

export interface ComparisonRow {
  group_id: number
  code: string
  name: string
  before_value_cents: number
  delta_cents: number
  after_value_cents: number
  before_weight_bp: number
  after_weight_bp: number
  target_weight_bp: number
}

export interface RebalancePlan {
  mode: string
  summary: string
  instructions: TradeInstruction[]
  park_cash_cents: number
  new_cash_cents: number
  total_aum_before_cents: number
  total_aum_after_cents: number
  notes: string[]
  comparison_rows: ComparisonRow[]
}

export interface CashBucketItem {
  id: number
  name: string
  bucket_type: 'SHORT_TERM_BUDGET' | 'EMERGENCY_RESERVE'
  current_cents: number
  target_cents: number
  maturity_date: string | null
  liquidity_note: string
}

export interface DcaScheduleItem {
  id: number
  fund_id: number
  amount_cents: number
  frequency: 'TRADING_DAILY' | 'BIWEEKLY' | 'MONTHLY_DAYS'
  anchor_date: string | null
  schedule_days: number[]
  match_keyword: string
  is_active: boolean
}

export interface MilestoneItem {
  target_cents: number
  progress_bp: number
  reached: boolean
  months_needed: number | null
  estimated_year_month: string | null
  projected_value_cents: number
  principal_cents: number
  compound_gain_cents: number
}

export interface MilestoneSimulateResponse {
  current_aum_cents: number
  annual_return_bp: number
  items: MilestoneItem[]
}

export interface DcaSuggestItem {
  fund_id: number
  fund_code: string
  fund_name: string
  group_code: string
  recommended_frequency: 'TRADING_DAILY' | 'BIWEEKLY' | 'MONTHLY_DAYS'
  suggested_amount_cents: number
  monthly_equivalent_cents: number
  note: string
}

export interface DcaSuggestResponse {
  monthly_budget_cents: number
  items: DcaSuggestItem[]
  warnings: string[]
}

export interface InvestOverview {
  config: InvestConfig
  total_active_aum_cents: number
  legacy_ignored_aum_cents: number
  total_cost_cents: number
  total_unrealized_pnl_cents: number
  total_daily_pnl_cents?: number
  total_daily_pnl_is_today?: boolean
  ai_penetration_bp: number
  recent_failed_dca_count: number
  l1_metrics: L1Metric[]
  l2_metrics: L2Metric[]
  funds: InvestFundItem[]
  cash_buckets: CashBucketItem[]
  strategy_rules: StrategyRuleItem[]
  default_plan: RebalancePlan
}

export interface ReconcileDiffItem {
  fund_id: number | null
  fund_code: string | null
  fund_name: string
  book_shares_1e2: number
  actual_shares_1e2: number
  diff_shares_1e2: number
  actual_value_cents?: number | null
  actual_cost_cents?: number | null
  matched: boolean
  auto_created?: boolean
}

export interface DcaScreenshotItemOut {
  fund_id: number | null
  fund_code: string | null
  fund_name: string
  auto_created: boolean
  amount_cents: number
  frequency: 'TRADING_DAILY' | 'BIWEEKLY' | 'MONTHLY_DAYS'
  anchor_date: string | null
  schedule_days: number[]
  match_keyword: string
  existing_schedule_id: number | null
  raw_freq_text: string
}

export interface DcaImportCommitItem {
  fund_id: number
  amount_cents: number
  frequency: 'TRADING_DAILY' | 'BIWEEKLY' | 'MONTHLY_DAYS'
  anchor_date?: string | null
  schedule_days: number[]
  match_keyword?: string
}

export function formatCents(cents: number): string {
  return (cents / 100).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}

export function formatBp(bp: number): string {
  return `${(bp / 100).toFixed(2)}%`
}

export async function fetchInvestOverview(): Promise<InvestOverview> {
  const { data } = await http.get<InvestOverview>('/api/v1/invest/overview')
  return data
}

export async function evaluateRebalance(newCashCents: number): Promise<RebalancePlan> {
  const { data } = await http.post<RebalancePlan>('/api/v1/invest/evaluate', {
    new_cash_cents: newCashCents,
  })
  return data
}

export async function syncInvestNav(): Promise<{
  total_funds: number
  synced_count: number
  settled_buy_count: number
  settled_sell_count: number
}> {
  const { data } = await http.post('/api/v1/invest/sync/nav', undefined, { timeout: 25000 })
  return data
}

export async function createManualTrade(payload: {
  action: 'BUY' | 'SELL'
  fund_id: number
  amount_cents: number
  already_confirmed?: boolean
  shares_1e2?: number
  source?: 'MANUAL' | 'REBALANCE'
}): Promise<void> {
  await http.post('/api/v1/invest/trades/manual', payload)
}

export async function updateInvestConfig(payload: Partial<InvestConfig>): Promise<InvestConfig> {
  const { data } = await http.put<InvestConfig>('/api/v1/invest/config', payload)
  return data
}

export async function updateGroupWeights(
  weights: { group_id: number; target_weight_bp: number }[],
): Promise<void> {
  await http.put('/api/v1/invest/groups/weights', { weights })
}

export async function updateFund(
  fundId: number,
  payload: Partial<
    Pick<
      InvestFundItem,
      | 'daily_purchase_limit_cents'
      | 'free_redemption_days'
      | 'buy_fee_bp'
      | 'annual_fee_bp'
      | 'ai_exposure_bp'
      | 'status'
      | 'dividend_mode'
    >
  >,
): Promise<void> {
  await http.patch(`/api/v1/invest/funds/${fundId}`, payload)
}

export async function reconcileScreenshot(file: File): Promise<{ diffs: ReconcileDiffItem[] }> {
  const form = new FormData()
  form.append('file', file)
  const { data } = await http.postForm<{ diffs: ReconcileDiffItem[] }>(
    '/api/v1/invest/reconcile/screenshot',
    form,
    { timeout: 45000 },
  )
  return data
}

export async function commitReconcile(
  items: {
    fund_id: number
    actual_shares_1e2?: number | null
    actual_value_cents?: number | null
    actual_cost_cents?: number | null
  }[],
): Promise<{ adjusted_count: number }> {
  const { data } = await http.post<{ adjusted_count: number }>(
    '/api/v1/invest/reconcile/commit',
    { items },
  )
  return data
}

export async function listDcaSchedules(): Promise<DcaScheduleItem[]> {
  const { data } = await http.get<DcaScheduleItem[]>('/api/v1/invest/dca-schedules')
  return data
}

export async function createDcaSchedule(payload: {
  fund_id: number
  amount_cents: number
  frequency: 'TRADING_DAILY' | 'BIWEEKLY' | 'MONTHLY_DAYS'
  anchor_date?: string | null
  schedule_days: number[]
  match_keyword?: string
}): Promise<DcaScheduleItem> {
  const { data } = await http.post<DcaScheduleItem>('/api/v1/invest/dca-schedules', payload)
  return data
}

export async function updateDcaSchedule(
  id: number,
  payload: {
    amount_cents?: number
    frequency?: 'TRADING_DAILY' | 'BIWEEKLY' | 'MONTHLY_DAYS'
    anchor_date?: string | null
    schedule_days?: number[]
    match_keyword?: string
    is_active?: boolean
  },
): Promise<DcaScheduleItem> {
  const { data } = await http.patch<DcaScheduleItem>(`/api/v1/invest/dca-schedules/${id}`, payload)
  return data
}

export async function simulateMilestones(payload: {
  annual_return_bp: number
  monthly_contribution_cents: number
  milestones_cents?: number[]
}): Promise<MilestoneSimulateResponse> {
  const { data } = await http.post<MilestoneSimulateResponse>(
    '/api/v1/invest/milestones/simulate',
    payload,
  )
  return data
}

export async function suggestDcaSchedules(
  monthlyBudgetCents: number,
): Promise<DcaSuggestResponse> {
  const { data } = await http.post<DcaSuggestResponse>(
    '/api/v1/invest/dca-schedules/suggest',
    { monthly_budget_cents: monthlyBudgetCents },
  )
  return data
}

export async function deleteDcaSchedule(id: number): Promise<void> {
  await http.delete(`/api/v1/invest/dca-schedules/${id}`)
}

export async function importDcaScreenshot(
  file: File,
): Promise<{ items: DcaScreenshotItemOut[]; unmatched_names: string[] }> {
  const form = new FormData()
  form.append('file', file)
  const { data } = await http.postForm<{
    items: DcaScreenshotItemOut[]
    unmatched_names: string[]
  }>('/api/v1/invest/dca-schedules/import-screenshot', form, { timeout: 45000 })
  return data
}

export async function commitDcaImport(
  items: DcaImportCommitItem[],
): Promise<{ created_count: number; updated_count: number }> {
  const { data } = await http.post<{ created_count: number; updated_count: number }>(
    '/api/v1/invest/dca-schedules/import-commit',
    { items },
  )
  return data
}

export async function createInvestGroup(payload: {
  asset_class: 'EQUITY' | 'GOLD' | 'BOND'
  name: string
  target_weight_bp?: number
}): Promise<{ id: number; asset_class: string; code: string; name: string; target_weight_bp: number }> {
  const { data } = await http.post<{
    id: number
    asset_class: string
    code: string
    name: string
    target_weight_bp: number
  }>('/api/v1/invest/groups', payload)
  return data
}

export async function createCashBucket(payload: {
  name: string
  bucket_type: 'SHORT_TERM_BUDGET' | 'EMERGENCY_RESERVE'
  current_cents: number
  target_cents: number
  liquidity_note?: string
}): Promise<CashBucketItem> {
  const { data } = await http.post<CashBucketItem>('/api/v1/invest/cash-buckets', payload)
  return data
}

export async function updateCashBucket(
  id: number,
  payload: Partial<Omit<CashBucketItem, 'id'>>,
): Promise<CashBucketItem> {
  const { data } = await http.patch<CashBucketItem>(`/api/v1/invest/cash-buckets/${id}`, payload)
  return data
}

export async function deleteCashBucket(id: number): Promise<void> {
  await http.delete(`/api/v1/invest/cash-buckets/${id}`)
}

export async function createFund(payload: {
  group_id: number | null
  fund_code: string
  fund_name: string
  daily_purchase_limit_cents?: number | null
  status?: 'ACTIVE' | 'LEGACY_HOLD'
}): Promise<void> {
  await http.post('/api/v1/invest/funds', payload, { timeout: 25000 })
}

export async function deleteFund(fundId: number): Promise<void> {
  await http.delete(`/api/v1/invest/funds/${fundId}`)
}

export async function createStrategyRule(payload: {
  fund_id: number
  rule_type: 'TAKE_PROFIT' | 'BUY_DIP'
  trigger_return_bp: number
  action_mode: 'PERCENT' | 'FIXED_CENTS'
  action_value: number
  note?: string
}): Promise<StrategyRuleItem> {
  const { data } = await http.post<StrategyRuleItem>('/api/v1/invest/strategy-rules', payload)
  return data
}

export async function deleteStrategyRule(id: number): Promise<void> {
  await http.delete(`/api/v1/invest/strategy-rules/${id}`)
}
