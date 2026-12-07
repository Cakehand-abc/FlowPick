<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'

import { calibrateAccountApi, createAccountApi, updateAccountApi } from '@/api/analytics'
import { fetchAccountsApi, type AccountItem, type AccountType } from '@/api/bookkeeping'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { resolveAccountIcon } from '@/utils/icons'
import { formatCents, signedYuanToCents } from '@/utils/money'

const router = useRouter()
const store = useBookkeepingStore()

const accounts = ref<AccountItem[]>([])
const showForm = ref(false)
const editingId = ref<number | null>(null)
const formName = ref('')
const formType = ref<AccountType>('bank')
const formBalance = ref('0')
const formCardLast4 = ref('')
const saving = ref(false)

const showCalibrate = ref(false)
const calibratingAcc = ref<AccountItem | null>(null)
const calibrateBalance = ref('')
const calibrateNote = ref('')
const calibrating = ref(false)

const calibrateDiffCents = computed(() => {
  if (!calibratingAcc.value || !calibrateBalance.value.trim()) return null
  try {
    const actual = signedYuanToCents(calibrateBalance.value.trim())
    return actual - calibratingAcc.value.balance_cents
  } catch {
    return null
  }
})

const accountTypes: { value: AccountType; label: string }[] = [
  { value: 'wechat', label: '微信' },
  { value: 'alipay', label: '支付宝' },
  { value: 'bank', label: '银行卡' },
  { value: 'cash', label: '现金' },
  { value: 'credit', label: '信用卡' },
  { value: 'other', label: '其他' },
]

async function loadList(): Promise<void> {
  const res = await fetchAccountsApi(true)
  accounts.value = res.items
}

function openCreate(): void {
  editingId.value = null
  formName.value = ''
  formType.value = 'bank'
  formBalance.value = '0'
  formCardLast4.value = ''
  showForm.value = true
}

function openEdit(acc: AccountItem): void {
  editingId.value = acc.id
  formName.value = acc.name
  formType.value = acc.type
  formCardLast4.value = acc.card_last4 ?? ''
  showForm.value = true
}

async function handleSave(): Promise<void> {
  const name = formName.value.trim()
  if (!name) {
    showToast('请输入账户名称')
    return
  }
  const last4 = formCardLast4.value.trim()
  if (last4 && !/^\d{4}$/.test(last4)) {
    showToast('银行卡尾号需为 4 位数字')
    return
  }

  saving.value = true
  try {
    if (editingId.value === null) {
      let balanceCents = 0
      if (formBalance.value.trim()) {
        try {
          balanceCents = signedYuanToCents(formBalance.value.trim())
        } catch {
          showToast('初始余额格式无效或超出范围')
          saving.value = false
          return
        }
      }
      await createAccountApi({
        name,
        type: formType.value,
        balance_cents: balanceCents,
        card_last4: last4 || null,
        sort_order: accounts.value.length + 1,
      })
      showToast('已新增账户')
    } else {
      await updateAccountApi(editingId.value, {
        name,
        type: formType.value,
        card_last4: last4 || null,
      })
      showToast('已更新账户')
    }
    showForm.value = false
    await Promise.all([loadList(), store.loadAccounts()])
  } catch {
    showToast('保存失败，请检查输入')
  } finally {
    saving.value = false
  }
}

async function toggleArchive(acc: AccountItem): Promise<void> {
  try {
    await updateAccountApi(acc.id, { is_archived: !acc.is_archived })
    showToast(acc.is_archived ? '已恢复账户' : '已归档账户')
    await Promise.all([loadList(), store.loadAccounts()])
  } catch {
    showToast('操作失败')
  }
}

function openCalibrate(acc: AccountItem): void {
  calibratingAcc.value = acc
  calibrateBalance.value = (acc.balance_cents / 100).toFixed(2)
  calibrateNote.value = ''
  showCalibrate.value = true
}

async function handleCalibrate(): Promise<void> {
  if (!calibratingAcc.value) return
  let actualCents = 0
  try {
    actualCents = signedYuanToCents(calibrateBalance.value.trim())
  } catch {
    showToast('实际余额格式无效或超出范围')
    return
  }
  calibrating.value = true
  try {
    const res = await calibrateAccountApi(calibratingAcc.value.id, {
      actual_balance_cents: actualCents,
      note: calibrateNote.value.trim() || undefined,
    })
    showCalibrate.value = false
    if (res.diff_cents === 0) {
      showToast('账面与实际一致，无需调整')
    } else {
      const sign = res.diff_cents > 0 ? '+' : '-'
      showToast(`已校准（差额 ${sign}¥${formatCents(Math.abs(res.diff_cents))}）`)
    }
    await Promise.all([loadList(), store.loadAccounts(), store.loadTransactions()])
  } catch {
    showToast('校准失败，请稍后重试')
  } finally {
    calibrating.value = false
  }
}

