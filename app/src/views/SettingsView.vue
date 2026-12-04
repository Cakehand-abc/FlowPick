<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'

import { downloadTransactionsCsv } from '@/api/analytics'
import { changePasswordApi } from '@/api/auth'
import { ingestPendingApi } from '@/api/pending'
import { paymentBridge } from '@/native/paymentBridge'
import { useAppStore } from '@/stores/app'
import { useAuthStore } from '@/stores/auth'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { notifyBudgetAlerts } from '@/utils/budgetAlerts'

const router = useRouter()
const appStore = useAppStore()
const authStore = useAuthStore()
const bookkeepingStore = useBookkeepingStore()

const serverInput = ref<string>(appStore.apiBaseUrl)
const exporting = ref(false)
const showPwdPopup = ref(false)
const oldPassword = ref('')
const newPassword = ref('')
const changingPwd = ref(false)
const notifyGranted = ref(false)
const postNotifyGranted = ref(true)
const bgUploadEnabled = ref(paymentBridge.getBgUploadEnabled())

async function refreshNotifyPermission(): Promise<void> {
  const [nGranted, pGranted] = await Promise.all([
    paymentBridge.checkPermission(),
    paymentBridge.checkPostNotificationPermission(),
  ])
  notifyGranted.value = nGranted
  postNotifyGranted.value = pGranted
}

async function handleRequestPostNotify(): Promise<void> {
  postNotifyGranted.value = await paymentBridge.requestPostNotificationPermission()
}

async function handleTestBudgetAlert(): Promise<void> {
  await notifyBudgetAlerts([
    {
      ledger_id: 1,
      category_id: 2,
      category_name: '咖啡零食',
      year_month: bookkeepingStore.yearMonth,
      threshold: 80,
      limit_cents: 20000,
      spent_cents: 16400,
      remaining_cents: 3600,
      usage_percent: 82.0,
      title: '咖啡零食预算提醒（已用 82%）',
      message: '本月已花 ¥164.00 / ¥200.00，剩余 ¥36.00，注意控制哦',
    },
  ])
}

async function handleToggleBgUpload(val: boolean): Promise<void> {
  bgUploadEnabled.value = val
  paymentBridge.setBgUploadEnabled(val)
  await paymentBridge.syncStoredAuthConfig({ backgroundUploadEnabled: val })
  showToast(val ? '已开启后台直报' : '已关闭后台直报')
}

async function handleMockWechatNotify(): Promise<void> {
  const evt = paymentBridge.createMockEvent(2350, '楼下面馆')
  try {
    await ingestPendingApi({
      source: 'android_notify',
      external_id: `mock-${Date.now()}`,
      raw_subject: evt.rawTitle,
      raw_text: evt.rawText,
      occurred_at: evt.capturedAt,
    })
    showToast('已投递模拟微信支付通知至待确认池')
  } catch {
    showToast('投递失败，请检查后端连接')
  }
}

function handleVisibilityChange(): void {
  if (document.visibilityState === 'visible') {
    void refreshNotifyPermission()
  }
}

onMounted(() => {
  void refreshNotifyPermission()
  document.addEventListener('visibilitychange', handleVisibilityChange)
})

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', handleVisibilityChange)
})

async function handleSaveAndTest(): Promise<void> {
  try {
    appStore.updateApiBaseUrl(serverInput.value)
  } catch (err) {
    showToast(err instanceof Error ? err.message : 'API 地址格式无效')
    return
  }
  await appStore.pingBackend()
  if (appStore.backendStatus === 'ok') {
    showToast('保存成功，后端连接正常')
  } else {
    showToast(`已保存，但连接失败: ${appStore.lastError}`)
  }
}

async function handleExportCsv(): Promise<void> {
  exporting.value = true
  try {
    await downloadTransactionsCsv({ year_month: bookkeepingStore.yearMonth })
    showToast(`已导出 ${bookkeepingStore.yearMonth} 账单`)
  } catch {
    showToast('导出失败，请重试')
  } finally {
    exporting.value = false
  }
}

