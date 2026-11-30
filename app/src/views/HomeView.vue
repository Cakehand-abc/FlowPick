<script setup lang="ts">
import { ref } from 'vue'
import { showToast } from 'vant'

import { paymentBridge, type CapturedPaymentEvent } from '@/native/paymentBridge'
import { useAppStore } from '@/stores/app'
import { useAuthStore } from '@/stores/auth'
import { formatCents } from '@/utils/money'

const appStore = useAppStore()
const authStore = useAuthStore()
const mockEvent = ref<CapturedPaymentEvent | null>(null)

async function handlePing(): Promise<void> {
  await appStore.pingBackend()
  if (appStore.backendStatus === 'ok') {
    if (authStore.isAuthenticated && !authStore.me) {
      await authStore.fetchMe().catch(() => {})
    }
    showToast(`后端正常，数据库: ${appStore.dbStatus}`)
  } else {
    showToast(`连接失败: ${appStore.lastError}`)
  }
}

function handleMockCapture(): void {
  mockEvent.value = paymentBridge.createMockEvent(2850, '楼下面馆')
  showToast('已触发模拟支付通知捕获')
}
</script>

<template>
  <div class="fp-page">
    <div class="summary-card">
      <div class="summary-title">
        FlowPick · {{ authStore.me?.default_ledger_id ? '日常账本' : '未初始化账本' }}
      </div>
      <div class="summary-amount">¥ {{ formatCents(0) }}</div>
      <div class="summary-sub">
        <template v-if="authStore.me">
          当前账号: {{ authStore.me.username }} · Phase 1 鉴权闭环已就绪
        </template>
        <template v-else>
          后端离线或未同步上下文，已保留本地登录态（点击下方按钮重试）
        </template>
      </div>
    </div>

    <van-cell-group inset style="margin-top: 14px">
      <van-cell title="默认账本" :value="authStore.me?.default_ledger_id ? `日常账本 (#${authStore.me.default_ledger_id})` : '未初始化'" />
      <van-cell title="已初始化账户" :value="`${authStore.me?.account_count ?? 0} 个`" />
      <van-cell title="可用分类" :value="`${authStore.me?.category_count ?? 0} 个`" />
      <van-cell title="运行环境" :value="paymentBridge.isNativeAndroid() ? 'Android App' : 'Web 浏览器调试'" />
      <van-cell title="后端状态" :value="appStore.backendStatus" />
      <van-cell title="数据库状态" :value="appStore.dbStatus" />
    </van-cell-group>

    <div class="actions">
      <van-button type="primary" block round @click="handlePing">测试后端与数据库连通性</van-button>
      <van-button plain type="primary" block round style="margin-top: 10px" @click="handleMockCapture">
        模拟支付通知捕获（Phase 4 桥接预览）
      </van-button>
    </div>

    <van-cell-group v-if="mockEvent" inset style="margin-top: 14px">
      <van-cell title="捕获来源" :value="mockEvent.rawTitle" />
      <van-cell title="解析金额" :value="`¥ ${formatCents(mockEvent.amountCents ?? 0)}`" />
      <van-cell title="原始内容" :label="mockEvent.rawText" />
    </van-cell-group>
  </div>
</template>

<style scoped>
.summary-card {
  background: linear-gradient(135deg, #1677ff, #3b9bff);
  color: #fff;
  border-radius: 16px;
  padding: 20px;
}

.summary-title {
  font-size: 13px;
  opacity: 0.9;
}

.summary-amount {
  font-size: 32px;
  font-weight: 700;
  margin: 8px 0;
}

.summary-sub {
  font-size: 12px;
  opacity: 0.85;
}

.actions {
  margin-top: 16px;
  padding: 0 16px;
}
</style>
