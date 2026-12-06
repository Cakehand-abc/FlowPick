<script setup lang="ts">
import axios from 'axios'
import { showFailToast, showSuccessToast, showToast } from 'vant'
import { onBeforeUnmount, ref } from 'vue'

import {
  executeAiActionsApi,
  parseAiActionsApi,
  transcribeAiAudioApi,
  type ParsedAiAction,
} from '@/api/aiActions'
import { paymentBridge } from '@/native/paymentBridge'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { notifyBudgetAlerts } from '@/utils/budgetAlerts'

const bookkeepingStore = useBookkeepingStore()

const showSheet = ref(false)
const promptText = ref('')
const parsing = ref(false)
const executing = ref(false)
const recording = ref(false)
const transcribing = ref(false)
const recordingSeconds = ref(0)
const aiReply = ref('')
const parsedActions = ref<ParsedAiAction[]>([])

let recordTimer: number | null = null
let webStream: MediaStream | null = null
let webAudioCtx: AudioContext | null = null
let webProcessor: ScriptProcessorNode | null = null
let webChunks: Float32Array[] = []
let webSampleRate = 16000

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
    offset_reimbursement: '报销抵消',
  }
  return labels[t] ?? '操作'
}

function clearTimersAndWebAudio(): void {
  if (recordTimer !== null) {
    window.clearInterval(recordTimer)
    recordTimer = null
  }
  try {
    webProcessor?.disconnect()
  } catch {
    // ignore
  }
  try {
    webStream?.getTracks().forEach((tr) => tr.stop())
  } catch {
    // ignore
  }
  try {
    void webAudioCtx?.close()
  } catch {
    // ignore
  }
  webProcessor = null
  webStream = null
  webAudioCtx = null
}

