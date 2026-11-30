import { apiClient } from './client'

export interface HealthResponse {
  status: string
  app: string
  env: string
}

export interface ReadinessResponse {
  status: string
  db: string
}

export async function fetchHealth(): Promise<HealthResponse> {
  const { data } = await apiClient.get<HealthResponse>('/api/v1/health')
  return data
}

export async function fetchReadiness(): Promise<ReadinessResponse> {
  const { data } = await apiClient.get<ReadinessResponse>('/api/v1/health/ready')
  return data
}