async function handleChangePassword(): Promise<void> {
  if (!oldPassword.value || newPassword.value.length < 8) {
    showToast('请输入旧密码，且新密码不少于 8 位')
    return
  }
  changingPwd.value = true
  try {
    await changePasswordApi(oldPassword.value, newPassword.value)
    showPwdPopup.value = false
    oldPassword.value = ''
    newPassword.value = ''
    showToast('密码已更新')
  } catch {
    showToast('修改密码失败，请检查旧密码')
  } finally {
    changingPwd.value = false
  }
}

async function handleLogout(): Promise<void> {
  authStore.logout()
  showToast('已退出登录')
  await router.replace({ name: 'login' })
}
</script>

<template>
  <div class="fp-page">
    <van-cell-group inset title="当前账号">
      <van-cell title="用户名" :value="authStore.me?.username ?? '-'" />
      <van-cell title="显示名称" :value="authStore.me?.display_name ?? '-'" />
      <van-cell title="修改密码" is-link @click="showPwdPopup = true" />
    </van-cell-group>

    <van-cell-group inset title="账务管理与数据" style="margin-top: 14px">
      <van-cell title="自动记账与待确认账单" is-link to="/pending" />
      <van-cell title="账户管理（含银行卡尾号）" is-link to="/manage/accounts" />
      <van-cell title="分类管理" is-link to="/manage/categories" />
      <van-cell title="预算管理" is-link to="/manage/budgets" />
      <van-cell
        :title="`导出 ${bookkeepingStore.yearMonth} CSV 账单`"
        :value="exporting ? '导出中...' : '下载'"
        clickable
        @click="handleExportCsv"
      />
    </van-cell-group>

    <van-cell-group inset title="Android 支付通知捕获" style="margin-top: 14px">
      <van-cell
        title="运行环境"
        :value="paymentBridge.isNativeAndroid() ? 'Android App' : 'Web 浏览器调试'"
      />
      <van-cell
        title="通知使用权"
        :value="notifyGranted ? '已授权' : '未授权'"
        is-link
        @click="paymentBridge.openPermissionSettings()"
      />
      <van-cell title="后台直报待确认池">
        <template #right-icon>
          <van-switch
            :model-value="bgUploadEnabled"
            size="20"
            @update:model-value="handleToggleBgUpload"
          />
        </template>
      </van-cell>
      <van-cell
        title="模拟微信支付通知（测试 ±5 分钟合并）"
        is-link
        @click="handleMockWechatNotify"
      />
      <van-cell
        title="预算预警通知权限"
        :value="postNotifyGranted ? '已授权' : '未授权'"
        is-link
        @click="handleRequestPostNotify"
      />
      <van-cell
        title="测试 80% 预警通知"
        is-link
        @click="handleTestBudgetAlert"
      />
    </van-cell-group>

    <van-cell-group inset title="自建后端地址配置" style="margin-top: 14px">
      <van-field
        v-model="serverInput"
        label="API 地址"
        placeholder="留空走本地代理，手机填 http://局域网IP:8000"
        clearable
      />
    </van-cell-group>
    <div style="padding: 16px">
      <van-button type="primary" block round @click="handleSaveAndTest">保存并测试连接</van-button>
      <van-button type="danger" plain block round style="margin-top: 10px" @click="handleLogout">
        退出登录
      </van-button>
    </div>

    <van-popup v-model:show="showPwdPopup" position="bottom" round>
      <div style="padding: 16px 0 20px">
        <div style="text-align: center; font-size: 16px; font-weight: 600; margin-bottom: 12px">
          修改登录密码
        </div>
        <van-cell-group inset>
          <van-field v-model="oldPassword" type="password" label="旧密码" placeholder="请输入当前密码" />
          <van-field v-model="newPassword" type="password" label="新密码" placeholder="至少 8 位" />
        </van-cell-group>
        <div style="padding: 16px">
          <van-button type="primary" block round :loading="changingPwd" @click="handleChangePassword">
            确认修改
          </van-button>
        </div>
      </div>
    </van-popup>
  </div>
</template>
