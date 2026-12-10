<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'

import { changePasswordApi } from '@/api/auth'
import { uploadClientLogsApi } from '@/api/diagnostics'
import { ingestPendingApi } from '@/api/pending'
import { paymentBridge } from '@/native/paymentBridge'
import { useAppStore } from '@/stores/app'
import { useAuthStore } from '@/stores/auth'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { notifyBudgetAlerts } from '@/utils/budgetAlerts'

const router = useRouter()
const isDev = import.meta.env.DEV
const appStore = useAppStore()
const authStore = useAuthStore()
const bookkeepingStore = useBookkeepingStore()

const serverInput = ref<string>(appStore.apiBaseUrl)
const showPwdPopup = ref(false)
const oldPassword = ref('')
const newPassword = ref('')
const changingPwd = ref(false)
const notifyGranted = ref(false)
const postNotifyGranted = ref(true)
const smsGranted = ref(false)
const batteryIgnored = ref(false)
const accessibilityGranted = ref(false)
const accessibilityRunning = ref(false)
const bgUploadEnabled = ref(paymentBridge.getBgUploadEnabled())
const uploadingLogs = ref(false)

async function refreshNotifyPermission(): Promise<void> {
  const [nGranted, pGranted, sGranted, bIgnored, aStatus] = await Promise.all([
    paymentBridge.checkPermission(),
    paymentBridge.checkPostNotificationPermission(),
    paymentBridge.checkSmsPermission(),
    paymentBridge.checkBatteryOptimizationIgnored(),
    paymentBridge.checkAccessibilityStatus(),
  ])
  notifyGranted.value = nGranted
  postNotifyGranted.value = pGranted
  smsGranted.value = sGranted
  batteryIgnored.value = bIgnored
  accessibilityGranted.value = aStatus.granted
  accessibilityRunning.value = aStatus.running
}

async function handleRequestSms(): Promise<void> {
  smsGranted.value = await paymentBridge.requestSmsPermission()
}

async function handleRequestPostNotify(): Promise<void> {
  postNotifyGranted.value = await paymentBridge.requestPostNotificationPermission()
}

async function handleRequestBatteryOptimization(): Promise<void> {
  const res = await paymentBridge.requestIgnoreBatteryOptimization()
  await refreshNotifyPermission()
  if (res.opened === 'settings' || res.opened === 'app_details') {
    showToast('请在列表中找到 FlowPick，设为「不优化 / 允许后台运行」')
  }
}

async function handleRequestAllRuntime(): Promise<void> {
  const res = await paymentBridge.requestAllRuntimePermissions()
  await refreshNotifyPermission()
  if (res.notifications && res.sms && res.microphone) {
    showToast('通知、短信、麦克风常规权限已全部开启')
  } else {
    showToast('请点击允许弹出框中的各项权限')
  }
}

async function handleOpenAppLaunch(): Promise<void> {
  const res = await paymentBridge.openAppLaunchManagement()
  if (res.opened === 'startup_mgr') {
    showToast('找到 FlowPick → 关掉「自动管理」，勾选全部允许')
  } else if (res.opened === 'app_details') {
    showToast('请进入「应用启动管理」或「耗电管理」设为允许后台运行')
  } else {
    showToast('请在手机系统设置 → 应用启动管理中设置 FlowPick')
  }
}

async function handleTestBudgetAlert(): Promise<void> {
  const sentNative = await notifyBudgetAlerts([
    {
      ledger_id: 1,
      category_id: 2,
      category_name: '咖啡',
      year_month: bookkeepingStore.yearMonth,
      threshold: 80,
      limit_cents: 20000,
      spent_cents: 16400,
      remaining_cents: 3600,
      usage_percent: 82.0,
      title: '[演示] 咖啡预算提醒（已用 82%）',
      message: '示例提示：本月已花 ¥164.00 / ¥200.00，剩余 ¥36.00',
    },
  ])
  await refreshNotifyPermission()
  if (sentNative) {
    showToast('已推送至手机通知栏（演示数据）')
  }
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
    const res = await ingestPendingApi({
      source: 'android_notify',
      external_id: `mock-${Date.now()}`,
      raw_subject: evt.rawTitle,
      raw_text: evt.rawText,
      occurred_at: evt.capturedAt,
    })
    void notifyBudgetAlerts(res.budget_alerts)
    showToast('已投递模拟微信支付通知')
  } catch {
    showToast('投递失败，请检查后端连接')
  }
}

