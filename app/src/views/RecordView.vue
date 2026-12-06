<script setup lang="ts">
import axios from 'axios'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { showConfirmDialog, showToast } from 'vant'

import { fetchTransactionByIdApi, type TransactionType } from '@/api/bookkeeping'
import CalcKeypad from '@/components/CalcKeypad.vue'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { isRetryableNetworkError, useOfflineQueueStore } from '@/stores/offlineQueue'
import { notifyBudgetAlerts } from '@/utils/budgetAlerts'
import {
  centsToEditableString,
  evaluateExpressionToCents,
  hasPendingOperator,
} from '@/utils/calc'
import { resolveAccountIcon, resolveCategoryIcon } from '@/utils/icons'
import { formatCents } from '@/utils/money'
import { generateUuidV4 } from '@/utils/uuid'

const route = useRoute()
const router = useRouter()
const store = useBookkeepingStore()
const offlineStore = useOfflineQueueStore()

const editId = computed(() => {
  const raw = route.params.id
  return raw ? Number(raw) : null
})
const isEditMode = computed(() => editId.value !== null && !Number.isNaN(editId.value))

const activeType = ref<TransactionType>('expense')
const selectedCategoryId = ref<number | null>(null)
const selectedAccountId = ref<number | null>(null)
const targetAccountId = ref<number | null>(null)
const note = ref('')
const amountExpr = ref('0')
const submitting = ref(false)
const isHydrating = ref(false)
const clientTxId = ref(generateUuidV4())

const showAccountPicker = ref(false)
const pickerTarget = ref<'source' | 'target'>('source')

