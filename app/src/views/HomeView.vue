<script setup lang="ts">
import { ref } from 'vue'
import { showToast } from 'vant'

import { paymentBridge, type CapturedPaymentEvent } from '@/native/paymentBridge'
import { useAppStore } from '@/stores/app'
import { formatCents } from '@/utils/money'

const appStore = useAppStore()
const mockEvent = ref<CapturedPaymentEvent | null>(null)

async function handlePing(): Promise<void> {
  await appStore.pingBackend()
  if (appStore.backendStatus === 'ok') {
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
      <div class="summary-title">FlowPick · 本月支出</div>
      <div class="summary-amount">¥ {{ formatCents(0) }}</div>
      <div class="summary-sub">Phase 0 骨架已就绪，Phase 2 将接入极速记账键盘与流水列表</div>
    </div>

    <van-cell-group inset style="margin-top: 14px">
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
