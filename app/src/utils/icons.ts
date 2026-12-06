export interface IconMeta {
  icon: string
  color: string
}

const CATEGORY_ICON_MAP: Record<string, IconMeta> = {
  food: { icon: 'hot-o', color: '#ff7a45' },
  coffee: { icon: 'hot-o', color: '#8b5a2b' },
  snack: { icon: 'gift-o', color: '#ff9c6e' },
  transport: { icon: 'logistics', color: '#1677ff' },
  express: { icon: 'send-gift-o', color: '#fa8c16' },
  shopping: { icon: 'shopping-cart-o', color: '#eb2f96' },
  daily: { icon: 'bag-o', color: '#13c2c2' },
  housing: { icon: 'wap-home-o', color: '#722ed1' },
  entertainment: { icon: 'music-o', color: '#fa8c16' },
  medical: { icon: 'shield-o', color: '#f5222d' },
  telecom: { icon: 'phone-o', color: '#2f54eb' },
  education: { icon: 'notes-o', color: '#52c41a' },
  cloud: { icon: 'cluster-o', color: '#1677ff' },
  digital: { icon: 'desktop-o', color: '#2f54eb' },
  pet: { icon: 'smile-o', color: '#fa8c16' },
  social: { icon: 'friends-o', color: '#eb2f96' },
  beauty: { icon: 'flower-o', color: '#f759ab' },
  sport: { icon: 'fire-o', color: '#ff4d4f' },
  travel: { icon: 'guide-o', color: '#13c2c2' },
  subscription: { icon: 'tv-o', color: '#722ed1' },
  'other-expense': { icon: 'ellipsis', color: '#8c8c8c' },
  salary: { icon: 'balance-o', color: '#52c41a' },
  bonus: { icon: 'gift-o', color: '#faad14' },
  investment: { icon: 'chart-trending-o', color: '#1677ff' },
  'other-income': { icon: 'gold-coin-o', color: '#13c2c2' },
  transfer: { icon: 'exchange', color: '#1677ff' },
  category: { icon: 'apps-o', color: '#86909c' },
}

const NAME_KEYWORD_TO_ICON_KEY: readonly [readonly string[], string][] = [
  [['快递', '物流', '邮寄', '驿站', '寄件'], 'express'],
  [['零食', '水果', '奶茶', '甜品', '茶饮'], 'snack'],
  [['云', '服务器', '软件', '工具', '域名'], 'cloud'],
  [['数码', '电子', '电脑', '手机'], 'digital'],
  [['宠物', '猫', '狗'], 'pet'],
  [['人情', '礼金', '红包', '聚会', '随礼'], 'social'],
  [['美妆', '护肤', '理发', '美容'], 'beauty'],
  [['运动', '健身', '球', '跑步'], 'sport'],
  [['旅游', '酒店', '机票', '门票'], 'travel'],
  [['会员', '订阅', '影音'], 'subscription'],
  [['转账', '收款'], 'transfer'],
  [['咖啡', '拿铁', '美式'], 'coffee'],
]

const ACCOUNT_ICON_MAP: Record<string, IconMeta> = {
  wechat: { icon: 'wechat-pay', color: '#07c160' },
  alipay: { icon: 'alipay', color: '#1677ff' },
  bank: { icon: 'credit-pay', color: '#fa8c16' },
  cash: { icon: 'gold-coin-o', color: '#52c41a' },
  credit: { icon: 'card', color: '#722ed1' },
  other: { icon: 'balance-list-o', color: '#86909c' },
}

export function resolveCategoryIcon(
  iconKey?: string | null,
  categoryName?: string | null,
): IconMeta {
  if (
    iconKey &&
    iconKey !== 'category' &&
    iconKey !== 'other-expense' &&
    iconKey !== 'other-income' &&
    CATEGORY_ICON_MAP[iconKey]
  ) {
    return CATEGORY_ICON_MAP[iconKey]
  }
  if (categoryName) {
    const lowered = categoryName.toLowerCase()
    for (const [keywords, mappedKey] of NAME_KEYWORD_TO_ICON_KEY) {
      if (keywords.some((kw) => lowered.includes(kw))) {
        return CATEGORY_ICON_MAP[mappedKey] ?? CATEGORY_ICON_MAP.category
      }
    }
  }
  if (iconKey && CATEGORY_ICON_MAP[iconKey]) {
    return CATEGORY_ICON_MAP[iconKey]
  }
  return CATEGORY_ICON_MAP.category
}

export function resolveAccountIcon(accountType?: string | null): IconMeta {
  if (!accountType) {
    return ACCOUNT_ICON_MAP.other
  }
  return ACCOUNT_ICON_MAP[accountType] ?? ACCOUNT_ICON_MAP.other
}
