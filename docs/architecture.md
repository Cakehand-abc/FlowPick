# FlowPick 架构设计说明

## 1. 项目定位与约束
- 形态：单人自用 Android 记账 App（免备案、免应用商店审核）
- 仓库模式：单仓双独立目录（backend/ 与 app/），后续可用 git subtree split 零痛点拆仓
- 技术栈：
  - 后端：Python 3.11+ / FastAPI / SQLAlchemy 2.0 Async / Alembic / PostgreSQL 16
  - 客户端：Vue 3 / Vite / TypeScript / Pinia / Vant 4 / ECharts / Capacitor (Android Only)

## 2. 金额与事务规范
- 所有金额字段统一使用 BIGINT 以「分」存储（字段后缀 _cents），严禁使用 FLOAT/DOUBLE。
- 任何流水的创建、修改、逻辑删除必须在同一数据库事务内原子更新 accounts.balance_cents。
- 流水表预留 client_tx_id (UUID) 与 updated_at，兼容二期 SQLite 离线记账与增量同步。

## 3. 核心表规划（Phase 1 落库）
- users: 单用户/多用户账号与密码哈希
- ledgers: 账本表（默认创建日常账本）
- accounts: 资金账户（微信、支付宝、银行卡、现金）与实时余额
- categories: 收支分类（支持系统预设与自定义）
- transactions: 流水主表（含联合索引 user_id + ledger_id + occurred_at）
- budgets: 月度总预算与分类预算

## 4. Android 原生权限演进
- Phase 0-3：标准 Vue 3 Web + Capacitor 打包 APK，局域网/自建服务明文直连。
- Phase 4：在 app/android 下扩展 NotificationListenerService（支付通知捕获）与悬浮窗极速入账。
