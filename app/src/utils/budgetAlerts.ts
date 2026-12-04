import { showNotify } from 'vant'

import type { BudgetAlertItem } from '@/api/bookkeeping'
import { paymentBridge } from '@/native/paymentBridge'

export async function notifyBudgetAlerts(alerts?: BudgetAlertItem[]): Promise<void> {
  if (!alerts || alerts.length === 0) {
    return
  }

  for (const alert of alerts) {
    const notificationId = (alert.category_id ?? 0) * 1000 + alert.threshold
    void paymentBridge.showBudgetNotification({
      title: alert.title,
      body: alert.message,
      notificationId,
    })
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
}
