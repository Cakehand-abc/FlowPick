import axios from 'axios'
import { createRouter, createWebHashHistory } from 'vue-router'

import { registerUnauthorizedHandler } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import AccountsManageView from '@/views/AccountsManageView.vue'
import BillImportView from '@/views/BillImportView.vue'
import BudgetsManageView from '@/views/BudgetsManageView.vue'
import CategoriesManageView from '@/views/CategoriesManageView.vue'
import HomeView from '@/views/HomeView.vue'
import InvestView from '@/views/InvestView.vue'
import LoginView from '@/views/LoginView.vue'
import PendingInboxView from '@/views/PendingInboxView.vue'
import RecordView from '@/views/RecordView.vue'
import SettingsView from '@/views/SettingsView.vue'
import StatsView from '@/views/StatsView.vue'

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/login', name: 'login', component: LoginView, meta: { public: true } },
    { path: '/', name: 'home', component: HomeView },
    { path: '/record', name: 'record', component: RecordView, meta: { hideTabbar: true } },
    { path: '/record/:id', name: 'record-edit', component: RecordView, meta: { hideTabbar: true } },
    { path: '/stats', name: 'stats', component: StatsView },
    { path: '/invest', name: 'invest', component: InvestView },
    { path: '/settings', name: 'settings', component: SettingsView },
    {
      path: '/manage/accounts',
      name: 'manage-accounts',
      component: AccountsManageView,
      meta: { hideTabbar: true },
    },
    {
      path: '/manage/categories',
      name: 'manage-categories',
      component: CategoriesManageView,
      meta: { hideTabbar: true },
    },
    {
      path: '/manage/budgets',
      name: 'manage-budgets',
      component: BudgetsManageView,
      meta: { hideTabbar: true },
    },
    {
      path: '/pending',
      name: 'pending-inbox',
      component: PendingInboxView,
      meta: { hideTabbar: true },
    },
    {
      path: '/import/bills',
      name: 'bill-import',
      component: BillImportView,
      meta: { hideTabbar: true },
    },
  ],
})

let handlerRegistered = false
let deviceLoginAttempted = false

router.beforeEach(async (to) => {
  const authStore = useAuthStore()
  if (!handlerRegistered) {
    handlerRegistered = true
    registerUnauthorizedHandler(() => {
      authStore.logout()
      if (router.currentRoute.value.name !== 'login') {
        void router.replace({ name: 'login' })
      }
    })
  }

  authStore.syncTokenFromStorage()

  if (!authStore.isAuthenticated && !deviceLoginAttempted) {
    deviceLoginAttempted = true
    await authStore.tryDeviceLogin()
  }

  if (to.meta.public) {
    if (to.name === 'login' && authStore.isAuthenticated) {
      return { name: 'home' }
    }
    return true
  }

  if (!authStore.isAuthenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }

  if (!authStore.me) {
    try {
      await authStore.fetchMe()
    } catch (err) {
      if (axios.isAxiosError(err) && err.response?.status === 401) {
        authStore.logout()
        return { name: 'login', query: { redirect: to.fullPath } }
      }
      // Keep token on network/5xx errors so offline or restarting backends don't kick users out
    }
  }

  return true
})
