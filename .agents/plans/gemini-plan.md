Phase 0 审查修复已全部闭环并提交，当前仓库基线干净、前后端与数据库全链路绿灯，可以正式进入 Phase 1：6 张核心业务表落库、Alembic 异步迁移与单人自用鉴权闭环。

下面给出可直接交给 Antigravity 实施的完整架构设计与分步计划（也可以让我直接批量写入骨架文件）。

一、核心数据模型与 PostgreSQL 约束设计

所有表统一使用 BIGINT 自增主键和带时区的时间戳（TIMESTAMP WITH TIME ZONE），金额字段全部使用 BIGINT 存储「分」，严禁浮点类型。

表名	核心字段	关键索引与防坑约束
users	id, username (varchar 64), password_hash (varchar 255), display_name (varchar 64), is_active (bool), created_at, updated_at	username 建唯一索引；密码使用 pwdlib 的 Argon2id 哈希
ledgers	id, owner_id (FK users.id), name (varchar 64), currency (varchar 8, 默认 CNY), is_default (bool), 时间戳	增加部分唯一索引：postgresql_where=text("is_default IS TRUE") 保证每个 owner_id 最多只有一个默认账本
accounts	id, user_id (FK users.id), name (varchar 64), type (varchar 32), balance_cents (bigint, 默认 0), sort_order (int), is_archived (bool), 时间戳	type 约束为 wechat / alipay / bank / cash / credit / other；支持软归档而非硬删，避免破坏历史流水外键
categories	id, user_id (FK users.id, 可空), type (varchar 16), name (varchar 32), icon (varchar 64), sort_order (int), is_archived (bool), 时间戳	user_id IS NULL 代表系统预设分类；type 约束为 expense / income
transactions	id, client_tx_id (UUID, 非空唯一), ledger_id (FK), user_id (FK), account_id (FK), target_account_id (FK, 可空), category_id (FK, 可空), type (varchar 16), amount_cents (bigint), occurred_at (timestamptz), note (varchar 255), is_deleted (bool), 时间戳	

1. CheckConstraint("amount_cents > 0") 杜绝负金额/零金额脏数据




2. type 约束为 expense / income / transfer，且 transfer 时必须有 target_account_id 且 target_account_id != account_id




3. 联合索引 (user_id, ledger_id, occurred_at) 加速按月分页与汇总




4. client_tx_id 为 Phase 4 离线记账与支付通知去重做幂等键


budgets	id, ledger_id (FK), category_id (FK, 可空), year_month (varchar 7, 如 2026-11), limit_cents (bigint), 时间戳	PostgreSQL NULL 唯一性避坑：拆成两个部分唯一索引——category_id IS NULL 时 (ledger_id, year_month) 唯一；category_id IS NOT NULL 时 (ledger_id, category_id, year_month) 唯一，防止同月重复建多个总预算；CheckConstraint("limit_cents >= 0")
二、Phase 1 接口契约（Auth 与冷启动状态）

鉴权统一采用 Authorization: Bearer <access_token> 请求头，不依赖 Cookie。

接口	方法	鉴权	请求 / 响应要点
/api/v1/auth/login	POST	公开	请求 { "username": "...", "password": "..." }；校验通过返回 { "access_token", "token_type": "bearer", "expires_in", "user": { "id", "username", "display_name" } }；失败统一返回 401（不区分用户名不存在或密码错误）
/api/v1/auth/me	GET	需 JWT	返回当前用户信息及 default_ledger_id、account_count、category_count，用于前端启动时验证 Token 有效性并拉取基础上下文
/api/v1/auth/change-password	POST	需 JWT	请求 { "old_password", "new_password" }（新密码不少于 8 位）；验证旧密码后更新 Argon2 哈希，返回 204
三、分步实施文件清单与改动思路
1. 后端：ORM 模型与 Alembic 异步迁移

新建 backend/app/models/base.py：封装 TimestampMixin（UTC 带时区 created_at / updated_at）。

新建 backend/app/models/{user,ledger,account,category,transaction,budget}.py：落地上述 6 张表，并在 backend/app/models/__init__.py 统一导出，确保 Alembic target_metadata = Base.metadata 完整识别。

新建 backend/alembic.ini 与 backend/alembic/env.py：

alembic.ini 中不硬编码数据库密码，在 alembic/env.py 里直接读取 settings.DATABASE_URL。

使用 SQLAlchemy 异步模式（async_engine_from_config + asyncio.run）执行迁移。

运行自动生成命令产出首个迁移脚本 backend/alembic/versions/0001_initial_schema.py。

2. 后端：Argon2 + JWT 安全层与幂等种子服务

新建 backend/app/core/security.py：