function handleVisibilityChange(): void {
  if (document.visibilityState === 'visible') {
    void refreshNotifyPermission()
  }
}

function handleFocus(): void {
  void refreshNotifyPermission()
}

onMounted(() => {
  void refreshNotifyPermission()
  document.addEventListener('visibilitychange', handleVisibilityChange)
  window.addEventListener('focus', handleFocus)
})

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  window.removeEventListener('focus', handleFocus)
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

async function handleUploadClientLogs(): Promise<void> {
  if (uploadingLogs.value) return
  uploadingLogs.value = true
  try {
    const lines = await paymentBridge.getRecentLogs(200)
    if (lines.length === 0) {
      showToast('本机暂无可上传日志')
      return
    }
    const res = await uploadClientLogsApi({
      device_model: navigator.userAgent.slice(0, 60),
      app_version: '0.1.0',
      lines,
    })
    showToast(`已上传 ${res.saved_lines} 条手机日志至服务器`)
  } catch {
    showToast('上传失败，请检查网络连接')
  } finally {
    uploadingLogs.value = false
  }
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
      <van-cell
        title="微信 / 支付宝历史账单导入"
        label="仅统计净支出，自动过滤收入与退款"
        is-link
        to="/import/bills"
      />
      <van-cell title="账户管理（含银行卡尾号）" is-link to="/manage/accounts" />
      <van-cell title="分类管理" is-link to="/manage/categories" />
      <van-cell title="预算管理" is-link to="/manage/budgets" />
    </van-cell-group>

    <van-cell-group inset title="Android 零接触自动化权限" style="margin-top: 14px">
      <van-cell
        title="运行环境"
        :value="paymentBridge.isNativeAndroid() ? 'Android App' : 'Web 浏览器调试'"
      />
      <van-cell
        title="⚡ 一键授权常规权限（通知 + 短信 + 麦克风）"
        label="重装 App 后点一次，连续弹出系统「始终允许」弹窗"
        is-link
        @click="handleRequestAllRuntime"
      />
      <van-cell
        title="🛡️ 直达荣耀「应用启动管理」（关闭自动管理）"
        label="保活必设：关闭自动管理并允许自启动/后台活动（系统安全页需手动点一次）"
        is-link
        @click="handleOpenAppLaunch"
      />
      <van-cell
        title="1. 支付成功页只读捕获（仅微信/支付宝）"
        label="说明：招行等银行 App 会将系统无障碍误判为「共享屏幕」而拦截；用银行卡建议关闭本项，改用下方通知/短信/QQ邮箱"
        :value="accessibilityRunning ? '运行中' : (accessibilityGranted ? '已断开(点此重开)' : '未开启')"
        is-link
        @click="paymentBridge.openAccessibilitySettings()"
      />
      <van-cell
        title="2. 原生短信直读（定投 / 银行短信辅助）"
        :value="smsGranted ? '已授权' : '未授权'"
        is-link
        @click="handleRequestSms"
      />
      <van-cell
        title="3. 通知使用权（免密扣款 / 公众号辅助）"
        :value="notifyGranted ? '已授权' : '未授权'"
        is-link
        @click="paymentBridge.openPermissionSettings()"
      />
      <van-cell
        title="4. 忽略电池优化（后台保活防杀）"
        :value="batteryIgnored ? '已开启' : '未开启'"
        is-link
        @click="handleRequestBatteryOptimization"
      />
      <van-cell
        title="5. 系统状态栏预警通知权"
        :value="postNotifyGranted ? '已授权' : '未授权'"
        is-link
        @click="handleRequestPostNotify"
      />
      <van-cell title="后台自动直报账单">
        <template #right-icon>
          <van-switch
            :model-value="bgUploadEnabled"
            size="20"
            @update:model-value="handleToggleBgUpload"
          />
        </template>
      </van-cell>
      <van-cell
        v-if="isDev"
        title="模拟微信支付通知（测试 ±5 分钟合并）"
        is-link
        @click="handleMockWechatNotify"
      />
      <van-cell
        v-if="isDev"
        title="测试系统通知栏预警（演示数据）"
        is-link
        @click="handleTestBudgetAlert"
      />
    </van-cell-group>

    <van-cell-group inset title="诊断与测试日志（保留 30 天）" style="margin-top: 14px">
      <van-cell
        title="一键上传手机日志到服务器"
        :value="uploadingLogs ? '上传中...' : '最近 200 条'"
        is-link
        @click="handleUploadClientLogs"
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
