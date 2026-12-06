<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'

import {
  confirmPendingApi,
  fetchEmailSyncStatusApi,
  fetchPendingListApi,
  ignorePendingApi,
  ingestPendingApi,
  triggerEmailSyncApi,
  type EmailSyncStatus,
  type PendingTransactionItem,
} from '@/api/pending'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { notifyBudgetAlerts } from '@/utils/budgetAlerts'
import { resolveCategoryIcon } from '@/utils/icons'
import { formatCents } from '@/utils/money'

const router = useRouter()
const isDev = import.meta.env.DEV
const store = useBookkeepingStore()

const items = ref<PendingTransactionItem[]>([])
const syncStatus = ref<EmailSyncStatus | null>(null)
const syncing = ref(false)
const confirmingAll = ref(false)
const showMockPopup = ref(false)
const mockSubject = ref('招商银行信用卡交易提醒')
const mockBody = ref('您尾号8848的信用卡于2026-11-30 12:30:00消费人民币38.50元，商户：瑞幸咖啡。')

const selectedAccounts = ref<Record<number, number>>({})
const selectedCategories = ref<Record<number, number | null>>({})
const editedNotes = ref<Record<number, string>>({})
const adoptNewCategory = ref<Record<number, boolean>>({})
const processingIds = ref<Record<number, boolean>>({})

function sourceBadgeText(item: PendingTransactionItem): string {
  const pct = Math.round(item.classification_confidence / 100)
  if (item.classification_source === 'user_rule') {
    return `个人规则 ${pct}%`
  }
  if (item.classification_source === 'llm_tool' || item.classification_source === 'llm_escalated') {
    return `AI ${pct}%`
  }
  if (item.classification_source === 'builtin_keyword') {
    return `内置规则 ${pct}%`
  }
  return '默认兜底'
}