使用 pwdlib.PasswordHash.recommended() 实现 hash_password() / verify_password()。

使用 PyJWT 实现 create_access_token(user_id) / decode_access_token(token)（校验 exp、sub 与 type == "access"）。

新建 backend/app/api/deps.py：基于 HTTPBearer 实现 get_current_user 依赖注入，拦截缺失、伪造、过期 Token 或已停用账号并统一抛 401。

新建 backend/app/services/seed_service.py：

实现幂等的 bootstrap_owner_and_defaults(session)：

若无 OWNER_USERNAME，用 .env 中的 OWNER_USERNAME / OWNER_PASSWORD 创建唯一自用账号；

确保该用户拥有默认账本「日常账本」；

若该用户尚无账户，初始化 4 个常用账户（微信零钱、支付宝、储蓄卡、现金，初始余额均为 0 分）；

若系统预设分类为空，写入 10 个支出分类（餐饮、交通、购物、日用、住房、娱乐、医疗、通讯、学习、其他支出）与 4 个收入分类（工资、奖金、理财、其他收入）。

支持命令行独立运行 python -m app.services.seed_service，同时在 app/main.py 的 lifespan 中仅当 settings.APP_ENV != "test" 时安全执行（避免单测强依赖外部进程）。

新建 backend/app/schemas/auth.py 与 backend/app/api/v1/auth.py：实现 3 个鉴权接口并在 backend/app/api/v1/__init__.py 注册路由。

3. 后端：补齐数据库与鉴权集成测试

新建 backend/tests/conftest.py 与 backend/tests/test_auth.py：

复用本地 Docker PostgreSQL（通过事务回滚或独立测试库隔离数据，避免用 SQLite 掩盖 PostgreSQL 的 UUID 和部分唯一索引行为）。

覆盖用例：种子初始化幂等性（执行两次不重复生成数据）、正确/错误凭据登录、/auth/me 携带有效/无效/缺失 Token 的状态码校验、修改密码后旧密码失效且新密码可登录、数据库约束拦截负金额与同月重复总预算。

4. 客户端（Vue 3 + Capacitor）：登录闭环与 401 守卫

修改 app/src/api/client.ts：

导出 getStoredToken / setStoredToken / clearStoredToken。

新增响应拦截器：捕获 401 时自动清空本地 Token 并触发已注册的登出回调（通过回调注册避免 client.ts 与 router 循环引用）。

新建 app/src/api/auth.ts 与 app/src/stores/auth.ts：封装登录、拉取 /auth/me 与退出登录状态管理。

新建 app/src/views/LoginView.vue：

Vant 4 移动端登录表单（账号 + 密码）。

自用 Android 关键体验：在登录页下方折叠提供一个「后端服务器地址」配置入口（复用 setStoredApiBaseUrl 校验逻辑），确保新装 APK 在登录前就能先填入局域网或自建服务器 IP。

修改 app/src/router/index.ts、app/src/App.vue、app/src/views/SettingsView.vue、app/src/views/HomeView.vue：

添加 /login（meta: { public: true }）与全局 router.beforeEach 路由守卫，未登录自动跳转登录页；登录页隐藏底部 van-tabbar。

在「设置」页展示当前登录账号并增加「退出登录」按钮；在「首页」展示默认账本名称与已初始化的账户/分类计数，直观验收闭环。

四、验收与验证命令

实施完成后按以下顺序验证，全部通过即宣告 Phase 1 达标：

PowerShell
# 1. 执行数据库迁移与幂等种子初始化（在 backend/ 目录）
cd backend
.\.venv\Scripts\Activate.ps1
alembic upgrade head
python -m app.services.seed_service
# 再次执行验证幂等性（不应报错或产生重复记录）
python -m app.services.seed_service

# 2. 后端全量测试与代码规范检查
pytest -v
ruff check .

# 3. 前端类型检查与生产构建（在 app/ 目录）
cd ..\app
pnpm typecheck
pnpm build


端到端人工验收点：

浏览器访问 http://localhost:5173，未登录时自动重定向到 /login 且底部导航栏隐藏。

输入错误密码提示登录失败；输入 .env 中的 OWNER_USERNAME / OWNER_PASSWORD 成功后进入首页，首页显示当前账号、默认「日常账本」、4 个账户与 14 个预设分类计数。

刷新页面仍保持登录态；手动清除 localStorage 中的 Token 或点击「设置 → 退出登录」后回到 /login。

你可以直接把这份计划交给本地 Antigravity 实施，完成后把 git diff 贴回给我做独立审查；或者如果你希望由我直接通过批量工具生成 Phase 1 的初始代码文件，告诉我一声即可开建。