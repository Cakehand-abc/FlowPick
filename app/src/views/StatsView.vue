<script setup lang="ts">
import * as echarts from 'echarts'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'

import {
  fetchBudgetsApi,
  fetchMonthlyStatsApi,
  fetchTrendStatsApi,
  type BudgetProgressOut,
  type MonthlyStatsResponse,
  type TrendMonthPoint,
} from '@/api/analytics'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { formatYearMonthTitle, getBudgetColor, toShanghaiDateKey } from '@/utils/formatters'
import { resolveCategoryIcon } from '@/utils/icons'
import { formatCents } from '@/utils/money'

const router = useRouter()
const store = useBookkeepingStore()

const loading = ref(false)
const monthlyStats = ref<MonthlyStatsResponse | null>(null)
const trendItems = ref<TrendMonthPoint[]>([])
const totalBudget = ref<BudgetProgressOut | null>(null)
const pieType = ref<'expense' | 'income'>('expense')
const dailyMode = ref<'daily' | 'cumulative'>('daily')

const pieEl = ref<HTMLElement | null>(null)
const dailyEl = ref<HTMLElement | null>(null)
const trendEl = ref<HTMLElement | null>(null)

let pieChart: echarts.ECharts | null = null
let dailyChart: echarts.ECharts | null = null
let trendChart: echarts.ECharts | null = null
let reqSeq = 0

const formattedMonthTitle = computed(() => formatYearMonthTitle(store.yearMonth))

const activeCategoryList = computed(() => {
  if (!monthlyStats.value) {
    return []
  }
  return pieType.value === 'expense'
    ? monthlyStats.value.expense_by_category
    : monthlyStats.value.income_by_category
})

function renderPieChart(): void {
  if (!pieEl.value) {
    return
  }
  if (!pieChart) {
    pieChart = echarts.init(pieEl.value)
  }
  const data = activeCategoryList.value.map((item) => ({
    name: item.category_name,
    value: item.amount_cents / 100,
    itemStyle: { color: resolveCategoryIcon(item.category_icon, item.category_name).color },
  }))
  pieChart.setOption({
    tooltip: { trigger: 'item', formatter: '{b}: ¥{c} ({d}%)' },
    series: [
      {
        type: 'pie',
        radius: ['42%', '70%'],
        avoidLabelOverlap: true,
        label: { formatter: '{b}\n{d}%', fontSize: 11 },
        data: data.length > 0 ? data : [{ name: '暂无数据', value: 0, itemStyle: { color: '#e5e6eb' } }],
      },
    ],
  })
}

function renderDailyChart(): void {
  if (!dailyEl.value || !monthlyStats.value) {
    return
  }
  if (!dailyChart) {
    dailyChart = echarts.init(dailyEl.value)
    dailyChart.getZr().on('click', (params) => {
      if (!params.target) {
        dailyChart?.dispatchAction({ type: 'hideTip' })
      }
    })
  }
  const todayKey = toShanghaiDateKey(new Date().toISOString())
  const currentYm = todayKey.slice(0, 7)
  const rawSeries = monthlyStats.value.daily_series
  const filteredSeries =
    store.yearMonth === currentYm
      ? rawSeries.filter((d) => d.date <= todayKey)
      : rawSeries
  const seriesData = filteredSeries.length > 0 ? filteredSeries : rawSeries

  const days = seriesData.map((d) => `${Number(d.date.slice(8))}日`)
  const values: number[] = []
  let runningCents = 0
  for (const d of seriesData) {
    if (dailyMode.value === 'cumulative') {
      runningCents += d.expense_cents
      values.push(Number((runningCents / 100).toFixed(2)))
    } else {
      values.push(d.expense_cents / 100)
    }
  }

  dailyChart.setOption(
    {
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'line', lineStyle: { color: '#1677ff', type: 'dashed' } },
        valueFormatter: (v: unknown) => `¥${Number(v ?? 0).toFixed(2)}`,
      },
      grid: { left: 42, right: 14, top: 16, bottom: 24 },
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: days,
        axisLine: { lineStyle: { color: '#e5e6eb' } },
        axisTick: { show: false },
        axisLabel: { fontSize: 10, color: '#86909c', hideOverlap: true },
      },
      yAxis: {
        type: 'value',
        axisLabel: { fontSize: 10, color: '#86909c' },
        splitLine: { lineStyle: { type: 'dashed', color: '#f0f2f5' } },
      },
      series: [
        {
          name: dailyMode.value === 'cumulative' ? '累计支出' : '当日支出',
          type: 'line',
          smooth: false,
          showSymbol: false,
          symbol: 'circle',
          symbolSize: 6,
          data: values,
          lineStyle: { width: 2, color: '#1677ff' },
          itemStyle: { color: '#1677ff' },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: 'rgba(22, 119, 255, 0.22)' },
              { offset: 1, color: 'rgba(22, 119, 255, 0.01)' },
            ]),
          },
        },
      ],
    },
    true,
  )
}

