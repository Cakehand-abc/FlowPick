export interface IconMeta {
  icon: string
  color: string
}

const CATEGORY_ICON_MAP: Record<string, IconMeta> = {
  food: { icon: 'hot-o', color: '#ff7a45' },
  coffee: { icon: 'hot-o', color: '#8b5a2b' },
  transport: { icon: 'logistics', color: '#1677ff' },
  shopping: { icon: 'shopping-cart-o', color: '#eb2f96' },
  daily: { icon: 'bag-o', color: '#13c2c2' },
  housing: { icon: 'wap-home-o', color: '#722ed1' },
  entertainment: { icon: 'music-o', color: '#fa8c16' },
  medical: { icon: 'shield-o', color: '#f5222d' },
  telecom: { icon: 'phone-o', color: '#2f54eb' },
  education: { icon: 'notes-o', color: '#52c41a' },
  'other-expense': { icon: 'ellipsis', color: '#8c8c8c' },
  salary: { icon: 'balance-o', color: '#52c41a' },
  bonus: { icon: 'gift-o', color: '#faad14' },
  investment: { icon: 'chart-trending-o', color: '#1677ff' },
  'other-income': { icon: 'gold-coin-o', color: '#13c2c2' },
  transfer: { icon: 'exchange', color: '#1677ff' },
  category: { icon: 'apps-o', color: '#86909c' },
}

const ACCOUNT_ICON_MAP: Record<string, IconMeta> = {
  wechat: { icon: 'wechat-pay', color: '#07c160' },
  alipay: { icon: 'alipay', color: '#1677ff' },
  bank: { icon: 'credit-pay', color: '#fa8c16' },
  cash: { icon: 'gold-coin-o', color: '#52c41a' },
  credit: { icon: 'card', color: '#722ed1' },
  other: { icon: 'balance-list-o', color: '#86909c' },
}

export function resolveCategoryIcon(iconKey?: string | null): IconMeta {
  if (!iconKey) {
    return CATEGORY_ICON_MAP.category
  }
  return CATEGORY_ICON_MAP[iconKey] ?? CATEGORY_ICON_MAP.category
}

export function resolveAccountIcon(accountType?: string | null): IconMeta {
  if (!accountType) {
    return ACCOUNT_ICON_MAP.other
  }
  return ACCOUNT_ICON_MAP[accountType] ?? ACCOUNT_ICON_MAP.other
}