function toLocalDatetimeInput(isoOrDate: string | Date): string {
  const d = typeof isoOrDate === 'string' ? new Date(isoOrDate) : isoOrDate
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

const occurredAtLocal = ref<string>(toLocalDatetimeInput(new Date()))

const currentCategories = computed(() => {
  if (activeType.value === 'expense') {
    return store.expenseCategories
  }
  if (activeType.value === 'income') {
    return store.incomeCategories
  }
  return []
})

const selectedAccount = computed(
  () => store.accounts.find((a) => a.id === selectedAccountId.value) ?? null,
)
const selectedTargetAccount = computed(
  () => store.accounts.find((a) => a.id === targetAccountId.value) ?? null,
)

const showPreview = computed(() => hasPendingOperator(amountExpr.value))

const previewInfo = computed<{ text: string; isError: boolean }>(() => {
  const res = evaluateExpressionToCents(amountExpr.value)
  if (res.ok) {
    return { text: `= ¥ ${formatCents(res.cents)}`, isError: false }
  }
  return {
    text: res.reason === 'overflow' ? '超出上限' : '需大于 0',
    isError: true,
  }
})

function ensureDefaults(): void {
  if (store.accounts.length > 0 && selectedAccountId.value === null) {
    const preferred =
      store.accounts.find((a) => a.id === store.lastAccountId) ?? store.accounts[0]
    selectedAccountId.value = preferred.id
  }
  if (activeType.value === 'transfer' && store.accounts.length > 1) {
    if (targetAccountId.value === null || targetAccountId.value === selectedAccountId.value) {
      const other = store.accounts.find((a) => a.id !== selectedAccountId.value)
      targetAccountId.value = other?.id ?? null
    }
  }
  if (activeType.value !== 'transfer') {
    const list = currentCategories.value
    if (list.length > 0 && !list.some((c) => c.id === selectedCategoryId.value)) {
      selectedCategoryId.value = list[0].id
    }
  }
}

watch(activeType, () => {
  if (!isHydrating.value) {
    ensureDefaults()
  }
})

onMounted(async () => {
  if (store.accounts.length === 0 || store.categories.length === 0) {
    await Promise.all([store.loadAccounts(), store.loadCategories()])
  }

  if (isEditMode.value && editId.value !== null) {
    let existing = store.transactions.find((t) => t.id === editId.value)
    if (!existing) {
      try {
        existing = await fetchTransactionByIdApi(editId.value)
      } catch {
        showToast('未找到该流水记录')
        await router.replace('/')
        return
      }
    }
    isHydrating.value = true
    activeType.value = existing.type
    selectedAccountId.value = existing.account_id
    targetAccountId.value = existing.target_account_id
    selectedCategoryId.value = existing.category_id
    note.value = existing.note
    occurredAtLocal.value = toLocalDatetimeInput(existing.occurred_at)
    amountExpr.value = centsToEditableString(existing.amount_cents)
    await nextTick()
    isHydrating.value = false
  } else {
    ensureDefaults()
  }
})

function openAccountPicker(target: 'source' | 'target'): void {
  pickerTarget.value = target
  showAccountPicker.value = true
}

function selectAccount(accountId: number): void {
  if (pickerTarget.value === 'source') {
    selectedAccountId.value = accountId
    if (activeType.value === 'transfer' && targetAccountId.value === accountId) {
      const other = store.accounts.find((a) => a.id !== accountId)
      targetAccountId.value = other?.id ?? null
    }
  } else {
    targetAccountId.value = accountId
  }
  showAccountPicker.value = false
}

async function handleSubmit(cents: number): Promise<void> {
  if (selectedAccountId.value === null) {
    showToast('请先选择账户')
    return
  }
  if (activeType.value === 'transfer') {
    if (targetAccountId.value === null || targetAccountId.value === selectedAccountId.value) {
      showToast('请选择不同的转入账户')
      return
    }
  } else if (selectedCategoryId.value === null) {
    showToast('请选择分类')
    return
  }

  const parsedDate = new Date(occurredAtLocal.value)
  const occurredAtIso = Number.isNaN(parsedDate.getTime())
    ? new Date().toISOString()
    : parsedDate.toISOString()

  submitting.value = true
  try {
    if (isEditMode.value && editId.value !== null) {
      const updated = await store.updateTransaction(editId.value, {
        type: activeType.value,
        amount_cents: cents,
        account_id: selectedAccountId.value,
        target_account_id: activeType.value === 'transfer' ? targetAccountId.value : null,
        category_id: activeType.value === 'transfer' ? null : selectedCategoryId.value,
        occurred_at: occurredAtIso,
        note: note.value.trim(),
      })
      showToast('已更新')
      void notifyBudgetAlerts(updated.budget_alerts)
    } else {
      const created = await store.createTransaction({
        client_tx_id: clientTxId.value,
        type: activeType.value,
        amount_cents: cents,
        account_id: selectedAccountId.value,
        target_account_id: activeType.value === 'transfer' ? targetAccountId.value : null,
        category_id: activeType.value === 'transfer' ? null : selectedCategoryId.value,
        occurred_at: occurredAtIso,
        note: note.value.trim(),
      })
      showToast('已记一笔')
      void notifyBudgetAlerts(created.budget_alerts)
    }
    await router.replace('/')
  } catch (err) {
    if (!isEditMode.value && isRetryableNetworkError(err)) {
      offlineStore.enqueueTransaction({
        client_tx_id: clientTxId.value,
        type: activeType.value,
        amount_cents: cents,
        account_id: selectedAccountId.value,
        target_account_id: activeType.value === 'transfer' ? targetAccountId.value : null,
        category_id: activeType.value === 'transfer' ? null : selectedCategoryId.value,
        occurred_at: occurredAtIso,
        note: note.value.trim(),
      })
      if (axios.isAxiosError(err) && err.response?.status === 401) {
        showToast('登录已过期，账单已暂存本地队列，重新登录后自动同步')
      } else {
        showToast('当前离线，已暂存本地队列，联网后自动同步')
        await router.replace('/')
      }
    } else {
      showToast('保存失败，请检查网络或表单内容')
    }
  } finally {
    submitting.value = false
  }
}

async function handleDeleteCurrent(): Promise<void> {
  if (!isEditMode.value || editId.value === null) {
    return
  }
  try {
    await showConfirmDialog({
      title: '确认删除',
      message: '删除后将自动恢复对应账户余额，是否继续？',
    })
  } catch {
    return
  }
  try {
    await store.deleteTransaction(editId.value)
    showToast('已删除')
    await router.replace('/')
  } catch {
    showToast('删除失败，请重试')
  }
}
</script>

<template>
  <div class="record-page">
    <van-nav-bar
      :title="isEditMode ? '编辑流水' : '记一笔'"
      left-arrow
      @click-left="router.back()"
    >
      <template #right>
        <van-button
          v-if="isEditMode"
          size="mini"
          type="danger"
          plain
          @click="handleDeleteCurrent"
        >
          删除
        </van-button>
      </template>
    </van-nav-bar>

    <van-tabs v-model:active="activeType" shrink sticky>
      <van-tab title="支出" name="expense" />
      <van-tab title="收入" name="income" />
    </van-tabs>

    <div class="record-body">
      <div v-if="activeType !== 'transfer'" class="category-grid">
        <button
          v-for="cat in currentCategories"
          :key="cat.id"
          type="button"
          class="category-item"
          :class="{ 'category-item--active': selectedCategoryId === cat.id }"
          @click="selectedCategoryId = cat.id"
        >
          <div
            class="category-icon-wrap"
            :style="{
              backgroundColor:
                selectedCategoryId === cat.id
                  ? resolveCategoryIcon(cat.icon, cat.name).color
                  : '#f2f3f5',
              color:
                selectedCategoryId === cat.id
                  ? '#ffffff'
                  : resolveCategoryIcon(cat.icon, cat.name).color,
            }"
          >
            <van-icon :name="resolveCategoryIcon(cat.icon, cat.name).icon" size="22" />
          </div>
          <span class="category-label">{{ cat.name }}</span>
        </button>
      </div>

      <div v-else class="transfer-panel">
        <div class="transfer-card" @click="openAccountPicker('source')">
          <div class="transfer-label">转出账户</div>
          <div class="transfer-value">{{ selectedAccount?.name ?? '请选择' }}</div>
        </div>
        <van-icon name="exchange" size="22" color="#1677ff" />
        <div class="transfer-card" @click="openAccountPicker('target')">
          <div class="transfer-label">转入账户</div>
          <div class="transfer-value">{{ selectedTargetAccount?.name ?? '请选择' }}</div>
        </div>
      </div>
    </div>

    <div class="record-dock">
      <div class="amount-bar">
        <div class="amount-expr">{{ amountExpr }}</div>
        <div
          v-if="showPreview"
          class="amount-preview"
          :class="{ 'amount-preview--error': previewInfo.isError }"
        >
          {{ previewInfo.text }}
        </div>
      </div>

      <div class="meta-pills">
        <button type="button" class="pill-btn" @click="openAccountPicker('source')">
          <van-icon :name="resolveAccountIcon(selectedAccount?.type).icon" />
          <span>{{ selectedAccount?.name ?? '选账户' }}</span>
        </button>
        <label class="pill-btn pill-date">
          <van-icon name="clock-o" />
          <input v-model="occurredAtLocal" type="datetime-local" class="date-input" />
        </label>
      </div>

      <div class="note-row">
        <input
          v-model="note"
          type="text"
          maxlength="255"
          placeholder="写点备注（可选）"
          class="note-input"
        />
      </div>

      <CalcKeypad
        v-model="amountExpr"
        :submitting="submitting"
        @submit="handleSubmit"
        @error="(msg) => showToast(msg)"
      />
    </div>

    <van-popup v-model:show="showAccountPicker" position="bottom" round>
      <div class="picker-sheet">
        <div class="picker-title">
          {{ pickerTarget === 'source' ? '选择账户' : '选择转入账户' }}
        </div>
        <van-cell-group>
          <van-cell
            v-for="acc in store.accounts"
            :key="acc.id"
            clickable
            :title="acc.card_last4 ? `${acc.name} (尾号${acc.card_last4})` : acc.name"
            :value="`¥ ${formatCents(acc.balance_cents)}`"
            @click="selectAccount(acc.id)"
          >
            <template #icon>
              <van-icon
                :name="resolveAccountIcon(acc.type).icon"
                :color="resolveAccountIcon(acc.type).color"
                size="20"
                style="margin-right: 10px"
              />
            </template>
          </van-cell>
        </van-cell-group>
      </div>
    </van-popup>
  </div>
