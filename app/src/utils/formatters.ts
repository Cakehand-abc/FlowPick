export function getBudgetColor(status: 'normal' | 'warning' | 'exceeded'): string {
  if (status === 'exceeded') {
    return '#f5222d'
  }
  if (status === 'warning') {
    return '#fa8c16'
  }
  return '#1677ff'
}

export function formatYearMonthTitle(yearMonth: string): string {
  const [y, m] = yearMonth.split('-')
  return `${y}年${m}月`
}

export function getShanghaiYearMonth(date: Date = new Date()): string {
  const utcMs = date.getTime() + date.getTimezoneOffset() * 60_000
  const bjt = new Date(utcMs + 8 * 3_600_000)
  const y = bjt.getFullYear()
  const m = String(bjt.getMonth() + 1).padStart(2, '0')
  return `${y}-${m}`
}

export function toShanghaiDateKey(iso: string): string {
  const d = new Date(iso)
  const utcMs = d.getTime() + d.getTimezoneOffset() * 60_000
  const bjt = new Date(utcMs + 8 * 3_600_000)
  const y = bjt.getFullYear()
  const m = String(bjt.getMonth() + 1).padStart(2, '0')
  const day = String(bjt.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}
