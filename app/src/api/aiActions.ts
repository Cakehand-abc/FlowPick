import { apiClient } from './client'
import type { BudgetAlertItem } from './bookkeeping'

export interface ParsedAiAction {
  action_type:
    | 'create_transaction'
    | 'delete_fund'
    | 'update_fund'
    | 'adjust_fund_holding'
    | 'upsert_dca_schedule'
    | 'delete_dca_schedule'
    | 'upsert_strategy_rule'
    | 'delete_strategy_rule'
  summary: string
  risk_level: 'normal' | 'danger'
  params: Record<string, unknown>
}

export interface AiParseResponse {
  reply: string
  actions: ParsedAiAction[]
}

export interface AiExecuteItemResult {
  action_type: string
  summary: string
  ok: boolean
  detail: string
}

export interface AiExecuteResponse {
  executed_count: number
  results: AiExecuteItemResult[]
  budget_alerts: BudgetAlertItem[]
}

export async function parseAiActionsApi(text: string): Promise<AiParseResponse> {
  const { data } = await apiClient.post<AiParseResponse>(
    '/api/v1/ai-actions/parse',
    { text },
    { timeout: 25000 },
  )
  return data
}

export async function executeAiActionsApi(actions: ParsedAiAction[]): Promise<AiExecuteResponse> {
  const { data } = await apiClient.post<AiExecuteResponse>(
    '/api/v1/ai-actions/execute',
    { actions },
    { timeout: 25000 },
  )
  return data
}
