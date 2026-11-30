import axios from 'axios'

const API_BASE_STORAGE_KEY = 'flowpick_api_base_url'
const TOKEN_STORAGE_KEY = 'flowpick_access_token'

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
  const token = localStorage.getItem(TOKEN_STORAGE_KEY)
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})
