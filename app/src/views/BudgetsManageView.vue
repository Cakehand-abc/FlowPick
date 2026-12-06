<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'

import {
  deleteBudgetApi,
  fetchBudgetsApi,
  upsertBudgetApi,
  type BudgetProgressOut,
} from '@/api/analytics'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { formatYearMonthTitle, getBudgetColor } from '@/utils/formatters'
import { resolveCategoryIcon } from '@/utils/icons'
import { formatCents, yuanToCents } from '@/utils/money'

const router = useRouter()
const store = useBookkeepingStore()

const totalBudget = ref<BudgetProgressOut | null>(null)
const categoryBudgets = ref<BudgetProgressOut[]>([])
const totalLimitInput = ref('')
const totalRecurring = ref(true)

const showCatModal = ref(false)
const selectedCatId = ref<number | null>(null)
const catLimitInput = ref('')
const catRecurring = ref(true)

const formattedMonthTitle = computed(() => formatYearMonthTitle(store.yearMonth))

async function loadBudgets(): Promise<boolean> {
  try {
    const res = await fetchBudgetsApi(store.yearMonth)
    totalBudget.value = res.total_budget
    categoryBudgets.value = res.category_budgets
    totalLimitInput.value = res.total_budget ? formatCents(res.total_budget.limit_cents) : ''
    return true
  } catch {
    showToast('加载预算失败')
    return false
  }
}

async function handleChangeMonth(delta: number): Promise<void> {
  store.stepYearMonth(delta)
  const ok = await loadBudgets()
  if (!ok) {
    store.stepYearMonth(-delta)
  }
}

async function saveTotalBudget(): Promise<void> {
  const raw = totalLimitInput.value.trim()
  if (!raw) {
    showToast('请输入总预算金额')
    return
  }
  let cents: number
  try {
    cents = yuanToCents(raw)
  } catch {
    showToast('金额格式无效或超出上限')
    return
  }
  try {
    await upsertBudgetApi({
      year_month: totalRecurring.value ? 'default' : store.yearMonth,
      category_id: null,
      limit_cents: cents,
    })
    showToast('已保存本月总预算')
    await loadBudgets()
  } catch {
    showToast('保存失败，请检查网络')
  }
}

async function removeBudget(id: number): Promise<void> {
  try {
    await deleteBudgetApi(id)
    showToast('已删除预算')
    await loadBudgets()
  } catch {
    showToast('删除失败')
  }
}

function openCatModal(): void {
  selectedCatId.value = store.expenseCategories[0]?.id ?? null
  catLimitInput.value = ''
  showCatModal.value = true
}

async function saveCategoryBudget(): Promise<void> {
  if (selectedCatId.value === null || !catLimitInput.value.trim()) {
    showToast('请选择分类并输入金额')
    return
  }
  let cents: number
  try {
    cents = yuanToCents(catLimitInput.value.trim())
  } catch {
    showToast('金额格式无效或超出上限')
    return
  }
  try {
    await upsertBudgetApi({
      year_month: catRecurring.value ? 'default' : store.yearMonth,
      category_id: selectedCatId.value,
      limit_cents: cents,
    })
    showCatModal.value = false
    showToast('已保存分类预算')
    await loadBudgets()
  } catch {
    showToast('保存失败，请检查网络')
  }
}

onMounted(async () => {
  if (store.categories.length === 0) {
    await store.loadCategories()
  }
  await loadBudgets()
})
</script>

