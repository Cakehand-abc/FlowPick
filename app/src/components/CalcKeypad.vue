<script setup lang="ts">
import { computed } from 'vue'

import { appendCalcKey, evaluateExpressionToCents, hasPendingOperator } from '@/utils/calc'

const props = withDefaults(
  defineProps<{
    modelValue: string
    submitting?: boolean
  }>(),
  {
    submitting: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
  submit: [cents: number]
  error: [message: string]
}>()

const hasOp = computed(() => hasPendingOperator(props.modelValue))

const keys = [
  ['7', '8', '9', '⌫'],
  ['4', '5', '6', '+'],
  ['1', '2', '3', '-'],
  ['.', '0', 'C', 'ACTION'],
]

function handleKeyPress(key: string): void {
  if (key === 'ACTION') {
    if (hasOp.value) {
      const res = evaluateExpressionToCents(props.modelValue)
      if (!res.ok) {
        const msg =
          res.reason === 'overflow'
            ? '金额超出上限'
            : res.reason === 'non_positive'
              ? '金额必须大于 0'
              : '表达式格式无效'
        emit('error', msg)
        return
      }
      emit('update:modelValue', res.formatted)
      return
    }

    if (props.submitting) {
      return
    }
    const res = evaluateExpressionToCents(props.modelValue)
    if (!res.ok) {
      emit('error', res.reason === 'overflow' ? '金额超出上限' : '请输入大于 0 的金额')
      return
    }
    emit('submit', res.cents)
    return
  }

  emit('update:modelValue', appendCalcKey(props.modelValue, key))
}
</script>

<template>
  <div class="calc-keypad">
    <div v-for="(row, rIdx) in keys" :key="rIdx" class="calc-row">
      <button
        v-for="key in row"
        :key="key"
        type="button"
        class="calc-btn"
        :class="{
          'calc-btn--action': key === 'ACTION',
          'calc-btn--op': ['⌫', '+', '-', 'C'].includes(key),
        }"
        :disabled="key === 'ACTION' && !hasOp && submitting"
        @click="handleKeyPress(key)"
      >
        <template v-if="key === 'ACTION'">
          {{ hasOp ? '=' : submitting ? '提交中...' : '完成' }}
        </template>
        <template v-else>
          {{ key }}
        </template>
      </button>
    </div>
  </div>
</template>

<style scoped>
.calc-keypad {
  background: #f2f3f5;
  padding: 8px 8px calc(8px + env(safe-area-inset-bottom));
  display: flex;
  flex-direction: column;
  gap: 6px;
  user-select: none;
}

.calc-row {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 6px;
}

.calc-btn {
  height: 48px;
  border: none;
  border-radius: 10px;
  background: #ffffff;
  color: #1d2129;
  font-size: 20px;
  font-weight: 600;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: opacity 0.12s ease;
}

.calc-btn:active {
  opacity: 0.72;
}

.calc-btn--op {
  background: #e8eef7;
  color: #1677ff;
  font-size: 18px;
}

.calc-btn--action {
  background: #1677ff;
  color: #ffffff;
  font-size: 17px;
}

.calc-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
