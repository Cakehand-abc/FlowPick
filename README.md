# FlowPick

单人自用 Android 记账 App（Vue 3 + Capacitor + FastAPI + PostgreSQL），采用单仓双目录结构。

## 目录结构
- backend/: FastAPI 异步后端服务
- app/: Vue 3 + Vite + Vant 4 + ECharts + Capacitor (Android) 客户端
- docs/: 架构与接口约定文档
- docker-compose.yml: 本地 PostgreSQL 16 编排（宿主机端口默认 5433）

## 快速启动

### 1. 启动本地数据库
~~~bash
docker compose up -d
~~~

### 2. 启动后端服务
~~~bash
cd backend
copy .env.example .env
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
~~~

验证接口：
- 健康检查：http://127.0.0.1:8000/api/v1/health
- Swagger 文档：http://127.0.0.1:8000/docs

### 3. 启动前端开发与 Android 同步
~~~bash
cd app
pnpm install
pnpm dev
# 构建并同步到 Android 工程
pnpm build
npx cap add android
npx cap sync android
~~~
