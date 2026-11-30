<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'

import { useAppStore } from '@/stores/app'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const appStore = useAppStore()
const authStore = useAuthStore()
const serverInput = ref<string>(appStore.apiBaseUrl)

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
  </div>
</template>
