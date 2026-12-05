import { apiClient } from './client'

export interface UserSummary {
  id: number
  username: string
  display_name: string
}

export interface TokenResponse {
  access_token: string
  token_type: string
  expires_in: number
  user: UserSummary
}

export interface AuthMeResponse {
  id: number
  username: string
  display_name: string
  default_ledger_id: number | null
  account_count: number
  category_count: number
}

export async function loginApi(username: string, password: string): Promise<TokenResponse> {
  const { data } = await apiClient.post<TokenResponse>('/api/v1/auth/login', {
    username,
    password,
  })
  return data
}

export async function fetchMeApi(): Promise<AuthMeResponse> {
  const { data } = await apiClient.get<AuthMeResponse>('/api/v1/auth/me')
  return data
}

export async function changePasswordApi(
  oldPassword: string,
  newPassword: string,
): Promise<void> {
  await apiClient.post('/api/v1/auth/change-password', {
    old_password: oldPassword,
    new_password: newPassword,
  })
}

export async function deviceLoginApi(deviceId: string): Promise<TokenResponse> {
  const { data } = await apiClient.post<TokenResponse>('/api/v1/auth/device-login', {
    device_id: deviceId,
  })
  return data
}

export async function trustDeviceApi(deviceId: string, label = 'Android'): Promise<void> {
  await apiClient.post('/api/v1/auth/trust-device', {
    device_id: deviceId,
    label,
  })
}