onMounted(() => {
  void loadList()
})
</script>

<template>
  <div class="manage-page">
    <van-nav-bar title="账户管理" left-arrow right-text="新增" @click-left="router.back()" @click-right="openCreate" />

    <van-cell-group inset style="margin-top: 12px">
      <van-cell
        v-for="acc in accounts"
        :key="acc.id"
        :title="acc.card_last4 ? `${acc.name} (*${acc.card_last4})` : acc.name"
        :label="acc.is_archived ? '已归档' : `余额 ¥ ${formatCents(acc.balance_cents)}`"
        clickable
        @click="openEdit(acc)"
      >
        <template #icon>
          <van-icon
            :name="resolveAccountIcon(acc.type).icon"
            :color="resolveAccountIcon(acc.type).color"
            size="20"
            style="margin-right: 10px"
          />
        </template>
        <template #right-icon>
          <div style="display: flex; gap: 6px; align-items: center">
            <van-button
              v-if="!acc.is_archived"
              size="mini"
              plain
              type="primary"
              @click.stop="openCalibrate(acc)"
            >
              校准余额
            </van-button>
            <van-button
              size="mini"
              plain
              :type="acc.is_archived ? 'primary' : 'warning'"
              @click.stop="toggleArchive(acc)"
            >
              {{ acc.is_archived ? '恢复' : '归档' }}
            </van-button>
          </div>
        </template>
      </van-cell>
    </van-cell-group>

    <van-popup v-model:show="showForm" position="bottom" round>
      <div class="form-sheet">
        <div class="form-title">{{ editingId === null ? '新增账户' : '编辑账户' }}</div>
        <van-cell-group inset>
          <van-field v-model="formName" label="名称" placeholder="如：招行储蓄卡" />
          <van-field name="type" label="类型">
            <template #input>
              <div class="type-pills">
                <van-tag
                  v-for="t in accountTypes"
                  :key="t.value"
                  :type="formType === t.value ? 'primary' : 'default'"
                  size="medium"
                  style="cursor: pointer"
                  @click="formType = t.value"
                >
                  {{ t.label }}
                </van-tag>
              </div>
            </template>
          </van-field>
          <van-field
            v-if="editingId === null"
            v-model="formBalance"
            label="初始余额"
            placeholder="0.00（信用卡欠款可填负数）"
          />
          <van-field
            v-model="formCardLast4"
            label="卡号尾号"
            maxlength="4"
            placeholder="可选，4位数字如 8848"
          />
        </van-cell-group>
        <div style="padding: 16px">
          <van-button type="primary" block round :loading="saving" @click="handleSave">
            保存
          </van-button>
        </div>
      </div>
    </van-popup>

    <van-popup v-model:show="showCalibrate" position="bottom" round>
      <div class="form-sheet">
        <div class="form-title">校准余额 · {{ calibratingAcc?.name ?? '' }}</div>
        <van-cell-group inset>
          <van-cell
            title="当前账面余额"
            :value="`¥ ${formatCents(calibratingAcc?.balance_cents ?? 0)}`"
          />
          <van-field
            v-model="calibrateBalance"
            label="实际余额(元)"
            placeholder="如：2501.83"
          />
          <van-cell
            v-if="calibrateDiffCents !== null"
            title="自动记账差额"
            :value="
              calibrateDiffCents === 0
                ? '¥ 0.00（无变化）'
                : `${calibrateDiffCents > 0 ? '+' : '-'}¥ ${formatCents(Math.abs(calibrateDiffCents))}（${calibrateDiffCents > 0 ? '理财收益' : '差额扣减'}）`
            "
          />
          <van-field
            v-model="calibrateNote"
            label="备注"
            placeholder="可选，如：12月朝朝宝收益结算"
          />
        </van-cell-group>
        <div style="padding: 16px">
          <van-button type="primary" block round :loading="calibrating" @click="handleCalibrate">
            确认校准
          </van-button>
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

.form-sheet {
  padding: 16px 0 20px;
}

.form-title {
  text-align: center;
  font-size: 16px;
  font-weight: 600;
  margin-bottom: 12px;
}

.type-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
</style>
