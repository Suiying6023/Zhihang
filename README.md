# Zhihang

事件驱动的个人求职异步 Agent 工作台：由后台持续推进常规筛选与跟进，仅在面试排期、薪资承诺等关键节点挂起并交由人确认。

在线体验：[https://zhihang.suiying.us/](https://zhihang.suiying.us/)

## 核心架构

```text
API / SSE ──▶ EventBus (PgSQL dedup) ──▶ AsyncDispatcher (SKIP LOCKED / Outbox)
                                               │
                                               ▼
MCP Recruiting Channel ◀── Outbox ──▶ ActivationWorker (LangGraph + AsyncPostgresSaver)
                                               │
                                    Policy Gate + pgvector Memory
```

- **事件驱动异步推进**：`EventBus` 基于 `dedup_key` 幂等落库并路由订阅关系；`AsyncDispatcher` 通过 `FOR UPDATE SKIP LOCKED` 与事务级 advisory lock 保障同实体事件串行有序消费，出站消息经 `Outbox` 统一限流、重试并复用幂等回执。
- **LangGraph Postgres HITL 断点恢复**：`ActivationWorker` 使用 `AsyncPostgresSaver` 持久化图状态。遇到需人工拍板的节点时通过 `interrupt()` 挂起并生成收件箱待办；用户决策后由 `Command(resume=...)` 从原 `thread_id` 断点无损续跑。
- **Policy 硬护栏**：`policy.decide()` 独立于模型执行，作为最终权限边界。支持 `L0 / L1 / L2` 自主分级，涉及薪资承诺、非授权面试排期等高风险意图由 Policy 强制截断并升级为人工审批，模型仅在授权范围内生成话术与学习计划。
- **MCP 渠道解耦**：通过 `OutboxChannel` 协议隔离外部平台交互，`McpRecruitingChannel` 封装招聘平台 MCP 工具调用、发送去重、限流开关与虚拟时钟，核心状态机不耦合具体平台协议。

## 快速启动与演示

**前置依赖**：WSL Docker Engine / Compose、Python 3.12+ (`uv`)、Node.js (`pnpm`)。

在项目根目录执行一键启动脚本：

```powershell
.\start-demo.cmd
```

脚本执行行为：
- 首次启动若根目录不存在 `.env`，自动从 `.env.example` 复制生成默认配置。
- 自动同步后端依赖、构建前端静态资源、拉起 `pgvector/pg16` 容器并启动服务。
- **无密钥沙盒模式**：`.env` 中 `LLM_PRIMARY_API_KEY` 与 `LLM_FALLBACK_API_KEY` 留空时，`LlmRouter` 自动切入确定性策略沙盒，无需配置外部模型密钥即可跑通完整事件流、HITL 审批断点与学习闭环。

出现 `Application startup complete` 后访问 `http://127.0.0.1:8782/`：
1. 点击顶部「**初始化**」注入候选人履历事实与种子岗位事件，触发自动回复与 `WAITING` 审批断点。
2. 在「**收件箱**」处理待确认的面试排期或薪资询问，观察 `Outbox` 幂等出站与时间线更新。
3. 点击「**投喂复盘 · 联动**」提交面试复盘，验证跨实体事件广播与结构化学习计划生成。

<details>
<summary>手动构建、前端开发与健康检查</summary>

```powershell
# 同步依赖与构建前端
uv sync --locked
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build

# 前端独立开发服务器
pnpm --dir frontend dev

# 检查数据库与服务健康状态
wsl --exec docker compose ps postgres
Invoke-RestMethod http://127.0.0.1:8782/api/health | Select-Object status,db,pgvector,llm_mode
```

公网反向代理部署时，按实际直连代理配置 `.env` 中的 `AUTH_TRUSTED_PROXIES`、`AUTH_OWNER_PASSWORD` 与固定 `AUTH_SESSION_SECRET`，并在 HTTPS 下设置 `AUTH_COOKIE_SECURE=true`。

</details>

## 核心模块入口

| 模块 | 职责 |
| --- | --- |
| [`backend/app/core/bus.py`](backend/app/core/bus.py) | 事件幂等落库、实体订阅路由与 SSE 实时推送 |
| [`backend/app/core/dispatcher.py`](backend/app/core/dispatcher.py) | 事件抢占消费、委托锁、`Outbox` 限流发送与幂等重试 |
| [`backend/app/core/worker.py`](backend/app/core/worker.py) · [`policy.py`](backend/app/core/policy.py) | LangGraph `AsyncPostgresSaver` 断点执行与 `L0/L1/L2` 权限护栏 |
| [`backend/app/ports/mcp_channel.py`](backend/app/ports/mcp_channel.py) · [`mcp_recruiting/server.py`](mcp_recruiting/server.py) | MCP 渠道适配、发送幂等回执与虚拟时钟模拟 |

## 质量验收

```powershell
uv run ruff check backend mcp_recruiting tests
uv run pyright backend mcp_recruiting tests
uv run pytest -v
pnpm --dir frontend build
```
