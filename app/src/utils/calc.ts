import { MAX_AMOUNT_CENTS } from './money.ts'

const MAX_EXPR_LEN = 40
const MAX_INT_DIGITS = 8
const MAX_DEC_DIGITS = 2
export const MAX_CALC_CENTS = MAX_AMOUNT_CENTS

export type CalcEvalResult =
  | { ok: true; cents: number; formatted: string }
  | { ok: false; reason: 'non_positive' | 'overflow' | 'invalid' }

export function hasPendingOperator(expr: string): boolean {
  return /[+-]/.test(expr.slice(1))
}

export function centsToEditableString(cents: number): string {
  const truncated = Math.trunc(cents)
  const sign = truncated < 0 ? '-' : ''
  const abs = Math.abs(truncated)
  const yuan = Math.floor(abs / 100)
  const fen = abs % 100
  if (fen === 0) {
    return `${sign}${yuan}`
  }
  if (fen % 10 === 0) {
    return `${sign}${yuan}.${Math.floor(fen / 10)}`
  }
  return `${sign}${yuan}.${String(fen).padStart(2, '0')}`
}

function getCurrentOperand(expr: string): string {
  const lastOpIdx = Math.max(expr.lastIndexOf('+'), expr.lastIndexOf('-'))
  return lastOpIdx === -1 ? expr : expr.slice(lastOpIdx + 1)
}

function parseOperandToCents(operand: string): number {
  const clean = operand.replace(/\.$/, '')
  if (!clean) {
    return 0
  }
  const [yuanPart, fenPart = ''] = clean.split('.')
  return Number(yuanPart) * 100 + Number(fenPart.padEnd(2, '0'))
}

export function appendCalcKey(expr: string, key: string): string {
  if (key === 'C') {
    return '0'
  }
  if (key === '⌫') {
    return expr.length <= 1 ? '0' : expr.slice(0, -1)
  }

  if (key === '+' || key === '-') {
    if (expr === '0') {
      return '0'
    }
    const lastChar = expr[expr.length - 1]
    if (lastChar === '+' || lastChar === '-') {
      return expr.slice(0, -1) + key
    }
    if (lastChar === '.') {
      const stripped = expr.slice(0, -1)
      return stripped.length < MAX_EXPR_LEN ? stripped + key : expr
    }
    return expr.length < MAX_EXPR_LEN ? expr + key : expr
  }

  if (key === '.') {
    if (expr.length >= MAX_EXPR_LEN) {
      return expr
    }
    const lastChar = expr[expr.length - 1]
    if (lastChar === '+' || lastChar === '-') {
      return expr.length + 2 <= MAX_EXPR_LEN ? `${expr}0.` : expr
    }
    const current = getCurrentOperand(expr)
    if (current.includes('.')) {
      return expr
    }
    return `${expr}.`
  }

  if (/^\d$/.test(key)) {
    if (expr.length >= MAX_EXPR_LEN) {
      return expr
    }
    const current = getCurrentOperand(expr)
    if (current === '0') {
      if (key === '0') {
        return expr
      }
      return expr.slice(0, -1) + key
    }
    if (current.includes('.')) {
      const decPart = current.split('.')[1] ?? ''
      if (decPart.length >= MAX_DEC_DIGITS) {
        return expr
      }
      return `${expr}${key}`
    }
    if (current.length >= MAX_INT_DIGITS) {
      return expr
    }
    return `${expr}${key}`
  }

  return expr
}

export function evaluateExpressionToCents(expr: string): CalcEvalResult {
  const clean = expr.replace(/[+\-.]+$/, '')
  if (!clean) {
    return { ok: false, reason: 'non_positive' }
  }
  if (!/^\d+(\.\d{0,2})?([+-]\d+(\.\d{0,2})?)*$/.test(clean)) {
    return { ok: false, reason: 'invalid' }
  }

  let total = 0
  let op = '+'
  let idx = 0
  while (idx < clean.length) {
    let nextOpIdx = clean.length
    for (let i = idx; i < clean.length; i += 1) {
      if (clean[i] === '+' || clean[i] === '-') {
        nextOpIdx = i
        break
      }
    }
    const token = clean.slice(idx, nextOpIdx)
    const cents = parseOperandToCents(token)
    total = op === '+' ? total + cents : total - cents
    if (nextOpIdx < clean.length) {
      op = clean[nextOpIdx]
      idx = nextOpIdx + 1
    } else {
      break
    }
  }

  if (total > MAX_CALC_CENTS) {
    return { ok: false, reason: 'overflow' }
  }
  if (total <= 0) {
    return { ok: false, reason: 'non_positive' }
  }
  return { ok: true, cents: total, formatted: centsToEditableString(total) }
}