<template>
  <div class="manage-page">
    <van-nav-bar title="预算管理" left-arrow @click-left="router.back()" />

    <div class="month-bar">
      <van-button size="mini" icon="arrow-left" round @click="handleChangeMonth(-1)" />
      <span class="month-title">{{ formattedMonthTitle }}</span>
      <van-button size="mini" icon="arrow" round @click="handleChangeMonth(1)" />
    </div>

    <van-cell-group inset title="本月总预算">
      <van-field v-model="totalLimitInput" label="预算金额(元)" placeholder="如：3000.00" />
      <van-cell title="每月固定生效">
        <template #right-icon>
          <van-switch v-model="totalRecurring" size="20" />
        </template>
      </van-cell>
      <div style="padding: 10px 16px; display: flex; gap: 8px">
        <van-button type="primary" size="small" block round @click="saveTotalBudget">
          保存总预算
        </van-button>
        <van-button
          v-if="totalBudget"
          type="danger"
          plain
          size="small"
          round
          @click="removeBudget(totalBudget.id)"
        >
          清除
        </van-button>
      </div>
      <div v-if="totalBudget" style="padding: 0 16px 14px">
        <van-progress
          :percentage="Math.min(100, totalBudget.usage_percent)"
          :color="getBudgetColor(totalBudget.status)"
          :pivot-text="`${totalBudget.usage_percent}%`"
          stroke-width="8"
        />
      </div>
    </van-cell-group>

    <div class="section-head">
      <span>分类预算</span>
      <van-button size="mini" type="primary" plain round @click="openCatModal">
        + 添加分类预算
      </van-button>
    </div>

    <van-cell-group inset>
      <van-cell
        v-for="item in categoryBudgets"
        :key="item.id"
        :label="`已花 ¥${formatCents(item.spent_cents)} / 上限 ¥${formatCents(item.limit_cents)} (${item.usage_percent}%)`"
      >
        <template #title>
          <span>{{ item.category_name ?? '分类' }}</span>
          <van-tag v-if="item.is_recurring" type="primary" plain style="margin-left: 6px">
            每月固定
          </van-tag>
        </template>
        <template #icon>
          <van-icon
            :name="resolveCategoryIcon(item.category_icon, item.category_name).icon"
            :color="resolveCategoryIcon(item.category_icon, item.category_name).color"
            size="20"
            style="margin-right: 10px"
          />
        </template>
        <template #right-icon>
          <van-button size="mini" plain type="danger" @click="removeBudget(item.id)">
            删除
          </van-button>
        </template>
      </van-cell>
      <van-empty v-if="categoryBudgets.length === 0" description="暂无分类预算" />
    </van-cell-group>

    <van-popup v-model:show="showCatModal" position="bottom" round>
      <div class="form-sheet">
        <div class="form-title">设置支出分类预算</div>
        <van-cell-group inset>
          <van-field label="选择分类">
            <template #input>
              <div class="cat-pills">
                <van-tag
                  v-for="cat in store.expenseCategories"
                  :key="cat.id"
                  :type="selectedCatId === cat.id ? 'primary' : 'default'"
                  size="medium"
                  style="cursor: pointer"
                  @click="selectedCatId = cat.id"
                >
                  {{ cat.name }}
                </van-tag>
              </div>
            </template>
          </van-field>
          <van-field v-model="catLimitInput" label="预算(元)" placeholder="如：800.00" />
          <van-cell title="每月固定生效">
            <template #right-icon>
              <van-switch v-model="catRecurring" size="20" />
            </template>
          </van-cell>
        </van-cell-group>
        <div style="padding: 16px">
          <van-button type="primary" block round @click="saveCategoryBudget">保存</van-button>
        </div>
      </div>
    </van-popup>
  </div>
</template>

<style scoped>
.manage-page {
  min-height: 100vh;
  background: #f7f8fa;
  padding-bottom: 24px;
}

.month-bar {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 16px;
  padding: 12px 0;
}

.month-title {
  font-size: 15px;
  font-weight: 600;
}

.section-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 16px 16px 8px;
  font-size: 13px;
  color: #4e5969;
}

.form-sheet {
  padding: 16px 0 20px;
}

.form-title {
  text-align: center;
  font-size: 16px;
  font-weight: 600;
  margin-bottom: 12px;
}

.cat-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
</style>