function formatLocalTime(iso: string): string {
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

async function loadData(): Promise<void> {
  const [pendingRes, statusRes] = await Promise.allSettled([
    fetchPendingListApi('pending'),
    fetchEmailSyncStatusApi(),
  ])
  if (pendingRes.status === 'fulfilled') {
    items.value = pendingRes.value.items
    for (const item of pendingRes.value.items) {
      if (!selectedAccounts.value[item.id]) {
        selectedAccounts.value[item.id] =
          item.matched_account_id ?? store.accounts[0]?.id ?? 0
      }
      if (selectedCategories.value[item.id] === undefined) {
        const fallbackCat =
          item.type === 'income'
            ? store.incomeCategories[0]?.id ?? null
            : store.expenseCategories[0]?.id ?? null
        selectedCategories.value[item.id] = item.suggested_category_id ?? fallbackCat
      }
      if (editedNotes.value[item.id] === undefined) {
        editedNotes.value[item.id] = item.merchant
      }
      if (adoptNewCategory.value[item.id] === undefined) {
        adoptNewCategory.value[item.id] = false
      }
    }
  } else {
    showToast('加载待确认账单失败')
  }
  if (statusRes.status === 'fulfilled') {
    syncStatus.value = statusRes.value
  }
}

async function handleSyncNow(): Promise<void> {
  syncing.value = true
  try {
    const res = await triggerEmailSyncApi()
    showToast(`同步完成：新增 ${res.created}，合并 ${res.merged}`)
    await loadData()
  } catch {
    showToast('邮箱同步未启用或连接失败')
  } finally {
    syncing.value = false
  }
}

async function handleMockIngest(): Promise<void> {
  try {
    await ingestPendingApi({
      source: 'manual_import',
      raw_subject: mockSubject.value,
      raw_text: mockBody.value,
    })
    showMockPopup.value = false
    showToast('已模拟捕获并解析')
    await loadData()
  } catch {
    showToast('解析失败，请检查金额格式')
  }
}

async function handleConfirm(item: PendingTransactionItem): Promise<void> {
  if (processingIds.value[item.id]) {
    return
  }
  const accountId = selectedAccounts.value[item.id]
  if (!accountId) {
    showToast('请先选择入账账户')
    return
  }
  processingIds.value[item.id] = true
  try {
    const createNew = Boolean(
      adoptNewCategory.value[item.id] && item.suggested_new_category_name,
    )
    const created = await confirmPendingApi(item.id, {
      account_id: accountId,
      category_id: createNew
        ? null
        : (selectedCategories.value[item.id] ?? item.suggested_category_id),
      note: editedNotes.value[item.id] ?? item.merchant,
      create_new_category: createNew,
      new_category_name: createNew ? item.suggested_new_category_name : null,
      new_category_icon: createNew ? item.suggested_new_category_icon : null,
    })
    showToast('已确认入账')
    void notifyBudgetAlerts(created.budget_alerts)
    if (createNew) {
      await Promise.all([loadData(), store.loadAll(), store.loadCategories()])
    } else {
      await Promise.all([loadData(), store.loadAll()])
    }
  } catch {
    showToast('确认入账失败')
  } finally {
    processingIds.value[item.id] = false
  }
}

async function handleConfirmAll(): Promise<void> {
  if (items.value.length === 0 || confirmingAll.value) {
    return
  }
  confirmingAll.value = true
  let okCount = 0
  const alerts: import('@/api/bookkeeping').BudgetAlertItem[] = []
  try {
    for (const item of [...items.value]) {
      const accountId = selectedAccounts.value[item.id] ?? store.accounts[0]?.id
      if (!accountId) continue
      const createNew = Boolean(
        adoptNewCategory.value[item.id] && item.suggested_new_category_name,
      )
      try {
        const created = await confirmPendingApi(item.id, {
          account_id: accountId,
          category_id: createNew
            ? null
            : (selectedCategories.value[item.id] ?? item.suggested_category_id),
          note: editedNotes.value[item.id] ?? item.merchant,
          create_new_category: createNew,
          new_category_name: createNew ? item.suggested_new_category_name : null,
          new_category_icon: createNew ? item.suggested_new_category_icon : null,
        })
        okCount += 1
        if (created.budget_alerts?.length) {
          alerts.push(...created.budget_alerts)
        }
      } catch {
        // continue confirming others
      }
    }
    if (okCount > 0) {
      showToast(`已一键入账 ${okCount} 笔`)
      void notifyBudgetAlerts(alerts)
      await Promise.all([loadData(), store.loadAll(), store.loadCategories()])
    } else {
      showToast('没有可入账的账单，请检查账户选择')
    }
  } finally {
    confirmingAll.value = false
  }
}

async function handleIgnore(item: PendingTransactionItem): Promise<void> {
  if (processingIds.value[item.id]) {
    return
  }
  processingIds.value[item.id] = true
  try {
    await ignorePendingApi(item.id)
    showToast('已忽略')
    await loadData()
  } catch {
    showToast('操作失败')
  } finally {
    processingIds.value[item.id] = false
  }
}

onMounted(async () => {
  if (store.accounts.length === 0 || store.categories.length === 0) {
    await Promise.all([store.loadAccounts(), store.loadCategories()])
  }
  await loadData()
})
</script>

<template>
  <div class="inbox-page">
    <van-nav-bar title="待确认账单" left-arrow @click-left="router.back()" />

    <div class="toolbar">
      <van-button
        size="small"
        type="primary"
        round
        :loading="syncing"
        @click="handleSyncNow"
      >
        立即同步邮箱
      </van-button>
      <van-button
        v-if="items.length > 0"
        size="small"
        plain
        type="success"
        round
        :loading="confirmingAll"
        @click="handleConfirmAll"
      >
        一键全部入账
      </van-button>
      <van-button v-if="isDev" size="small" plain type="primary" round @click="showMockPopup = true">
        模拟银行邮件测试
      </van-button>
      <van-button size="small" plain type="primary" round to="/import/bills">
        导入微信/支付宝账单
      </van-button>
    </div>

    <div v-if="syncStatus" class="sync-hint">
      IMAP 状态：{{ syncStatus.imap_enabled ? `已启用 (${syncStatus.imap_host})` : '未启用（可在 .env 配置）' }}
      · 累计邮件捕获 {{ syncStatus.total_email_captured }} 笔
    </div>

    <van-empty v-if="items.length === 0" description="暂无待确认账单" />

    <div v-for="item in items" :key="item.id" class="pending-card">
      <div class="card-top">
        <div class="card-tags">
          <van-tag type="primary" plain>
            {{ item.source === 'email_imap' ? '银行邮件' : item.source === 'android_notify' ? '手机通知' : '模拟导入' }}
          </van-tag>
          <van-tag v-if="item.card_last4" type="warning" plain>尾号 *{{ item.card_last4 }}</van-tag>
          <van-tag type="success" plain>{{ sourceBadgeText(item) }}</van-tag>
        </div>
        <div class="card-amount" :class="{ 'card-amount--inc': item.type === 'income' }">
          {{ item.type === 'income' ? '+' : '-' }}¥ {{ formatCents(item.amount_cents) }}
        </div>
      </div>

      <div class="card-title">{{ item.merchant || item.raw_subject || '未知商户' }}</div>
      <div class="card-time">{{ formatLocalTime(item.occurred_at) }}</div>
      <div v-if="item.classification_reason" class="card-reason">
        分类依据：{{ item.classification_reason }}
      </div>
      <div class="card-sub">{{ item.raw_excerpt }}</div>

      <div v-if="item.suggested_new_category_name" class="new-cat-banner">
        <span>AI 建议新建分类「{{ item.suggested_new_category_name }}」</span>
        <van-switch v-model="adoptNewCategory[item.id]" size="18" />
      </div>

      <input
        v-model="editedNotes[item.id]"
        type="text"
        maxlength="255"
        placeholder="备注（可选）"
        class="note-input"
      />

      <div class="card-controls">
        <select v-model="selectedAccounts[item.id]" class="mini-select">
          <option v-for="acc in store.accounts" :key="acc.id" :value="acc.id">
            {{ acc.name }}
          </option>
        </select>
        <select
          v-model="selectedCategories[item.id]"
          class="mini-select"
          :disabled="Boolean(adoptNewCategory[item.id])"
        >
          <option
            v-for="cat in item.type === 'income' ? store.incomeCategories : store.expenseCategories"
            :key="cat.id"
            :value="cat.id"
          >
            {{ cat.name }}
          </option>
        </select>
      </div>

      <div class="card-actions">
        <van-button
          size="small"
          plain
          type="default"
          round
          :disabled="processingIds[item.id]"
          @click="handleIgnore(item)"
        >
          忽略
        </van-button>
        <van-button
          size="small"
          type="primary"
          round
          :loading="processingIds[item.id]"
          :disabled="processingIds[item.id]"
          @click="handleConfirm(item)"
        >
          <van-icon
            v-if="item.suggested_category_icon"
            :name="resolveCategoryIcon(item.suggested_category_icon, item.suggested_category_name).icon"
            style="margin-right: 4px"
          />
          确认入账
        </van-button>
      </div>
    </div>

    <van-popup v-model:show="showMockPopup" position="bottom" round>
      <div class="mock-sheet">
        <div class="mock-title">模拟银行动账邮件</div>
        <van-cell-group inset>
          <van-field v-model="mockSubject" label="邮件标题" />
          <van-field v-model="mockBody" type="textarea" rows="3" label="邮件正文" />
        </van-cell-group>
        <div style="padding: 16px">
          <van-button type="primary" block round @click="handleMockIngest">投递并解析</van-button>
        </div>
      </div>
    </van-popup>
  </div>
</template>

<style scoped>
.inbox-page {
  min-height: 100vh;
  background: #f7f8fa;
  padding-bottom: 24px;
}

.toolbar {
  display: flex;
  gap: 10px;
  padding: 12px 16px 6px;
}

.sync-hint {
  font-size: 12px;
  color: #86909c;
  padding: 0 16px 8px;
}

.pending-card {
  background: #ffffff;
  border-radius: 14px;
  margin: 10px 14px 0;
  padding: 14px;
}

.card-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.card-tags {
  display: flex;
  gap: 6px;
}

.card-amount {
  font-size: 18px;
  font-weight: 700;
  color: #1d2129;
}

.card-amount--inc {
  color: #00b42a;
}

.card-title {
  font-size: 15px;
  font-weight: 600;
  margin-top: 8px;
}

.card-time {
  font-size: 11px;
  color: #4e5969;
  margin-top: 2px;
}

.card-reason {
  font-size: 11px;
  color: #1677ff;
  margin-top: 4px;
}

.new-cat-banner {
  margin-top: 8px;
  background: #f0f7ff;
  border: 1px solid #bae0ff;
  border-radius: 8px;
  padding: 6px 10px;
  font-size: 12px;
  color: #0958d9;
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.note-input {
  width: 100%;
  box-sizing: border-box;
  margin-top: 8px;
  border: 1px solid #e5e6eb;
  border-radius: 8px;
  padding: 6px 8px;
  font-size: 12px;
  background: #f7f8fa;
  outline: none;
}

.card-sub {
  font-size: 12px;
  color: #86909c;
  margin-top: 4px;
  line-height: 1.4;
}

.card-controls {
  display: flex;
  gap: 8px;
  margin-top: 10px;
}

.mini-select {
  flex: 1;
  border: 1px solid #e5e6eb;
  border-radius: 8px;
  padding: 6px 8px;
  font-size: 12px;
  background: #f7f8fa;
}

.card-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 12px;
}

.mock-sheet {
  padding: 16px 0 20px;
}

.mock-title {
  text-align: center;
  font-size: 16px;
  font-weight: 600;
  margin-bottom: 12px;
}
</style>
