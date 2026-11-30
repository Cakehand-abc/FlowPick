import axios from 'axios'

const API_BASE_STORAGE_KEY = 'flowpick_api_base_url'
const TOKEN_STORAGE_KEY = 'flowpick_access_token'

let unauthorizedHandler: (() => void) | null = null

export function registerUnauthorizedHandler(handler: () => void): void {
  unauthorizedHandler = handler
}

export function getStoredToken(): string {
  return localStorage.getItem(TOKEN_STORAGE_KEY) ?? ''
}

export function setStoredToken(token: string): void {
  localStorage.setItem(TOKEN_STORAGE_KEY, token)
}

export function clearStoredToken(): void {
  localStorage.removeItem(TOKEN_STORAGE_KEY)
}

export function getStoredApiBaseUrl(): string {
  return localStorage.getItem(API_BASE_STORAGE_KEY) ?? import.meta.env.VITE_API_BASE_URL ?? ''
}

export function setStoredApiBaseUrl(url: string): void {
  const clean = url.trim().replace(/\/+$/, '')
  if (!clean) {
    localStorage.removeItem(API_BASE_STORAGE_KEY)
    return
  }
  if (!/^https?:\/\//i.test(clean)) {
    throw new Error('API 地址必须以 http:// 或 https:// 开头')
  }
  localStorage.setItem(API_BASE_STORAGE_KEY, clean)
}

export const apiClient = axios.create({
  timeout: 10000,
})

apiClient.interceptors.request.use((config) => {
  config.baseURL = getStoredApiBaseUrl()
  const token = getStoredToken()
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    const requestUrl = axios.isAxiosError(error) ? (error.config?.url ?? '') : ''
    if (
      axios.isAxiosError(error) &&
      error.response?.status === 401 &&
      !requestUrl.includes('/api/v1/auth/login')
    ) {
      clearStoredToken()
      unauthorizedHandler?.()
    }
    return Promise.reject(error)
  },
)