function encodeFloat32ChunksToWav(chunks: Float32Array[], srcRate: number): Blob {
  const targetRate = 16000
  const totalSrc = chunks.reduce((sum, c) => sum + c.length, 0)
  const merged = new Float32Array(totalSrc)
  let offset = 0
  for (const c of chunks) {
    merged.set(c, offset)
    offset += c.length
  }
  const ratio = Math.max(1, srcRate / targetRate)
  const outLen = Math.max(1, Math.floor(merged.length / ratio))
  const pcmBuffer = new ArrayBuffer(44 + outLen * 2)
  const view = new DataView(pcmBuffer)

  const writeStr = (pos: number, s: string) => {
    for (let i = 0; i < s.length; i += 1) {
      view.setUint8(pos + i, s.charCodeAt(i))
    }
  }
  writeStr(0, 'RIFF')
  view.setUint32(4, 36 + outLen * 2, true)
  writeStr(8, 'WAVE')
  writeStr(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, targetRate, true)
  view.setUint32(28, targetRate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  writeStr(36, 'data')
  view.setUint32(40, outLen * 2, true)

  for (let i = 0; i < outLen; i += 1) {
    const idx = Math.min(merged.length - 1, Math.floor(i * ratio))
    const sample = Math.max(-1, Math.min(1, merged[idx] ?? 0))
    view.setInt16(44 + i * 2, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true)
  }
  return new Blob([pcmBuffer], { type: 'audio/wav' })
}

function base64ToWavBlob(b64: string, mimeType = 'audio/wav'): Blob {
  const binary = atob(b64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  return new Blob([bytes], { type: mimeType })
}

async function toggleVoiceRecording(): Promise<void> {
  if (transcribing.value || parsing.value) return
  if (recording.value) {
    await stopAndTranscribe()
    return
  }

  aiReply.value = ''
  parsedActions.value = []
  recordingSeconds.value = 0

  if (paymentBridge.isNativeAndroid()) {
    try {
      const granted = await paymentBridge.requestMicrophonePermission()
      if (!granted) {
        showFailToast('请授予麦克风权限后再使用语音输入')
        return
      }
      await paymentBridge.startVoiceRecording()
      recording.value = true
      recordTimer = window.setInterval(() => {
        recordingSeconds.value += 1
        if (recordingSeconds.value >= 58) {
          void stopAndTranscribe()
        }
      }, 1000)
    } catch {
      showFailToast('启动原生录音失败，请检查权限')
    }
    return
  }

  if (!navigator.mediaDevices?.getUserMedia) {
    showFailToast('当前浏览器环境不支持麦克风，请在 Android App 内使用语音输入')
    return
  }
  try {
    webChunks = []
    webStream = await navigator.mediaDevices.getUserMedia({ audio: true })
    webAudioCtx = new AudioContext()
    webSampleRate = webAudioCtx.sampleRate
    const src = webAudioCtx.createMediaStreamSource(webStream)
    webProcessor = webAudioCtx.createScriptProcessor(4096, 1, 1)
    webProcessor.onaudioprocess = (ev) => {
      webChunks.push(new Float32Array(ev.inputBuffer.getChannelData(0)))
    }
    src.connect(webProcessor)
    webProcessor.connect(webAudioCtx.destination)
    recording.value = true
    recordTimer = window.setInterval(() => {
      recordingSeconds.value += 1
      if (recordingSeconds.value >= 58) {
        void stopAndTranscribe()
      }
    }, 1000)
  } catch {
    clearTimersAndWebAudio()
    showFailToast('无法访问麦克风，请允许录音权限')
  }
}

async function stopAndTranscribe(): Promise<void> {
  if (!recording.value) return
  recording.value = false
  if (recordTimer !== null) {
    window.clearInterval(recordTimer)
    recordTimer = null
  }

  transcribing.value = true
  try {
    let wavBlob: Blob
    if (paymentBridge.isNativeAndroid()) {
      const res = await paymentBridge.stopVoiceRecording()
      wavBlob = base64ToWavBlob(res.base64, res.mimeType)
    } else {
      const chunksCopy = [...webChunks]
      const rate = webSampleRate
      clearTimersAndWebAudio()
      wavBlob = encodeFloat32ChunksToWav(chunksCopy, rate)
    }

    const res = await transcribeAiAudioApi(wavBlob, 'voice.wav')
    promptText.value = res.text
    showToast('语音识别完成，正在解析...')
    await handleParse()
  } catch (err) {
    let msg = '语音转文字失败，请重试'
    if (axios.isAxiosError(err)) {
      const detail = err.response?.data?.detail
      if (typeof detail === 'string' && detail) {
        msg = detail
      }
    }
    showFailToast(msg)
  } finally {
    transcribing.value = false
  }
}

async function handleParse(): Promise<void> {
  const trimmed = promptText.value.trim()
  if (!trimmed) {
    showFailToast('请先说话或输入想执行的操作描述')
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

onBeforeUnmount(() => {
  clearTimersAndWebAudio()
})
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
          <div class="ai-sub">支持语音或文字：补记账、报销抵消、改持仓份额、删基金或配置定投规则</div>
        </div>

        <div class="ai-body">
          <button
            type="button"
            class="voice-btn"
            :class="{ 'voice-btn--recording': recording, 'voice-btn--busy': transcribing }"
            :disabled="transcribing || parsing"
            @click="toggleVoiceRecording"
          >
            <van-icon :name="recording ? 'stop-circle-o' : 'audio'" size="20" />
            <span v-if="recording">正在录音 {{ recordingSeconds }}s · 点击结束并识别</span>
            <span v-else-if="transcribing">正在识别语音并解析操作...</span>
            <span v-else>点击语音输入（说完再点一次自动转文字并解析）</span>
          </button>

          <textarea
            v-model="promptText"
            rows="3"
            class="ai-textarea"
            placeholder="也可以直接输入，如：帮我把微信张三转的10块抵消掉支付宝阿里云那笔"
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

.voice-btn {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 12px 14px;
  border-radius: 12px;
  border: 1px solid #ffc9c9;
  background: #fff5f5;
  color: #cf1322;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.voice-btn--recording {
  background: #df4244;
  border-color: #df4244;
  color: #ffffff;
  animation: pulse-mic 1.2s infinite ease-in-out;
}

.voice-btn--busy {
  opacity: 0.7;
  cursor: wait;
}

@keyframes pulse-mic {
  0%,
  100% {
    box-shadow: 0 0 0 0 rgba(223, 66, 68, 0.45);
  }
  50% {
    box-shadow: 0 0 0 8px rgba(223, 66, 68, 0);
  }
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
