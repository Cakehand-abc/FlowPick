审查结论：主干闭环达标，存在 2 处高优先级逻辑/测试缺陷 与 4 处中优先级边界隐患

ed9cd72 的整体实现结构清晰：PostgreSQL 部分唯一索引、整型分金额规范、Argon2id + PyJWT 校验以及 create_savepoint 回滚隔离思路都落地得很扎实。但逐行核对上下文后，以下问题建议在进入 Phase 2（核心记账事务）前先做一轮小步加固提交。

一、高优先级问题（直接影响测试稳定性与移动端体验）
1. backend/app/main.py:13-18 —— lifespan 在单测期误触真实开发库，且数据库离线会导致无依赖单测崩溃（High / 逻辑与测试缺陷）

现状：lifespan 仅通过 if settings.APP_ENV != "test": 跳过种子初始化，但 backend/tests/conftest.py 和 backend/tests/test_health.py 并未将 APP_ENV 覆盖为 "test"。

后果：

每次执行 test_health.py（with TestClient(app)）时，都会在 lifespan 中连接并直接提交写入你的真实本地开发数据库；

一旦本地 Docker PostgreSQL 停机，连本应不依赖数据库的 test_health_check_returns_ok 和 test_readiness_check_returns_503_when_db_down 都会在 lifespan 阶段直接报错崩溃，失去离线单元测试能力。

修复建议：

在 backend/tests/conftest.py 顶部（导入 app.main 之前）设置 os.environ.setdefault("APP_ENV", "test")，或通过 monkeypatch 隔离；

在 main.py 的 lifespan 中捕获启动期初始化异常并记录清晰日志（或由启动脚本/迁移流程显式调用 seed_service，而非在每次重启都隐式建库写数据）。

2. app/src/router/index.ts:47-54 —— 断网或后端短暂不可达时会直接清空有效 Token 并踢回登录页（High / 移动端边界 Bug）

现状：

TypeScript
if (!authStore.me) {
  try {
    await authStore.fetchMe()
  } catch {
    authStore.logout()
    return { name: 'login', query: { redirect: to.fullPath } }
  }
}


后果：这是自用手机 App 的高频坑点——你已经登录并持有 7 天有效 JWT，在地铁断网、切 Wi-Fi 或家里电脑/自建后端刚重启时打开 App，fetchMe() 抛出网络超时（非 401），这段 catch 会无差别执行 authStore.logout() 把本地有效 Token 删掉并踢回登录页。后续 Phase 4 引入本地离线 SQLite 时，这段逻辑会直接破坏离线打开体验。

修复建议：真正的 401 失效已由 client.ts 响应拦截器统一登出；路由守卫的 catch 应区分错误类型：仅在 error.response?.status === 401 时登出跳 /login，遇到网络错误或 5xx 时保留 Token、放行进入页面并由首页/全局状态提示「后端离线，点击重试」。

二、中优先级问题（边界条件、并发幂等与安全细节）
3. app/src/stores/auth.ts:24-27 —— login() 在 fetchMe() 失败后残留脏 Token（Medium / 状态一致性 Bug）

现状：loginApi 成功后立即写入 localStorage 和 token.value，再调用 await fetchMe()。如果 fetchMe() 异常，页面停留在 /login 并弹出失败提示，但本地已经存上了 access_token（isAuthenticated 变成 true）。

修复建议：在 login() 的 catch 中若 fetchMe() 失败则清理已写入的 Token（或把 setStoredToken 放到登录流程确认完整成功之后），并在 LoginView.vue 中区分「401 账号密码错误」与「网络不可达/服务端异常」两种提示文案。

4. app/src/views/LoginView.vue:36-37 & app/src/api/client.ts:56-59 —— 登录后 redirect 缺少路径校验，且登录接口 401 触发全局登出回调（Medium / 边界与安全）

现状：

LoginView.vue 直接把 route.query.redirect 传给 router.replace(redirect)，未过滤 //... 或 /login 自身路径。

client.ts 响应拦截器对任意 401（包括 POST /api/v1/auth/login 输错密码）都会触发 clearStoredToken() + unauthorizedHandler()。

修复建议：

校验 redirect 必须以单个 / 开头且不是 /login（否则回退 '/'）；

在 client.ts 中跳过 /api/v1/auth/login 的 unauthorizedHandler 回调。

