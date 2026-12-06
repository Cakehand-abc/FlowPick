<script setup lang="ts">
import { showFailToast, showSuccessToast } from 'vant'
import { ref } from 'vue'

import { executeAiActionsApi, parseAiActionsApi, type ParsedAiAction } from '@/api/aiActions'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { notifyBudgetAlerts } from '@/utils/budgetAlerts'

const bookkeepingStore = useBookkeepingStore()

const showSheet = ref(false)
const promptText = ref('')
const parsing = ref(false)
const executing = ref(false)
const aiReply = ref('')
const parsedActions = ref<ParsedAiAction[]>([])

const quickExamples = [
  '微信在瑞幸买咖啡花了18.5元',
  '删掉景顺长城沪深300',
  '把标普500份额改成100份',
  '纳指涨超15%止盈卖出50%',
  '红利低波每两周周四定投90元',
]

function actionTypeLabel(t: ParsedAiAction['action_type']): string {
  const labels: Record<ParsedAiAction['action_type'], string> = {
    create_transaction: '记账',
    delete_fund: '删基金',
    update_fund: '改基金',
    adjust_fund_holding: '调持仓',
    upsert_dca_schedule: '配定投',
    delete_dca_schedule: '删定投',
    upsert_strategy_rule: '配规则',
    delete_strategy_rule: '删规则',
  }
  return labels[t] ?? '操作'
}

function fillExample(text: string): void {
  promptText.value = text
  aiReply.value = ''
  parsedActions.value = []
}

async function handleParse(): Promise<void> {
  const trimmed = promptText.value.trim()
  if (!trimmed) {
    showFailToast('请先输入想执行的操作描述')
    return
  }
  parsing.value = true
  aiReply.value = ''
  parsedActions.value = []
  try {
    const res = await parseAiActionsApi(trimmed)
    aiReply.value = res.reply
    parsedActions.value = res.actions
  } catch (err) {
    showFailToast(err instanceof Error ? err.message : 'AI 解析失败，请重试')
  } finally {
    parsing.value = false
  }
}

async function handleExecute(): Promise<void> {
  if (parsedActions.value.length === 0 || executing.value) return
  executing.value = true
  try {
    const res = await executeAiActionsApi(parsedActions.value)
    if (res.budget_alerts.length > 0) {
      void notifyBudgetAlerts(res.budget_alerts)
    }
    await bookkeepingStore.loadAll()
    window.dispatchEvent(new CustomEvent('flowpick:data-changed'))

    const okCount = res.executed_count
    const totalCount = res.results.length
    if (okCount === totalCount) {
      showSuccessToast(`已成功执行 ${okCount} 项操作`)
      showSheet.value = false
      promptText.value = ''
      aiReply.value = ''
      parsedActions.value = []
    } else {
      const failed = res.results.filter((r) => !r.ok).map((r) => `${r.summary}: ${r.detail}`)
      showFailToast(`成功 ${okCount}/${totalCount} 项：${failed[0] ?? '部分失败'}`)
    }
  } catch (err) {
    showFailToast(err instanceof Error ? err.message : '执行失败，请重试')
  } finally {
    executing.value = false
  }
}
</script>

<template>
  <div>
    <button
      type="button"
      class="ai-fab"
      aria-label="AI 助手"
      @click="showSheet = true"
    >
      <van-icon name="chat-o" size="16" />
      <span>AI 助手</span>
    </button>

    <van-popup v-model:show="showSheet" position="bottom" round closeable class="ai-popup">
      <div class="ai-shell">
        <div class="ai-header">
          <div class="ai-title">AI 自然语言助手</div>
          <div class="ai-sub">说一句话就能手动补记账、调份额、删基金或设置定投/止盈规则</div>
        </div>

        <div class="ai-body">
          <div class="examples-wrap">
            <button
              v-for="ex in quickExamples"
              :key="ex"
              type="button"
              class="example-chip"
              @click="fillExample(ex)"
            >
              {{ ex }}
            </button>
          </div>

          <textarea
            v-model="promptText"
            rows="3"
            class="ai-textarea"
            placeholder="例如：微信昨晚在楼下面馆花了23元；或者 帮我删掉景顺沪深300并把纳指设置涨超15%止盈卖出50%"
          />

          <van-button
            type="primary"
            block
            round
            color="linear-gradient(135deg, #df4244 0%, #eb5c57 100%)"
            :loading="parsing"
            @click="handleParse"
          >
            AI 解析操作
          </van-button>

          <div v-if="aiReply" class="ai-reply-box">
            {{ aiReply }}
          </div>

          <div v-if="parsedActions.length > 0" class="actions-preview">
            <div v-for="(act, idx) in parsedActions" :key="idx" class="action-card">
              <van-tag :type="act.risk_level === 'danger' ? 'danger' : 'primary'" plain>
                {{ actionTypeLabel(act.action_type) }}
              </van-tag>
              <span class="action-summary">{{ act.summary }}</span>
            </div>
          </div>
        </div>

        <div v-if="parsedActions.length > 0" class="ai-footer">
          <van-button
            type="danger"
            block
            round
            :loading="executing"
            @click="handleExecute"
          >
            确认执行 ({{ parsedActions.length }} 项)
          </van-button>
        </div>
      </div>
    </van-popup>
  </div>
</template>

<style scoped>
.ai-fab {
  position: fixed;
  right: 14px;
  bottom: 70px;
  z-index: 90;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 9px 14px;
  border-radius: 99px;
  border: none;
  background: linear-gradient(135deg, #df4244 0%, #f0625d 100%);
  color: #ffffff;
  font-size: 13px;
  font-weight: 600;
  box-shadow: 0 6px 16px rgba(223, 66, 68, 0.34);
}

.ai-shell {
  display: flex;
  flex-direction: column;
  max-height: 82vh;
  background: #f5f6f8;
}

.ai-header {
  background: #ffffff;
  padding: 16px 40px 12px 16px;
  border-bottom: 1px solid #f2f3f5;
}

.ai-title {
  font-size: 16px;
  font-weight: 700;
  color: #1d2129;
}

.ai-sub {
  margin-top: 4px;
  font-size: 12px;
  color: #86909c;
  line-height: 1.4;
}

.ai-body {
  padding: 12px 14px 16px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.examples-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.example-chip {
  border: 1px solid #e5e6eb;
  background: #ffffff;
  color: #4e5969;
  font-size: 11px;
  padding: 4px 9px;
  border-radius: 99px;
}

.ai-textarea {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid #e5e6eb;
  border-radius: 12px;
  padding: 10px 12px;
  font-size: 13px;
  line-height: 1.5;
  color: #1d2129;
  background: #ffffff;
  resize: none;
}

.ai-reply-box {
  background: #eff5ff;
  color: #1d4ed8;
  padding: 9px 12px;
  border-radius: 10px;
  font-size: 12px;
  line-height: 1.45;
}

.actions-preview {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.action-card {
  display: flex;
  align-items: center;
  gap: 8px;
  background: #ffffff;
  padding: 10px 12px;
  border-radius: 10px;
}

.action-summary {
  flex: 1;
  font-size: 13px;
  color: #1d2129;
  line-height: 1.4;
}

.ai-footer {
  background: #ffffff;
  padding: 10px 14px 16px;
  border-top: 1px solid #f2f3f5;
}
</style>
