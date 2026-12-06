<script setup lang="ts">
import axios from 'axios'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'

import {
  commitBillImportApi,
  previewBillImportApi,
  type BillImportCommitResponse,
  type BillImportPreviewResponse,
} from '@/api/billImport'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { formatCents } from '@/utils/money'

const router = useRouter()
const bookkeepingStore = useBookkeepingStore()

const fileInputRef = ref<HTMLInputElement | null>(null)
const selectedFile = ref<File | null>(null)
const zipPassword = ref('')
const guideCollapse = ref<string[]>([])
const skippedCollapse = ref<string[]>([])
const autoConfirm = ref(true)
const parsing = ref(false)
const committing = ref(false)
const preview = ref<BillImportPreviewResponse | null>(null)
const commitResult = ref<BillImportCommitResponse | null>(null)

const activeItems = computed(() =>
  (preview.value?.items ?? []).filter((item) => !item.is_duplicate),
)

function triggerFilePick(): void {
  fileInputRef.value?.click()
}

function handleFileChange(event: Event): void {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0] ?? null
  if (!file) return
  selectedFile.value = file
  preview.value = null
  commitResult.value = null
}

function formatDateTime(iso: string): string {
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

async function handlePreview(): Promise<void> {
  if (!selectedFile.value || parsing.value) return
  parsing.value = true
  commitResult.value = null
  try {
    const res = await previewBillImportApi(selectedFile.value, zipPassword.value)
    preview.value = res
    if (res.expense_count === 0) {
      showToast('解析完成：没有需要导入的新净支出')
    } else {
      showToast(`解析完成：可导入 ${res.expense_count} 笔净支出`)
    }
  } catch (err) {
    let msg = '解析账单失败，请检查文件格式或密码'
    if (axios.isAxiosError(err)) {
      const detail = err.response?.data?.detail
      if (typeof detail === 'string' && detail) {
        msg = detail
      }
    }
    showToast(msg)
  } finally {
    parsing.value = false
  }
}

async function handleCommit(): Promise<void> {
  if (!preview.value || committing.value || activeItems.value.length === 0) return
  committing.value = true
  try {
    const res = await commitBillImportApi({
      platform: preview.value.platform,
      items: activeItems.value,
      auto_confirm: autoConfirm.value,
      use_llm: true,
    })
    commitResult.value = res
    await bookkeepingStore.loadAll()
    showToast(
      `导入完成：入账 ${res.imported_confirmed_count} 笔，待确认 ${res.imported_pending_count} 笔`,
    )
  } catch {
    showToast('导入失败，请稍后重试')
  } finally {
    committing.value = false
  }
}

function resetImport(): void {
  selectedFile.value = null
  preview.value = null
  commitResult.value = null
  zipPassword.value = ''
  if (fileInputRef.value) {
    fileInputRef.value.value = ''
  }
}
</script>

<template>
  <div class="bill-page">
    <van-nav-bar title="微信/支付宝账单导入" left-arrow @click-left="router.back()" />

    <div class="bill-body">
      <div class="notice-banner">
        <van-icon name="shield-o" class="notice-icon" />
        <span>
          专为统计月度真实支出设计：自动剔除收入、纯转账收款、退回未领转账及全额退款，按实际扣除退款后的净额入账，并按交易单号与 ±5 分钟时间窗口自动去重。
        </span>
      </div>

      <van-collapse v-model="guideCollapse" class="guide-box">
        <van-collapse-item title="如何从微信 / 支付宝导出官方账单文件？" name="guide">
          <div class="guide-step">
            <div class="guide-title">1. 微信账单（推荐 CSV / XLSX / ZIP）</div>
            <p>
              打开微信 → 我 → 服务 → 钱包 → 账单 → 常见问题 → 下载账单 → 用于个人对账 →
              选择需要补录的日期范围，导出后将收到的文件（或解压密码）填入下方即可。
            </p>
            <div class="guide-title" style="margin-top: 8px">2. 支付宝账单（CSV / ZIP）</div>
            <p>
              打开支付宝 → 我的 → 账单 → 右上角「开具交易流水证明」→ 用于个人对账 →
              选择时间段申请导出，保存本地后直接上传。
            </p>
          </div>
        </van-collapse-item>
      </van-collapse>

      <div class="card">
        <input
          ref="fileInputRef"
          type="file"
          accept=".csv,.xlsx,.zip"
          class="hidden-file-input"
          @change="handleFileChange"
        />
        <button type="button" class="upload-dropzone" @click="triggerFilePick">
          <van-icon name="upgrade" class="upload-icon" />
          <div class="upload-title">
            {{ selectedFile ? selectedFile.name : '点击选择账单文件（CSV / XLSX / ZIP）' }}
          </div>
          <div class="upload-sub">
            {{
              selectedFile
                ? `${(selectedFile.size / 1024).toFixed(1)} KB · 点击可重新选择`
                : '支持微信支付、支付宝官方导出账单，最大 15 MB'
            }}
          </div>
        </button>

        <van-field
          v-model="zipPassword"
          label="ZIP 解压密码"
          placeholder="选填：如上传加密 ZIP，请填 6 位数字密码"
          clearable
          class="pwd-field"
        />

        <van-button
          type="primary"
          block
          round
          :loading="parsing"
          :disabled="!selectedFile"
          @click="handlePreview"
        >
          解析账单并自动过滤退款/收入
        </van-button>
      </div>

      <div v-if="commitResult" class="card result-card">
        <div class="result-title">
          <van-icon name="checked" color="#00b42a" size="22" />
          <span>账单导入完成</span>
        </div>
        <div class="stats-grid" style="margin-top: 12px">
          <div class="stat-item">
            <div class="stat-label">自动入账</div>
            <div class="stat-value stat-value--primary">
              {{ commitResult.imported_confirmed_count }} 笔
            </div>
          </div>
          <div class="stat-item">
            <div class="stat-label">进入待确认</div>
            <div class="stat-value">{{ commitResult.imported_pending_count }} 笔</div>
          </div>
          <div class="stat-item">
            <div class="stat-label">去重跳过</div>
            <div class="stat-value">{{ commitResult.skipped_duplicate_count }} 笔</div>
          </div>
          <div class="stat-item">
            <div class="stat-label">导入净支出</div>
            <div class="stat-value">¥ {{ formatCents(commitResult.total_imported_cents) }}</div>
          </div>
        </div>
        <div class="result-actions">
          <van-button size="small" type="primary" round block @click="router.replace('/')">
            回首页看明细
          </van-button>
          <van-button size="small" plain round block @click="resetImport">
            继续导入其他账单
          </van-button>
        </div>
      </div>

      <template v-else-if="preview">
        <div class="card">
          <div class="preview-header">
            <div class="preview-tags">
              <van-tag type="primary">
                {{ preview.platform === 'wechat' ? '微信支付账单' : '支付宝账单' }}
              </van-tag>
              <span v-if="preview.date_from && preview.date_to" class="date-range">
                {{ preview.date_from }} ~ {{ preview.date_to }}
              </span>
            </div>
            <span class="total-rows-text">共扫描 {{ preview.total_rows }} 行</span>
          </div>

          <div class="stats-grid">
            <div class="stat-item">
              <div class="stat-label">待导入净支出</div>
              <div class="stat-value stat-value--primary">
                {{ preview.expense_count }} 笔 · ¥{{ formatCents(preview.total_expense_cents) }}
              </div>
            </div>
            <div class="stat-item">
              <div class="stat-label">已剔除退款/退还</div>
              <div class="stat-value stat-value--warn">{{ preview.skipped_refund_count }} 笔</div>
            </div>
            <div class="stat-item">
              <div class="stat-label">已过滤收入/中性</div>
              <div class="stat-value">{{ preview.skipped_income_count }} 笔</div>
            </div>
            <div class="stat-item">
              <div class="stat-label">已去重跳过</div>
              <div class="stat-value">{{ preview.skipped_duplicate_count }} 笔</div>
            </div>
          </div>

          <div class="confirm-toggle">
            <div>
              <div class="toggle-title">AI 自动归类并直接入账</div>
              <div class="toggle-sub">
                开启后按规则与 DeepSeek 批量分类直接入账；关闭则仅放入「待确认账单」
              </div>
            </div>
            <van-switch v-model="autoConfirm" size="20" />
          </div>

          <van-button
            v-if="activeItems.length > 0"
            type="primary"
            block
            round
            :loading="committing"
            style="margin-top: 12px"
            @click="handleCommit"
          >
            确认导入 {{ activeItems.length }} 笔净支出（¥ {{ formatCents(preview.total_expense_cents) }}）
          </van-button>
          <van-empty
            v-else
            description="本账单中的支出已全部存在或已退款，无需重复导入"
          />
        </div>

        <van-collapse v-if="preview.skipped_samples.length > 0" v-model="skippedCollapse" class="guide-box">
          <van-collapse-item
            :title="`查看已自动剔除的退款/收入样本（展示前 ${preview.skipped_samples.length} 条）`"
            name="skipped"
          >
            <div v-for="(s, idx) in preview.skipped_samples" :key="idx" class="skipped-row">
              <div class="skipped-left">
                <div class="skipped-merchant">{{ s.merchant }}</div>
                <div class="skipped-reason">{{ s.occurred_at }} · {{ s.reason }}</div>
              </div>
              <div class="skipped-amt">¥{{ formatCents(s.amount_cents) }}</div>
            </div>
          </van-collapse-item>
        </van-collapse>

        <div v-if="activeItems.length > 0" class="card">
          <div class="section-subtitle">待导入净支出预览（共 {{ activeItems.length }} 笔）</div>
          <div v-for="item in activeItems" :key="item.external_id" class="tx-row">
            <div class="tx-left">
              <div class="tx-merchant">
                <span>{{ item.merchant }}</span>
                <van-tag v-if="item.partial_refund_cents > 0" type="warning" plain>
                  已扣退款 ¥{{ formatCents(item.partial_refund_cents) }}
                </van-tag>
              </div>
              <div class="tx-meta">
                {{ formatDateTime(item.occurred_at) }} · {{ item.payment_method || '默认账户' }}
                <span v-if="item.goods">· {{ item.goods }}</span>
              </div>
            </div>
            <div class="tx-amt">-¥{{ formatCents(item.amount_cents) }}</div>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.bill-page {
  min-height: 100vh;
  background: #f5f6f8;
  padding-bottom: 28px;
}

.bill-body {
  padding: 12px 14px 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.notice-banner {
  background: #fff7ed;
  border: 1px solid #fed7aa;
  color: #9a3412;
  border-radius: 12px;
  padding: 10px 12px;
  font-size: 12px;
  line-height: 1.5;
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.notice-icon {
  font-size: 16px;
  margin-top: 2px;
  flex-shrink: 0;
}

.guide-box {
  border-radius: 12px;
  overflow: hidden;
}

.guide-step {
  font-size: 12px;
  line-height: 1.6;
  color: #4e5969;
}

.guide-step p {
  margin: 4px 0 0;
}

.guide-title {
  font-weight: 600;
  color: #1d2129;
}

.card {
  background: #ffffff;
  border-radius: 14px;
  padding: 14px;
}

.hidden-file-input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}

.upload-dropzone {
  width: 100%;
  border: 1.5px dashed #c9cdd4;
  border-radius: 12px;
  background: #f7f8fa;
  padding: 20px 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}

.upload-icon {
  font-size: 28px;
  color: #1677ff;
}

.upload-title {
  font-size: 14px;
  font-weight: 600;
  color: #1d2129;
  word-break: break-all;
}

.upload-sub {
  font-size: 12px;
  color: #86909c;
}

.pwd-field {
  margin: 10px 0 12px;
  background: #f7f8fa;
  border-radius: 10px;
}

.preview-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.preview-tags {
  display: flex;
  align-items: center;
  gap: 8px;
}

.date-range,
.total-rows-text {
  font-size: 12px;
  color: #86909c;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.stat-item {
  background: #f7f8fa;
  border-radius: 10px;
  padding: 10px;
}

.stat-label {
  font-size: 11px;
  color: #86909c;
}

.stat-value {
  font-size: 14px;
  font-weight: 600;
  color: #1d2129;
  margin-top: 3px;
}

.stat-value--primary {
  color: #1677ff;
}

.stat-value--warn {
  color: #d97706;
}

.confirm-toggle {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid #f2f3f5;
}

.toggle-title {
  font-size: 13px;
  font-weight: 600;
  color: #1d2129;
}

.toggle-sub {
  font-size: 11px;
  color: #86909c;
  margin-top: 2px;
}

.section-subtitle {
  font-size: 13px;
  font-weight: 600;
  color: #1d2129;
  margin-bottom: 8px;
}

.tx-row,
.skipped-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 10px 0;
  border-bottom: 1px solid #f2f3f5;
}

.tx-row:last-child,
.skipped-row:last-child {
  border-bottom: none;
}

.tx-left,
.skipped-left {
  min-width: 0;
  flex: 1;
}

.tx-merchant {
  font-size: 14px;
  font-weight: 500;
  color: #1d2129;
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.tx-meta,
.skipped-reason {
  font-size: 11px;
  color: #86909c;
  margin-top: 2px;
}

.tx-amt {
  font-size: 14px;
  font-weight: 600;
  color: #1d2129;
  flex-shrink: 0;
}

.skipped-merchant {
  font-size: 13px;
  color: #4e5969;
}

.skipped-amt {
  font-size: 13px;
  color: #86909c;
  flex-shrink: 0;
}

.result-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 16px;
  font-weight: 600;
  color: #1d2129;
}

.result-actions {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 14px;
}
</style>