function renderTrendChart(): void {
  if (!trendEl.value) {
    return
  }
  if (!trendChart) {
    trendChart = echarts.init(trendEl.value)
    trendChart.getZr().on('click', (params) => {
      if (!params.target) {
        trendChart?.dispatchAction({ type: 'hideTip' })
      }
    })
  }
  const labels = trendItems.value.map((i) => i.year_month.slice(2))
  const expenses = trendItems.value.map((i) => i.expense_cents / 100)
  trendChart.setOption({
    tooltip: { trigger: 'axis' },
    legend: { data: ['支出'], top: 0, textStyle: { fontSize: 11 } },
    grid: { left: 44, right: 12, top: 28, bottom: 24 },
    xAxis: { type: 'category', data: labels, axisLabel: { fontSize: 10 } },
    yAxis: { type: 'value', axisLabel: { fontSize: 10 } },
    series: [
      {
        name: '支出',
        type: 'bar',
        barMaxWidth: 26,
        data: expenses,
        itemStyle: { color: '#1677ff', borderRadius: [6, 6, 0, 0] },
      },
    ],
  })
}

function handleStatsOutsideTap(evt: Event): void {
  const t = evt.target as Node | null
  if (t && pieEl.value && !pieEl.value.contains(t)) {
    pieChart?.dispatchAction({ type: 'hideTip' })
  }
  if (t && dailyEl.value && !dailyEl.value.contains(t)) {
    dailyChart?.dispatchAction({ type: 'hideTip' })
  }
  if (t && trendEl.value && !trendEl.value.contains(t)) {
    trendChart?.dispatchAction({ type: 'hideTip' })
  }
}

async function loadStats(): Promise<boolean> {
  const currentSeq = ++reqSeq
  loading.value = true
  try {
    const [mRes, tRes, bRes] = await Promise.all([
      fetchMonthlyStatsApi(store.yearMonth),
      fetchTrendStatsApi(store.yearMonth, 6),
      fetchBudgetsApi(store.yearMonth),
    ])
    if (currentSeq !== reqSeq) {
      return true
    }
    monthlyStats.value = mRes
    trendItems.value = tRes.items
    totalBudget.value = bRes.total_budget
    await nextTick()
    renderPieChart()
    renderDailyChart()
    renderTrendChart()
    return true
  } catch {
    if (currentSeq === reqSeq) {
      showToast('加载统计数据失败')
    }
    return false
  } finally {
    if (currentSeq === reqSeq) {
      loading.value = false
    }
  }
}

async function handleChangeMonth(delta: number): Promise<void> {
  store.stepYearMonth(delta)
  const ok = await loadStats()
  if (!ok) {
    store.stepYearMonth(-delta)
  }
}

function handleResize(): void {
  pieChart?.resize()
  dailyChart?.resize()
  trendChart?.resize()
}

watch(pieType, () => {
  renderPieChart()
})

watch(dailyMode, () => {
  renderDailyChart()
})

onMounted(async () => {
  window.addEventListener('resize', handleResize)
  await loadStats()
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', handleResize)
  pieChart?.dispose()
  dailyChart?.dispose()
  trendChart?.dispose()
  pieChart = null
  dailyChart = null
  trendChart = null
})
</script>

