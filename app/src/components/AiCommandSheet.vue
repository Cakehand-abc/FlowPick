<script setup lang="ts">
import axios from 'axios'
import { showFailToast, showSuccessToast, showToast } from 'vant'
import { nextTick, onBeforeUnmount, ref } from 'vue'

import {
  executeAiActionsApi,
  parseAiActionsApi,
  transcribeAiAudioApi,
  type ParsedAiAction,
} from '@/api/aiActions'
import { paymentBridge } from '@/native/paymentBridge'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { notifyBudgetAlerts } from '@/utils/budgetAlerts'

interface ChatMessage {
  id: number
  role: 'user' | 'assistant'
  text: string
  actions?: ParsedAiAction[]
  status?: 'pending' | 'executed' | 'cancelled'
  execDetail?: string
}

const WELCOME_MSG: ChatMessage = {
  id: 1,
  role: 'assistant',
  text: '你好！按住下方说话或切文字，可直接帮你记账/改账/查账、自动建分类、修改止盈加仓与定投规则；删改等高危操作会先请你确认。',
}

const bookkeepingStore = useBookkeepingStore()

const showSheet = ref(false)
const inputMode = ref<'voice' | 'text'>('voice')
const textInput = ref('')
const busy = ref(false)
const executingId = ref<number | null>(null)
const recording = ref(false)
const cancelSlide = ref(false)
const recordingSeconds = ref(0)
const messages = ref<ChatMessage[]>([{ ...WELCOME_MSG }])
const chatBodyRef = ref<HTMLElement | null>(null)

let msgSeq = 2
let activePointerId: number | null = null
let holdStartY = 0
let holdStartAt = 0
let holdCancelledByRelease = false
let recordTimer: number | null = null
let webStream: MediaStream | null = null
let webAudioCtx: AudioContext | null = null
let webProcessor: ScriptProcessorNode | null = null
let webChunks: Float32Array[] = []
let webSampleRate = 16000

function actionTypeLabel(t: ParsedAiAction['action_type']): string {
  const labels: Record<ParsedAiAction['action_type'], string> = {
    create_transaction: '记账',
    update_transaction: '改流水',
    delete_transaction: '删流水',
    clear_transactions: '清空收支',
    create_category: '建分类',
    calibrate_account_balance: '校余额',
    set_default_account: '设默认卡',
    manage_pending: '待确认',
    delete_fund: '删基金',
    update_fund: '改基金',
    adjust_fund_holding: '调持仓',
    upsert_dca_schedule: '配定投',
    delete_dca_schedule: '删定投',
    upsert_strategy_rule: '配规则',
    delete_strategy_rule: '删规则',
    update_invest_config: '调风控',
    update_group_weights: '调权重',
    offset_reimbursement: '报销抵消',
    create_manual_fund_trade: '基金买卖',
  }
  return labels[t] ?? '操作'
}

async function scrollChatToBottom(): Promise<void> {
  await nextTick()
  if (chatBodyRef.value) {
    chatBodyRef.value.scrollTop = chatBodyRef.value.scrollHeight
  }
}

function pushMessage(msg: Omit<ChatMessage, 'id'>): ChatMessage {
  const created: ChatMessage = { id: msgSeq++, ...msg }
  messages.value.push(created)
  void scrollChatToBottom()
  return created
}

