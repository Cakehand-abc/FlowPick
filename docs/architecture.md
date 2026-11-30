# FlowPick 架构设计说明

## 1. 项目定位与约束
- 形态：单人自用 Android 记账 App（免备案、免应用商店审核）
- 仓库模式：单仓双独立目录（`backend/` 与 `app/`），后续可用 `git subtree split` 零痛点拆仓
- 技术栈：
  - 后端：Python 3.11+ / FastAPI / SQLAlchemy 2.0 Async / Alembic / PostgreSQL 16
  - 客户端：Vue 3 / Vite / TypeScript / Pinia / Vant 4 / ECharts / Capacitor (Android Only)

## 2. 金额与事务规范
- 所有金额字段统一使用 `BIGINT` 以「分」存储（字段后缀 `_cents`），严禁使用 `FLOAT/DOUBLE`。
- 任何流水的创建、修改、逻辑删除必须在同一数据库事务内按账户 ID 升序加行锁（`FOR UPDATE`），原子更新 `accounts.balance_cents`。
- 流水表预留 `client_tx_id` (`UUID`) 与 `updated_at`，兼容离线记账、支付采集去重与增量同步。
- `occurred_at` 统一以 UTC `TIMESTAMPTZ` 存储，按月统计与筛选以 `Asia/Shanghai`（`UTC+8`）自然月边界为准。

## 3. 核心表规划（Phase 1 落库 + Phase 2 扩展）
- `users`: 单用户/多用户账号与 Argon2id 密码哈希
- `ledgers`: 账本表（默认创建日常账本，部分唯一索引保证每用户至多一个默认账本）
- `accounts`: 资金账户（微信、支付宝、银行卡、现金等）与实时余额；含可选 `card_last4`（4 位卡号尾号）供银行邮件匹配
- `categories`: 收支分类（支持系统预设 `user_id IS NULL` 与用户自定义）
- `transactions`: 流水主表（含联合索引 `user_id + ledger_id + occurred_at`、`client_tx_id` 唯一幂等键）
- `budgets`: 月度总预算与分类预算

## 4. 自动记账双引擎与待确认入账池（Phase 4A / 4B）
- **Phase 4A（后端免费银行动账邮件引擎，优先落地）**：
  - 利用银行动账邮件免费且自带卡号尾号、精确金额、交易时间与商户摘要的特性，在 Python 后端通过 IMAP 定时轮询 / IDLE 监听采集（正则优先、大模型兜底解析），不受安卓后台杀进程影响。
- **Phase 4B（安卓原生通知增强与离线同步）**：
  - 在 `app/android` 下扩展 `NotificationListenerService` 与悬浮窗快记，补齐不走银行邮件的「微信零钱 / 支付宝余额」消费，并接入本地 SQLite 离线优先与增量同步。
- **统一待确认入账池（`pending_transactions`）防重复入账**：
  - 微信/支付宝绑定银行卡消费会同时产生手机支付通知与银行动账邮件；所有自动采集通道统一先写入 `pending_transactions` 池，按 **±5 分钟内同金额、同方向（支出/收入）** 做去重合并；用户一键确认分类后，统一调用 Phase 2 的 `create_transaction` 原子事务落库，绝不绕过核心账务逻辑。

## 5. 全阶段路线图
- **Phase 0**（已验收 `c7d236d`）：单仓双目录骨架、Docker PostgreSQL、健康探针
- **Phase 1**（已验收 `8ee6b0b`）：6 张核心表、Alembic 迁移、Argon2+JWT、登录与离线容错守卫
- **Phase 2**（当前实施）：3 秒极速记账闭环（账户/分类/流水原子事务 + `card_last4` + 计算器键盘 + 流水首页）
- **Phase 3**（待启动）：ECharts 月度统计报表、月总/分类预算预警、账户与分类管理页、CSV 导出
- **Phase 4A**（规划中）：后端 IMAP 银行动账邮件采集、`pending_transactions` 待确认池与去重合并
- **Phase 4B**（规划中）：Capacitor Android APK 打包、通知栏监听/悬浮窗原生插件、SQLite 离线同步
- **Phase 5**（可选）：一句话 AI 记账 / 小票 OCR、自建服务器部署与自动备份
