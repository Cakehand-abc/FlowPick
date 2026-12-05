import { showNotify } from 'vant'

import type { BudgetAlertItem } from '@/api/bookkeeping'
import type { StrategyRuleItem } from '@/api/invest'
import { paymentBridge } from '@/native/paymentBridge'
import { toShanghaiDateKey } from '@/utils/formatters'

async function ensurePostNotificationPermission(): Promise<boolean> {
  if (!paymentBridge.isNativeAndroid()) {
    return false
  }
  let granted = await paymentBridge.checkPostNotificationPermission()
  if (!granted) {
    granted = await paymentBridge.requestPostNotificationPermission()
  }
  return granted
}

export async function notifyBudgetAlerts(alerts?: BudgetAlertItem[]): Promise<boolean> {
  if (!alerts || alerts.length === 0) {
    return false
  }

  if (paymentBridge.isNativeAndroid()) {
    const granted = await ensurePostNotificationPermission()
    if (granted) {
      let sentCount = 0
      for (const alert of alerts) {
        const notificationId = (alert.category_id ?? 0) * 1000 + alert.threshold
        const sent = await paymentBridge.showBudgetNotification({
          title: alert.title,
          body: alert.message,
          notificationId,
        })
        if (sent) {
          sentCount += 1
        }
      }
      if (sentCount > 0) {
        return true
      }
    }
    showNotify({
      type: 'warning',
      message: '预算已触发提醒，请在手机系统设置中开启 FlowPick 通知权限以在状态栏查看',
      duration: 4500,
    })
    return false
  }

  const hasExceeded = alerts.some((a) => a.threshold >= 100)
  const combinedMessage =
    alerts.length === 1
      ? `${alerts[0].title}：${alerts[0].message}`
      : alerts.map((a) => a.title).join('；')

  showNotify({
    type: hasExceeded ? 'danger' : 'warning',
    message: combinedMessage,
    duration: 4500,
  })
  return false
}

export async function notifyStrategyAlerts(rules: StrategyRuleItem[]): Promise<void> {
  if (!paymentBridge.isNativeAndroid()) {
    return
  }
  const triggeredRules = rules.filter((r) => r.triggered)
  if (triggeredRules.length === 0) {
    return
  }
  const granted = await ensurePostNotificationPermission()
  if (!granted) {
    return
  }
  const todayKey = toShanghaiDateKey(new Date().toISOString())
  for (const rule of triggeredRules) {
    const dedupKey = `flowpick_strategy_notified_${todayKey}_${rule.id}`
    if (localStorage.getItem(dedupKey) === '1') {
      continue
    }
    const actionLabel = rule.rule_type === 'TAKE_PROFIT' ? '止盈提醒' : '加仓提醒'
    const sent = await paymentBridge.showBudgetNotification({
      title: `${rule.fund_name} · ${actionLabel}`,
      body: rule.trigger_message || rule.note || '已达到预设收益率阈值',
      notificationId: 50000 + rule.id,
    })
    if (sent) {
      localStorage.setItem(dedupKey, '1')
    }
  }
}