5. backend/app/models/transaction.py:31-35 & backend/app/models/budget.py:42 —— 数据库约束存在两处边界缺口（Medium / 数据完整性）

现状：

Transaction 的 ck_transactions_transfer_target 仅限制了 type == 'transfer' 时必须有合法 target_account_id，但允许 expense / income 流水写入非空 target_account_id，在 Phase 2 写余额原子联动逻辑时容易造成账目歧义。

Budget.year_month 仅限制了 String(7)，没有格式检查（如 "2026-99" 或 "invalid" 均可落库）。

修复建议：在下一份 Alembic 迁移中收紧为：

(type = 'transfer' AND target_account_id IS NOT NULL AND target_account_id != account_id) OR (type != 'transfer' AND target_account_id IS NULL)；

Budget 增加 CheckConstraint("year_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'", name="ck_budgets_year_month_format")。

6. backend/app/services/seed_service.py:71-109 & backend/app/api/v1/auth.py:96-110 —— 种子初始化非并发安全 & 改密后旧 JWT 仍有效（Medium / 并发与安全）

并发幂等：seed_service.py 通过先 count() 再批量插入初始化账户和分类；如果多 worker 同时启动，会因缺少唯一索引或行锁导致插入重复账户/分类（单人单 worker 自用风险低，但加上 pg_advisory_xact_lock 或按 (user_id, name) / 系统分类 (type, name) 做唯一约束会更稳健）。

改密失效：change_password 修改密码后不会使旧的 7 天有效 JWT 失效；如果后续部署到公网自建服务器，建议在 users 表加一个 token_version（整数，改密时自增）并写入 JWT payload，在 get_current_user 中比对即可零成本实现全端立即踢下线。

三、遗漏测试清单（backend/tests/test_auth.py）

当前 5 个集成用例覆盖了主路径，但以下关键边界尚未覆盖：

改密失败分支：旧密码错误应返回 400；新密码少于 8 位（或空白）应返回 422。

JWT 异常分支：过期 Token（exp 在过去）、错误 type（非 "access"）、用户被禁用（is_active=False）均应返回 401。

剩余数据库约束覆盖：

Transaction：amount_cents == 0、自转账（account_id == target_account_id）、转账缺失 target_account_id、普通支出误填 target_account_id（加约束后）；

Budget：负预算（limit_cents < 0）、同账本同月同分类重复预算（category_id IS NOT NULL 分支）；

Ledger：同一用户创建两个 is_default=True 默认账本应被部分唯一索引拦截。

四、加固实施清单与验证命令

建议在开 Phase 2 前先做一个轻量 fix(phase1) 提交收口上述高/中优先级问题：

目标文件	改动思路
backend/tests/conftest.py	顶部设置 os.environ.setdefault("APP_ENV", "test")，确保 test_health.py 不触碰真实开发库
backend/tests/test_auth.py	补齐改密失败、过期/禁用 Token、零金额/自转账/重复分类预算/重复默认账本等约束测试
backend/app/models/{transaction,budget}.py	收紧非转账 target_account_id IS NULL 约束与 year_month 正则约束，并生成 0002 小迁移
app/src/api/client.ts	跳过 /api/v1/auth/login 的 unauthorizedHandler 触发
app/src/stores/auth.ts	login() 内若 fetchMe() 失败则回滚清空 Token
app/src/router/index.ts	fetchMe() 捕获非 401 网络异常时保留 Token，不踢回登录页
app/src/views/LoginView.vue	校验 redirect 仅允许站内非 /login 相对路径，细化 401 与网络错误提示

验证命令：

PowerShell
# 1. 应用新增约束迁移并跑后端测试与规范检查
cd backend
.\.venv\Scripts\Activate.ps1
alembic upgrade head
pytest -v
ruff check .

# 2. 停掉后端服务或模拟断网验证：已登录状态下刷新前端页面，应保留 Token 而非被踢回 /login
cd ..\app
pnpm typecheck
pnpm build


修完这轮小加固后，就可以直接切入 Phase 2（3 秒极速记账闭环：流水增删改查与账户余额原子事务、计算器数字键盘 CalcKeypad.vue、分类图标网格与首页按日分组流水列表）。

加固完成后，需要我直接给出 Phase 2（极速记账事务与计算器键盘）的详细架构方案吗？
是