function clearChat(): void {
  messages.value = [{ ...WELCOME_MSG, id: msgSeq++ }]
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

async function sendUserCommand(rawText: string): Promise<void> {
  const text = rawText.trim()
  if (!text) return
  pushMessage({ role: 'user', text })
  busy.value = true
  try {
    const res = await parseAiActionsApi(text)
    const created = pushMessage({
      role: 'assistant',
      text: res.reply,
      actions: res.actions,
      status: res.actions.length > 0 ? 'pending' : undefined,
    })
    if (res.actions.length > 0 && !res.actions.some((a) => a.risk_level === 'danger')) {
      busy.value = false
      await handleExecuteMessage(created)
      return
    }
  } catch (err) {
    pushMessage({
      role: 'assistant',
      text: err instanceof Error ? err.message : '解析失败，请稍后重试。',
    })
  } finally {
    busy.value = false
  }
}

async function handleSendText(): Promise<void> {
  if (busy.value) return
  const text = textInput.value.trim()
  if (!text) return
  textInput.value = ''
  await sendUserCommand(text)
}

async function onHoldStart(e: PointerEvent): Promise<void> {
  if (busy.value || recording.value) return
  activePointerId = e.pointerId
  holdStartY = e.clientY
  holdStartAt = Date.now()
  holdCancelledByRelease = false
  cancelSlide.value = false
  recordingSeconds.value = 0

  try {
    ;(e.currentTarget as HTMLElement | null)?.setPointerCapture?.(e.pointerId)
  } catch {
    // ignore
  }

  if (paymentBridge.isNativeAndroid()) {
    try {
      const granted = await paymentBridge.requestMicrophonePermission()
      if (holdCancelledByRelease || activePointerId !== e.pointerId) {
        return
      }
      if (!granted) {
        showFailToast('请授予麦克风权限后再使用语音输入')
        activePointerId = null
        return
      }
      await paymentBridge.startVoiceRecording()
      if (holdCancelledByRelease) {
        try {
          await paymentBridge.stopVoiceRecording()
        } catch {
          // ignore
        }
        return
      }
      recording.value = true
      recordTimer = window.setInterval(() => {
        recordingSeconds.value += 1
        if (recordingSeconds.value >= 58) {
          void finishHoldRecording(false)
        }
      }, 1000)
    } catch {
      activePointerId = null
      showFailToast('启动录音失败，请检查麦克风权限')
    }
    return
  }

  if (!navigator.mediaDevices?.getUserMedia) {
    activePointerId = null
    showFailToast('当前浏览器不支持麦克风，请在 Android App 内按住说话')
    return
  }
  try {
    webChunks = []
    webStream = await navigator.mediaDevices.getUserMedia({ audio: true })
    if (holdCancelledByRelease) {
      clearTimersAndWebAudio()
      return
    }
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
        void finishHoldRecording(false)
      }
    }, 1000)
  } catch {
    activePointerId = null
    clearTimersAndWebAudio()
    showFailToast('无法访问麦克风，请允许录音权限')
  }
}

function onHoldMove(e: PointerEvent): void {
  if (!recording.value || activePointerId !== e.pointerId) return
  cancelSlide.value = holdStartY - e.clientY > 55
}

function onHoldEnd(e: PointerEvent): void {
  if (activePointerId !== e.pointerId) return
  holdCancelledByRelease = true
  activePointerId = null
  if (!recording.value) return
  const tooShort = Date.now() - holdStartAt < 350
  const shouldCancel = cancelSlide.value || tooShort
  void finishHoldRecording(shouldCancel, tooShort && !cancelSlide.value)
}

function onHoldCancel(e: PointerEvent): void {
  if (activePointerId !== e.pointerId) return
  holdCancelledByRelease = true
  activePointerId = null
  if (!recording.value) return
  void finishHoldRecording(true, false)
}

async function finishHoldRecording(discard: boolean, warnTooShort = false): Promise<void> {
  recording.value = false
  cancelSlide.value = false
  if (recordTimer !== null) {
    window.clearInterval(recordTimer)
    recordTimer = null
  }

  let wavBlob: Blob | null = null
  try {
    if (paymentBridge.isNativeAndroid()) {
      const res = await paymentBridge.stopVoiceRecording()
      if (!discard) {
        wavBlob = base64ToWavBlob(res.base64, res.mimeType)
      }
    } else {
      const chunksCopy = [...webChunks]
      const rate = webSampleRate
      clearTimersAndWebAudio()
      if (!discard) {
        wavBlob = encodeFloat32ChunksToWav(chunksCopy, rate)
      }
    }
  } catch {
    if (!discard) {
      showToast('未录到有效声音')
    }
    return
  }

  if (discard) {
    if (warnTooShort) {
      showToast('说话时间太短，请按住说话')
    }
    return
  }
  if (!wavBlob) return

  busy.value = true
  try {
    const res = await transcribeAiAudioApi(wavBlob, 'voice.wav')
    const spoken = res.text.trim()
    if (!spoken) {
      showToast('没有听清，请再说一遍')
      busy.value = false
      return
    }
    busy.value = false
    await sendUserCommand(spoken)
  } catch (err) {
    busy.value = false
    let msg = '语音识别失败，请重试'
    if (axios.isAxiosError(err)) {
      const detail = err.response?.data?.detail
      if (typeof detail === 'string' && detail) {
        msg = detail
      }
    }
    showFailToast(msg)
  }
}

