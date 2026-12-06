import { apiClient } from './client'

export async function uploadClientLogsApi(payload: {
  device_model?: string
  app_version?: string
  lines: string[]
}): Promise<{ saved_lines: number }> {
  const { data } = await apiClient.post<{ saved_lines: number }>(
    '/api/v1/diagnostics/client-logs',
    payload,
  )
  return data
}
