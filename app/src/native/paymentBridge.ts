import { Capacitor, registerPlugin, type PluginListenerHandle } from '@capacitor/core'

import { getStoredApiBaseUrl, getStoredToken } from '@/api/client'

const BG_UPLOAD_KEY = 'flowpick_bg_upload'

export interface CapturedPaymentEvent {
  externalId?: string
  sourceApp: 'wechat' | 'alipay' | 'bank' | 'mock'
  rawTitle: string
  rawText: string
  amountCents?: number
  merchant?: string
  capturedAt: string
}

export interface AuthSyncConfig {
  apiBaseUrl: string
  accessToken: string
  backgroundUploadEnabled: boolean
}

export interface PaymentNotificationPlugin {
  checkNotificationPermission(): Promise<{ granted: boolean }>
  openNotificationPermissionSettings(): Promise<void>
  syncAuthConfig(config: AuthSyncConfig): Promise<void>
  drainPendingEvents(): Promise<{ events: CapturedPaymentEvent[] }>
  removePendingEvent(options: { externalId: string }): Promise<void>
  checkPostNotificationPermission(): Promise<{ granted: boolean }>
  requestPostNotificationPermission(): Promise<{ granted: boolean }>
  showBudgetNotification(options: {
    title: string
    body: string
    notificationId: number
  }): Promise<{ sent: boolean }>
  getDeviceId(): Promise<{ deviceId: string }>
  addListener(
    eventName: 'paymentCaptured',
    listenerFunc: (event: CapturedPaymentEvent) => void,
  ): Promise<PluginListenerHandle>
}

const NativePaymentBridge = registerPlugin<PaymentNotificationPlugin>('PaymentNotification')

export const paymentBridge = {
  isNativeAndroid(): boolean {
    return Capacitor.isNativePlatform() && Capacitor.getPlatform() === 'android'
  },

  async checkPermission(): Promise<boolean> {
    if (!this.isNativeAndroid()) {
      return false
    }
    const result = await NativePaymentBridge.checkNotificationPermission()
    return result.granted
  },

  async openPermissionSettings(): Promise<void> {
    if (this.isNativeAndroid()) {
      await NativePaymentBridge.openNotificationPermissionSettings()
    }
  },

  async onPaymentCaptured(
    handler: (event: CapturedPaymentEvent) => void,
  ): Promise<PluginListenerHandle | null> {
    if (!this.isNativeAndroid()) {
      return null
    }
    return NativePaymentBridge.addListener('paymentCaptured', handler)
  },

  async syncAuthConfig(config: AuthSyncConfig): Promise<void> {
    if (this.isNativeAndroid()) {
      await NativePaymentBridge.syncAuthConfig(config)
    }
  },

  async drainPendingEvents(): Promise<CapturedPaymentEvent[]> {
    if (!this.isNativeAndroid()) {
      return []
    }
    const res = await NativePaymentBridge.drainPendingEvents()
    return res.events ?? []
  },

  async removePendingEvent(externalId?: string): Promise<void> {
    if (this.isNativeAndroid() && externalId) {
      await NativePaymentBridge.removePendingEvent({ externalId })
    }
  },

  async checkPostNotificationPermission(): Promise<boolean> {
    if (!this.isNativeAndroid()) {
      return true
    }
    const res = await NativePaymentBridge.checkPostNotificationPermission()
    return res.granted
  },

  async requestPostNotificationPermission(): Promise<boolean> {
    if (!this.isNativeAndroid()) {
      return true
    }
    const res = await NativePaymentBridge.requestPostNotificationPermission()
    return res.granted
  },

  async showBudgetNotification(options: {
    title: string
    body: string
    notificationId: number
  }): Promise<boolean> {
    if (!this.isNativeAndroid()) {
      return false
    }
    const res = await NativePaymentBridge.showBudgetNotification(options)
    return res.sent
  },

  async getDeviceId(): Promise<string> {
    if (!this.isNativeAndroid()) {
      return ''
    }
    try {
      const res = await NativePaymentBridge.getDeviceId()
      return res.deviceId ?? ''
    } catch {
      return ''
    }
  },

  getBgUploadEnabled(): boolean {
    return localStorage.getItem(BG_UPLOAD_KEY) === '1'
  },

  setBgUploadEnabled(enabled: boolean): void {
    localStorage.setItem(BG_UPLOAD_KEY, enabled ? '1' : '0')
  },

  async syncStoredAuthConfig(overrides?: Partial<AuthSyncConfig>): Promise<void> {
    await this.syncAuthConfig({
      apiBaseUrl: overrides?.apiBaseUrl ?? getStoredApiBaseUrl(),
      accessToken: overrides?.accessToken ?? getStoredToken(),
      backgroundUploadEnabled: overrides?.backgroundUploadEnabled ?? this.getBgUploadEnabled(),
    })
  },

  createMockEvent(amountCents = 2350, merchant = '测试餐饮店'): CapturedPaymentEvent {
    return {
      sourceApp: 'mock',
      rawTitle: '微信支付',
      rawText: `已支付 ${(amountCents / 100).toFixed(2)} 元（${merchant}）`,
      amountCents,
      merchant,
      capturedAt: new Date().toISOString(),
    }
  },
}