async function handleExecuteMessage(msg: ChatMessage): Promise<void> {
  if (!msg.actions?.length || executingId.value !== null) return
  executingId.value = msg.id
  try {
    const res = await executeAiActionsApi(msg.actions)
    if (res.budget_alerts.length > 0) {
      void notifyBudgetAlerts(res.budget_alerts)
    }
    await bookkeepingStore.loadAll()
    window.dispatchEvent(new CustomEvent('flowpick:data-changed'))

    const okCount = res.executed_count
    const totalCount = res.results.length
    if (okCount === totalCount) {
      msg.status = 'executed'
      msg.execDetail = res.results.map((r) => r.detail).join('；')
      showSuccessToast(`已执行 ${okCount} 项操作`)
    } else {
      const failed = res.results.filter((r) => !r.ok).map((r) => `${r.summary}: ${r.detail}`)
      showFailToast(`成功 ${okCount}/${totalCount}：${failed[0] ?? '部分失败'}`)
    }
  } catch (err) {
    showFailToast(err instanceof Error ? err.message : '执行失败，请重试')
  } finally {
    executingId.value = null
  }
}

function handleCancelMessage(msg: ChatMessage): void {
  msg.status = 'cancelled'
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
      @click="showSheet = !showSheet"
    >
      <van-icon name="chat-o" size="16" />
      <span>AI 助手</span>
    </button>

    <div v-if="showSheet" class="ai-backdrop" @click="showSheet = false" />

    <div v-if="showSheet" class="ai-float-window" @click.stop>
      <div class="ai-header">
        <span class="ai-title">AI 助手</span>
        <div class="ai-header-actions">
          <button type="button" class="hdr-btn" @click="clearChat">清空对话</button>
          <button type="button" class="hdr-close" aria-label="关闭" @click="showSheet = false">
            <van-icon name="cross" size="16" />
          </button>
        </div>
      </div>

      <div ref="chatBodyRef" class="chat-body">
        <div
          v-for="msg in messages"
          :key="msg.id"
          class="chat-row"
          :class="msg.role === 'user' ? 'chat-row--user' : 'chat-row--assistant'"
        >
          <div class="bubble" :class="msg.role === 'user' ? 'bubble--user' : 'bubble--assistant'">
            <div class="bubble-text">{{ msg.text }}</div>

            <div v-if="msg.actions && msg.actions.length > 0" class="msg-actions">
              <div v-for="(act, idx) in msg.actions" :key="idx" class="action-chip">
                <van-tag
                  :type="act.risk_level === 'danger' ? 'danger' : 'primary'"
                  plain
                  class="action-tag"
                >
                  {{ actionTypeLabel(act.action_type) }}
                </van-tag>
                <span class="action-text">{{ act.summary }}</span>
              </div>

              <div v-if="msg.status === 'pending'" class="confirm-row">
                <van-button size="mini" plain round @click="handleCancelMessage(msg)">
                  取消
                </van-button>
                <van-button
                  size="mini"
                  :type="msg.actions.some((a) => a.risk_level === 'danger') ? 'danger' : 'primary'"
                  round
                  :loading="executingId === msg.id"
                  @click="handleExecuteMessage(msg)"
                >
                  确认执行
                </van-button>
              </div>
              <div v-else-if="msg.status === 'executed'" class="exec-done">
                ✓ {{ msg.execDetail || '已执行完成' }}
              </div>
              <div v-else-if="msg.status === 'cancelled'" class="exec-cancelled">已取消</div>
            </div>
          </div>
        </div>

        <div v-if="busy" class="chat-row chat-row--assistant">
          <div class="bubble bubble--assistant bubble--thinking">正在识别并解析...</div>
        </div>
      </div>

      <div class="wx-input-bar">
        <button
          type="button"
          class="wx-mode-btn"
          :aria-label="inputMode === 'voice' ? '切换键盘输入' : '切换语音输入'"
          @click="inputMode = inputMode === 'voice' ? 'text' : 'voice'"
        >
          <van-icon :name="inputMode === 'voice' ? 'edit' : 'volume-o'" size="20" />
        </button>

        <button
          v-if="inputMode === 'voice'"
          type="button"
          class="wx-hold-btn"
          :class="{ 'wx-hold-btn--active': recording, 'wx-hold-btn--cancel': cancelSlide }"
          @pointerdown.prevent="onHoldStart"
          @pointermove.prevent="onHoldMove"
          @pointerup.prevent="onHoldEnd"
          @pointercancel.prevent="onHoldCancel"
        >
          {{ recording ? (cancelSlide ? '松开手指，取消发送' : '松开 结束') : '按住 说话' }}
        </button>

        <template v-else>
          <input
            v-model="textInput"
            type="text"
            class="wx-text-input"
            placeholder="输入指令，如：把全部收支记录清空"
            @keyup.enter="handleSendText"
          />
          <van-button
            size="small"
            type="success"
            class="wx-send-btn"
            :disabled="!textInput.trim() || busy"
            @click="handleSendText"
          >
            发送
          </van-button>
        </template>
      </div>
    </div>

    <div v-if="recording" class="voice-hud" :class="{ 'voice-hud--cancel': cancelSlide }">
      <van-icon :name="cancelSlide ? 'replay' : 'audio'" size="32" />
      <div class="hud-time">{{ recordingSeconds }}s</div>
      <div class="hud-tip">{{ cancelSlide ? '松开手指，取消发送' : '手指上滑，取消发送' }}</div>
    </div>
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

.ai-backdrop {
  position: fixed;
  inset: 0;
  z-index: 115;
  background: rgba(15, 23, 42, 0.24);
}

.ai-float-window {
  position: fixed;
  left: 12px;
  right: 12px;
  bottom: 78px;
  height: 58vh;
  max-height: 500px;
  min-height: 350px;
  z-index: 120;
  border-radius: 18px;
  background: #ededed;
  box-shadow: 0 14px 40px rgba(15, 23, 42, 0.24);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.ai-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 11px 14px;
  background: #f7f7f7;
  border-bottom: 1px solid #e5e5e5;
}

.ai-title {
  font-size: 15px;
  font-weight: 700;
  color: #1d2129;
}

.ai-header-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.hdr-btn {
  border: none;
  background: transparent;
  color: #86909c;
  font-size: 12px;
  padding: 2px 4px;
}

.hdr-close {
  border: none;
  background: transparent;
  color: #4e5969;
  display: flex;
  align-items: center;
  padding: 2px;
}

.chat-body {
  flex: 1;
  overflow-y: auto;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.chat-row {
  display: flex;
}

.chat-row--user {
  justify-content: flex-end;
}

.chat-row--assistant {
  justify-content: flex-start;
}

.bubble {
  max-width: 84%;
  border-radius: 12px;
  padding: 9px 12px;
  font-size: 13px;
  line-height: 1.45;
  color: #1d2129;
  word-break: break-word;
}

.bubble--user {
  background: #95ec69;
  border-top-right-radius: 4px;
}

.bubble--assistant {
  background: #ffffff;
  border-top-left-radius: 4px;
}

.bubble--thinking {
  color: #86909c;
}

.msg-actions {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid #f2f3f5;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.action-chip {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 12px;
  line-height: 1.45;
  color: #4e5969;
  background: #f7f8fa;
  border-radius: 8px;
  padding: 6px 8px;
}

.action-tag {
  flex-shrink: 0;
  white-space: nowrap;
  border-radius: 6px;
  padding: 1px 6px;
  font-size: 11px;
}

.action-text {
  flex: 1;
  min-width: 0;
}

.confirm-row {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}

.exec-done {
  font-size: 12px;
  font-weight: 600;
  color: #00a870;
}

.exec-cancelled {
  font-size: 12px;
  color: #86909c;
}

.wx-input-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  background: #f7f7f7;
  border-top: 1px solid #e5e5e5;
}

.wx-mode-btn {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  border: 1px solid #d9d9d9;
  background: #ffffff;
  color: #1d2129;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.wx-hold-btn {
  flex: 1;
  height: 38px;
  border-radius: 8px;
  border: 1px solid #e5e5e5;
  background: #ffffff;
  color: #1d2129;
  font-size: 14px;
  font-weight: 600;
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
  -webkit-touch-callout: none;
}

.wx-hold-btn--active {
  background: #d9d9d9;
}

.wx-hold-btn--cancel {
  background: #ffe4e6;
  color: #cf1322;
}

.wx-text-input {
  flex: 1;
  height: 36px;
  box-sizing: border-box;
  border: 1px solid #e5e5e5;
  border-radius: 8px;
  background: #ffffff;
  padding: 0 10px;
  font-size: 13px;
  color: #1d2129;
  outline: none;
}

.wx-send-btn {
  flex-shrink: 0;
  border-radius: 8px;
}

.voice-hud {
  position: fixed;
  left: 50%;
  top: 40%;
  transform: translate(-50%, -50%);
  z-index: 200;
  width: 156px;
  padding: 18px 14px;
  border-radius: 16px;
  background: rgba(15, 23, 42, 0.82);
  color: #ffffff;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  pointer-events: none;
}

.voice-hud--cancel {
  background: rgba(207, 19, 34, 0.88);
}

.hud-time {
  font-size: 16px;
  font-weight: 700;
}

.hud-tip {
  font-size: 12px;
  text-align: center;
}
</style>
