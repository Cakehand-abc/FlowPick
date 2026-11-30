<script setup lang="ts">
import axios from 'axios'
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { showToast } from 'vant'

import { useAppStore } from '@/stores/app'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const appStore = useAppStore()
const authStore = useAuthStore()

const username = ref('')
const password = ref('')
const serverInput = ref(appStore.apiBaseUrl)
const activeCollapse = ref<string[]>([])

function saveServerUrl(): boolean {
  try {
    appStore.updateApiBaseUrl(serverInput.value)
    return true
  } catch (err) {
    showToast(err instanceof Error ? err.message : 'API 地址格式无效')
    return false
  }
}

function resolveSafeRedirect(raw: unknown): string {
  if (typeof raw !== 'string') {
    return '/'
  }
  if (!raw.startsWith('/') || raw.startsWith('//') || raw === '/login' || raw.startsWith('/login?')) {
    return '/'
  }
  return raw
}

async function handleLogin(): Promise<void> {
  if (!saveServerUrl()) {
    return
  }
  try {
    await authStore.login(username.value.trim(), password.value)
    showToast('登录成功')
    await router.replace(resolveSafeRedirect(route.query.redirect))
  } catch (err) {
    if (axios.isAxiosError(err) && err.response?.status === 401) {
      showToast('账号或密码错误')
    } else {
      showToast('无法连接后端，请检查网络或服务器地址')
    }
  }
}
</script>

<template>
  <div class="fp-page login-page">
    <div class="login-header">
      <div class="login-title">FlowPick</div>
      <div class="login-sub">个人轻量化记账 · 单人自用版</div>
    </div>

    <van-form @submit="handleLogin">
      <van-cell-group inset>
        <van-field
          v-model="username"
          name="username"
          label="账号"
          placeholder="请输入用户名"
          autocomplete="username"
          :rules="[{ required: true, message: '请输入账号' }]"
        />
        <van-field
          v-model="password"
          type="password"
          name="password"
          label="密码"
          placeholder="请输入密码"
          autocomplete="current-password"
          :rules="[{ required: true, message: '请输入密码' }]"
        />
      </van-cell-group>

      <div style="margin: 20px 16px 12px">
        <van-button
          round
          block
          type="primary"
          native-type="submit"
          :loading="authStore.loading"
        >
          登录
        </van-button>
      </div>
    </van-form>

    <van-collapse v-model="activeCollapse" inset style="margin-top: 16px">
      <van-collapse-item title="后端服务器地址配置（局域网 / 自建）" name="server">
        <van-field
          v-model="serverInput"
          label="API 地址"
          placeholder="留空走本地代理，手机填 http://局域网IP:8000"
          clearable
        />
        <div style="padding: 12px 0 4px">
          <van-button size="small" type="primary" plain block round @click="saveServerUrl() && showToast('服务器地址已保存')">
            保存服务器地址
          </van-button>
        </div>
      </van-collapse-item>
    </van-collapse>
  </div>
</template>

<style scoped>
.login-page {
  padding-top: 48px;
}

.login-header {
  text-align: center;
  margin-bottom: 28px;
}

.login-title {
  font-size: 28px;
  font-weight: 700;
  color: #1677ff;
}

.login-sub {
  font-size: 13px;
  color: #666;
  margin-top: 6px;
}
</style>