<template>
  <div class="fp-page stats-page" @click="handleStatsOutsideTap">
    <div class="month-bar">
      <van-button size="mini" icon="arrow-left" round @click="handleChangeMonth(-1)" />
      <span class="month-title">{{ formattedMonthTitle }}</span>
      <van-button size="mini" icon="arrow" round @click="handleChangeMonth(1)" />
    </div>

    <div class="stats-summary">
      <div class="stat-box">
        <div class="stat-label">本月支出</div>
        <div class="stat-val">¥ {{ formatCents(monthlyStats?.total_expense_cents ?? 0) }}</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">本月收入</div>
        <div class="stat-val stat-val--green">
          ¥ {{ formatCents(monthlyStats?.total_income_cents ?? 0) }}
        </div>
      </div>
      <div class="stat-box">
        <div class="stat-label">月结余</div>
        <div class="stat-val">¥ {{ formatCents(monthlyStats?.net_cents ?? 0) }}</div>
      </div>
    </div>

    <div class="card" @click="router.push('/manage/budgets')">
      <div class="card-head">
        <span class="card-title">月度总预算</span>
        <span class="card-link">{{ totalBudget ? '管理预算 ›' : '点击设置 ›' }}</span>
      </div>
      <template v-if="totalBudget">
        <div class="budget-nums">
          <span>已花 ¥{{ formatCents(totalBudget.spent_cents) }}</span>
          <span>总额 ¥{{ formatCents(totalBudget.limit_cents) }}</span>
        </div>
        <van-progress
          :percentage="Math.min(100, totalBudget.usage_percent)"
          :color="getBudgetColor(totalBudget.status)"
          :pivot-text="`${totalBudget.usage_percent}%`"
          stroke-width="8"
          style="margin-top: 10px"
        />
        <div class="budget-hint" :style="{ color: getBudgetColor(totalBudget.status) }">
          {{
            totalBudget.status === 'exceeded'
              ? `已超支 ¥${formatCents(Math.abs(totalBudget.remaining_cents))}`
              : totalBudget.status === 'warning'
                ? `预警：剩余 ¥${formatCents(totalBudget.remaining_cents)}`
                : `剩余可用 ¥${formatCents(totalBudget.remaining_cents)}`
          }}
        </div>
      </template>
      <div v-else class="budget-empty">暂未设置本月总预算，点击前往配置</div>
    </div>

    <div class="card">
      <div class="card-head">
        <span class="card-title">分类占比</span>
        <van-tabs v-model:active="pieType" type="card" shrink>
          <van-tab title="支出" name="expense" />
          <van-tab title="收入" name="income" />
        </van-tabs>
      </div>
      <div ref="pieEl" class="chart-box" />
      <van-cell-group v-if="activeCategoryList.length > 0" :border="false">
        <van-cell
          v-for="item in activeCategoryList"
          :key="`${item.category_id ?? 'none'}-${item.category_name}`"
          :title="`${item.category_name} (${item.tx_count}笔)`"
          :value="`¥ ${formatCents(item.amount_cents)} · ${(item.ratio_bp / 100).toFixed(1)}%`"
        >
          <template #icon>
            <van-icon
              :name="resolveCategoryIcon(item.category_icon, item.category_name).icon"
              :color="resolveCategoryIcon(item.category_icon, item.category_name).color"
              size="18"
              style="margin-right: 8px"
            />
          </template>
        </van-cell>
      </van-cell-group>
    </div>

    <div class="card">
      <div class="card-head">
        <span class="card-title">每日支出走势</span>
        <van-tabs v-model:active="dailyMode" type="card" shrink>
          <van-tab title="每日" name="daily" />
          <van-tab title="累计" name="cumulative" />
        </van-tabs>
      </div>
      <div ref="dailyEl" class="chart-box" />
    </div>

    <div class="card">
      <div class="card-head">
        <span class="card-title">近 6 个月支出趋势</span>
      </div>
      <div ref="trendEl" class="chart-box" />
    </div>
  </div>
</template>

<style scoped>
.stats-page {
  padding-bottom: 80px;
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
}

.stats-summary {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
}

.stat-box {
  background: #ffffff;
  border-radius: 12px;
  padding: 12px 10px;
  text-align: center;
}

.stat-label {
  font-size: 12px;
  color: #86909c;
}

.stat-val {
  font-size: 15px;
  font-weight: 700;
  color: #1d2129;
  margin-top: 4px;
}

.stat-val--green {
  color: #00b42a;
}

.card {
  background: #ffffff;
  border-radius: 14px;
  padding: 14px;
  margin-top: 12px;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.card-title {
  font-size: 15px;
  font-weight: 600;
  color: #1d2129;
}

.card-link {
  font-size: 12px;
  color: #1677ff;
}

.budget-nums {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #4e5969;
}

.budget-hint {
  font-size: 12px;
  margin-top: 6px;
}

.budget-empty {
  font-size: 13px;
  color: #86909c;
}

.chart-box {
  width: 100%;
  height: 220px;
}
</style>
