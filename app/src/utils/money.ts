/**
 * Convert integer cents to formatted yuan string (e.g., 1250 -> "12.50").
 * Avoids floating-point drift in UI rendering.
 */
export function formatCents(cents: number): string {
  const sign = cents < 0 ? '-' : ''
  const abs = Math.abs(Math.trunc(cents))
  const yuan = Math.floor(abs / 100)
  const fen = String(abs % 100).padStart(2, '0')
  return `${sign}${yuan}.${fen}`
}

export const MAX_AMOUNT_CENTS = 9_999_999_999

/**
 * Convert decimal yuan input string (e.g., "18.5" or "18.50") to integer cents.
 */
export function yuanToCents(input: string): number {
  const normalized = input.trim()
  if (!/^\d+(\.\d{1,2})?$/.test(normalized)) {
    throw new Error(`Invalid amount format: ${input}`)
  }
  const [yuanPart, fenPart = ''] = normalized.split('.')
  const paddedFen = fenPart.padEnd(2, '0')
  const cents = Number(yuanPart) * 100 + Number(paddedFen)
  if (!Number.isSafeInteger(cents) || cents > MAX_AMOUNT_CENTS) {
    throw new Error(`Amount out of range: ${input}`)
  }
  return cents
}

/**
 * Convert signed decimal yuan input string (e.g., "-1200.50" for credit cards) to integer cents.
 */
export function signedYuanToCents(input: string): number {
  const normalized = input.trim()
  if (!/^-?\d+(\.\d{1,2})?$/.test(normalized)) {
    throw new Error(`Invalid amount format: ${input}`)
  }
  const isNeg = normalized.startsWith('-')
  const unsigned = isNeg ? normalized.slice(1) : normalized
  const cents = yuanToCents(unsigned)
  return isNeg ? -cents : cents
}
