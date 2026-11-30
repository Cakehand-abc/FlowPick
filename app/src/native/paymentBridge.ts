import { Capacitor, registerPlugin, type PluginListenerHandle } from '@capacitor/core'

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
