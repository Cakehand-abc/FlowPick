import assert from 'node:assert/strict'
import test from 'node:test'

import { appendCalcKey, evaluateExpressionToCents } from './calc.ts'

function pressSeq(keys: string[]): string {
  let expr = '0'
  for (const k of keys) {
    expr = appendCalcKey(expr, k)
  }
  return expr
}

test('0.1 + 0.2 avoids float drift (30 cents / "0.3")', () => {
  const res = evaluateExpressionToCents('0.1+0.2')
  assert.deepEqual(res, { ok: true, cents: 30, formatted: '0.3' })
})

test('18.5 + 6.5 - 3.25 evaluates to 2175 cents ("21.75")', () => {
  const res = evaluateExpressionToCents('18.5+6.5-3.25')
  assert.deepEqual(res, { ok: true, cents: 2175, formatted: '21.75' })
})

test('leading zeros and max 2 decimal digits', () => {
  assert.equal(pressSeq(['0', '0', '5', '.', '2', '3', '4']), '5.23')
})

test('dot after operator auto-prefixes 0.', () => {
  const expr = pressSeq(['1', '2', '+', '.', '5'])
  assert.equal(expr, '12+0.5')
  const res = evaluateExpressionToCents(expr)
  assert.deepEqual(res, { ok: true, cents: 1250, formatted: '12.5' })
})

test('trailing dot stripped and consecutive operators replaced', () => {
  const expr = pressSeq(['1', '8', '.', '+', '-', '3'])
  assert.equal(expr, '18-3')
  const res = evaluateExpressionToCents(expr)
  assert.deepEqual(res, { ok: true, cents: 1500, formatted: '15' })
})

test('non-positive results return non_positive', () => {
  assert.deepEqual(evaluateExpressionToCents('10-20'), { ok: false, reason: 'non_positive' })
  assert.deepEqual(evaluateExpressionToCents('5-5'), { ok: false, reason: 'non_positive' })
})

test('overflow above 9,999,999,999 cents returns overflow', () => {
  assert.deepEqual(evaluateExpressionToCents('99999999+1'), { ok: false, reason: 'overflow' })
})

test('trailing operator or dot evaluates cleanly', () => {
  assert.deepEqual(evaluateExpressionToCents('18+'), { ok: true, cents: 1800, formatted: '18' })
  assert.deepEqual(evaluateExpressionToCents('25.'), { ok: true, cents: 2500, formatted: '25' })
})
