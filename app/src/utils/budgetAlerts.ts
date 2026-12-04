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

    showNotify({
      type: alert.threshold >= 100 ? 'danger' : 'warning',
      message: `${alert.title}：${alert.message}`,
      duration: 4500,
    })
  }
}
