# 职航（Zhihang）

个人求职异步工作台。常规筛岗、跟进与资料检索在后台运行，只在需要确认（约面、谈薪、高风险承诺）、验收交付（岗前准备、复盘练习）或发送受阻时进入「待处理」。

在线地址：<https://interv.suiying.us/>（含 `#/portal` 双项目入口，可直达差旅报销预审 `/audit/`）

## 结构

- **事件与调度**（`backend/app/core/bus.py`、`dispatcher.py`）：基于 PostgreSQL 16 + `pgvector` 与 SQLAlchemy `asyncpg`。事件按 `dedup_key` 去重，消费与出站发送均拆为两段短事务，调模型或外发渠道期间不占数据库锁；SSE 实时推送 `processing` / `activation` / `attention` / `error` 状态。
- **执行与权限边界**（`worker.py`、`policy.py`、`tools.py`、`facts.py`、`materials.py`）：每次激活直接带入岗位档案、最近 15 条往来对话、分源事实和关联资料片段；模型可调用 `search_knowledge`、`check_schedule`（前后 60 分钟窗口）、`update_dossier`、`emit_feedback` 四个工具，并支持解析口语面试时间。人工接管、薪资/高风险承诺拦截和内部自评过滤由代码执行。
- **职港岗位池、决策打标与可配置筛排**（`ports/jobharbor.py`、`decision.py`、`scorer.py`）：只读接入 JobHarbor 公开岗位池（11,696 岗 / 7,949 家公司），通过 SQL 分页查询（`GET /api/opportunities`）与跟进委托解耦，支持单岗一键跟进（`POST /follow`）和按需 P9 决策打标（`POST /label`，按正文版本缓存）；21 项基础过滤、外包/红线规则与打分加减分均支持通过 `GET/PATCH /api/screening-rules` 按需启用并实时重算。
- **资料库与岗前准备**（`memory.py`、`preparation.py`）：`documents` / `segments` 存岗位、工商、面经、复盘与带时间戳的录音转写，检索用 BM25 + 向量 RRF 融合，可按需或约面时生成岗前准备包。
- **模型观测、统一鉴权与双项目入口**（`llm.py`、`auth.py`、`api.py`、`frontend/src/ModelLogsView.tsx`、`GuestDrawer.tsx`、`PortalView.tsx`）：`llm_logs` 记录每次主/备/决策/兜底调用的 Token、耗时、工具调用与报错；支持管理员密码（7 天 `HttpOnly` Cookie）与管理员抽屉签发的可选时长二维码（`#/guest?t=...`）直登，一次扫码通行双站。提供 `GET /api/auth/verify`（供 Nginx `auth_request` 鉴权 `/audit/`）与本机回环 `POST /api/auth/consume-guest-quota`（双站共享单枚口令的 20 次云端模型调用配额，吊销即时失效）。`PortalView`（`#/portal`）提供职航与 `/audit/` 双项目切换入口。

## 本地启动

需要 WSL Docker、Python 3.12+（`uv`）和 Node.js（`pnpm`）：

```powershell
.\start.cmd
```

首次运行会从 `.env.example` 生成 `.env`，同步依赖、构建前端并拉起本地 Postgres 容器，就绪后访问 `http://127.0.0.1:8782/`。未填模型密钥时自动用本地规则模式运行。

数据初始化脚本：

```powershell
# 从本地 JobHarbor 只读同步全量公开岗位池（不新建跟进委托、不破坏现有档案与对话）
uv run python -X utf8 scripts/sync_jobharbor_pool.py --jobharbor-db <source.sqlite3路径>

# 用虚构的通用求职画像替换真实个人档案，并生成自然可演示状态
uv run python -X utf8 scripts/seed_showcase.py
```

## 验收命令（`ruff` / `pyright` / `pnpm build` 0 错，`pytest` 36 passed）

```powershell
uv run ruff check backend scripts tests
uv run pyright backend scripts tests
uv run pytest -q
pnpm --dir frontend build
```