</template>

<style scoped>
.record-page {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  background: #f7f8fa;
}

.record-body {
  flex: 1;
  overflow-y: auto;
  padding: 12px 12px 8px;
}

.category-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px 8px;
}

.category-item {
  border: none;
  background: transparent;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  padding: 4px;
}

.category-icon-wrap {
  width: 46px;
  height: 46px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: all 0.15s ease;
}

.category-label {
  font-size: 12px;
  color: #323233;
}

.category-item--active .category-label {
  color: #1677ff;
  font-weight: 600;
}

.transfer-panel {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 16px 4px;
}

.transfer-card {
  flex: 1;
  background: #ffffff;
  border-radius: 12px;
  padding: 14px;
  text-align: center;
  cursor: pointer;
}

.transfer-label {
  font-size: 12px;
  color: #86909c;
}

.transfer-value {
  font-size: 15px;
  font-weight: 600;
  color: #1d2129;
  margin-top: 6px;
}

.record-dock {
  background: #ffffff;
  border-top: 1px solid #ebedf0;
}

.amount-bar {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  padding: 10px 14px 4px;
  gap: 8px;
}

.amount-expr {
  font-size: 26px;
  font-weight: 700;
  color: #1d2129;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.amount-preview {
  font-size: 14px;
  color: #1677ff;
  font-weight: 600;
  flex-shrink: 0;
}

.amount-preview--error {
  color: #f53f3f;
}

.meta-pills {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  overflow-x: auto;
}

.pill-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid #e5e6eb;
  background: #f7f8fa;
  font-size: 12px;
  color: #1d2129;
  cursor: pointer;
  flex-shrink: 0;
}

.date-input {
  border: none;
  background: transparent;
  font-size: 12px;
  color: #1d2129;
  outline: none;
}

.note-row {
  padding: 2px 12px 8px;
}

.note-input {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid #ebedf0;
  border-radius: 8px;
  padding: 7px 10px;
  font-size: 13px;
  background: #f7f8fa;
  outline: none;
}

.picker-sheet {
  padding: 14px 0 20px;
}

.picker-title {
  text-align: center;
  font-size: 15px;
  font-weight: 600;
  margin-bottom: 10px;
}
</style>
