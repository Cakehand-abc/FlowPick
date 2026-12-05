import type { CapacitorConfig } from '@capacitor/cli'

const config: CapacitorConfig = {
  appId: 'com.flowpick.app',
  appName: 'FlowPick',
  webDir: 'dist',
  server: {
    url: 'http://8.156.43.67:8000',
    androidScheme: 'http',
    cleartext: true,
  },
  android: {
    allowMixedContent: true,
  },
}

export default config
