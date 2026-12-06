# 职航 Zhihang

> **面向真实求职工作流的本地决策引擎与多阶段执行工作台**

**[🚀 在线体验工作台 Demo →](https://zhihang.suiying.us/)**

[![Tests: 22/22](https://img.shields.io/badge/tests-22%2F22_passed-2f6f4e)](docs/validation.md)
[![HTTP Smoke: Passed](https://img.shields.io/badge/HTTP_smoke-passed-2f6f4e)](docs/validation.md)
[![Python: 3.12](https://img.shields.io/badge/Python-3.12-3776ab)](requirements.txt)
[![License: MIT](https://img.shields.io/badge/License-MIT-4b5563)](LICENSE)

`Python 3.12` · `FastAPI` · `SQLite WAL` · `Pydantic` · `FTS5` · `AST SQL Sandbox`

---

## 核心痛点与架构定位

在高频求职与沟通场景中，工程上存在三个核心痛点：
1. **信息割裂与噪声高**：岗位标题、平台结构化年限字段与 JD 正文条件经常冲突，职责拼盘岗与高风险企业混杂。
2. **多版本事实与材料失真**：个人项目事实迭代修改后，历史已发出材料与未发出草稿若缺乏版本边界，极易出现事实交叉引用错误或覆盖历史证据。
3. **执行与风控耦合**：主动投递节流、即时来信响应、重复消息去重与高风险决策（约面、谈薪、缺依据追问）需要清晰的状态机与人工介入边界。

职航采用**「本地决策与执行基座 + 可插拔外部数据源适配层」**架构：
- 个人自用环境中通过独立只读适配层（`job-source/1` 契约）持续接入并处理 **10,900+ 真实招聘岗位与 11,551 份 JD 正文版本**；
- 公开仓库与公网在线 Demo 通过同一适配器接口挂载脱敏沙箱数据集，完整运行资格评分引擎、SQLite 触发器不可变护栏、来信分流与材料版本控制。

```mermaid
flowchart TB
    ADAPTER["外部数据源 / 脱敏沙箱<br/>(job-source/1 只读契约)"] --> STAGEA["Stage A：结构化条件 + P9 标签准入过滤"]
    STAGEA --> STAGEB["Stage B：100 分可解释排序 (35+30+20+15) & 风险降权"]
    STAGEB --> DB[("SQLite WAL 状态库<br/>机会 · 事实 · 材料 · 幂等队列")]
    FACT["带来源证据的个人事实库"] --> DB
    DB <--> ENGINE["业务引擎：草稿重算 · 技能缺口 · 委托状态机"]
    ENGINE <--> UI["FastAPI + 中文工作台"]
    MSG["渠道来信"] --> INBOX["账号隔离 · 幂等去重 · 事务落库"]
    INBOX --> ENGINE
    ENGINE --> DRAFT["客观问答：锚定 fact_id 生成回复草稿"]
    ENGINE --> HUMAN["约面 / 谈薪 / 缺依据：转入人工待办"]
    ENGINE --> QUEUE["双通道幂等队列：主动节流 vs 即时响应"]
```

---

## 四大工程设计亮点

### 1. 架构解耦与只读数据源契约 (`job-source/1`)
来源采集与本地决策状态彻底解耦。核心引擎仅消费规范化的 `job-source/1` 岗位契约与渠道抽象接口，将岗位正文取得时间、变更时间与活跃度观测窗口和业务状态（机会池、草稿版本、委托状态）分离落库，避免外部来源抖动污染本地业务账本。

### 2. P9 21 项决策模型裁剪与可解释排序
拒绝让大模型“一把梭”做端到端黑盒打分，而是将经验年限交还结构化字段、技术栈匹配交给词表正则，让模型专注 21 项高价值语义判断（19 项通用 + 2 项领域）。
- **语义高一致**：在 164 份独立样本测试中，19 项通用标签的确定项匹配达 **99.83%（2987/2992）**，排除 `unstated` 后达 **99.07%（427/431）**；
- **可解释排序**：Stage A 过滤硬性准入门槛，Stage B 按 `35 + 30 + 20 + 15` 四维度评分，并对跨职能拼盘 JD 与小微高风险企业执行显式风险降权。

### 3. SQLite WAL 触发器护栏与双通道幂等队列
- **数据库级不可变护栏**：`materials` 表通过 SQLite 触发器锁定已发出（`sent`）材料的内容、引用 `fact_id` 列表与发送状态，从存储层杜绝历史证据篡改；个人事实迭代替换后保留旧版本，并自动标记未发草稿为 `stale` 触发重算；
- **双通道防重队列**：外发队列以唯一键保证幂等，区分**主动节流通道**（UTC+8 09:00–18:00、120–180s 随机间隔、日上限 150）与**即时响应通道**，执行投递前二次校验取消标记、人工接手状态与资格条件。

### 4. AST 只读 SQL 沙箱与 FTS5 + 短词混合检索
- **AST 只读沙箱**：分析查询经过抽象语法树（AST）校验，仅放行单条 `SELECT` 语句并强制访问白名单视图与只读连接，阻断越权表访问与写操作注入；
- **混合检索补齐双字词盲区**：针对中文技术关键词（如双字短词）在 FTS5 trigram 索引下的召回盲区，采用 **FTS5 + 参数化短词 `LIKE`** 分流混合检索，使关键词检索 **Hit@5 从 66.7%（8/12）提升至 100%（12/12）**、双字中文词召回从 **0/4 提升至 4/4**，所有引用均回查正文偏移与内容哈希。

---

## 实测指标

| 验证维度 | 测试范围与样本口径 | 实测结果 | 详细档案 |
|---|---|---:|---|
| P9 决策模型裁剪 | 164 份独立 JD 样本 × 19 项通用标签（3,116 项） | 确定项匹配 **99.83%（2987/2992）** | [evidence.md](docs/evidence.md) |
| P9 实质判定精度 | 排除 `unstated` 后的 431 项明确输出 | **99.07%（427/431）** | [evidence.md](docs/evidence.md) |
| 混合检索消融 | 关键词检索：纯 FTS5 vs FTS5 + 短词 `LIKE` | Hit@5 **66.7% → 100%**（双字词 **0/4 → 4/4**） | [evidence.md](docs/evidence.md) |
| 检索查询延迟 | 12 次检索算术平均耗时 | FTS5 **12.36 ms** / 混合 **16.12 ms** | [evidence.md](docs/evidence.md) |
| 核心引擎与工作台 | `unittest` 离线测试 + CLI/HTTP 端到端冒烟 | **22/22 测试全通** · **1/1 HTTP 冒烟通过** | [validation.md](docs/validation.md) |

---

## 本地快速启动

需要 Python 3.12 环境，在仓库根目录执行：

```bash
python -m venv .venv && .\.venv\Scripts\Activate.ps1
python -B -m pip install -r requirements.txt
python -X utf8 -B demo/run_demo.py --port 8781
```

> macOS / Linux 请使用 `source .venv/bin/activate` 激活虚拟环境；启动后访问 `http://127.0.0.1:8781/`（加 `--reset` 可重置 `runtime/demo.sqlite3`）。

运行完整单元测试与 HTTP 冒烟校验：

```bash
python -X utf8 -B -W ignore::DeprecationWarning -m unittest discover -s tests -v
python -X utf8 -B scripts/smoke_demo.py
```

---

## 仓库结构

- `src/zhihang/`：核心业务层（`db.py` 触发器与 Schema、`scorer.py` 准入与评分、`engine.py` 事实与队列、`retrieval.py` FTS5 混合检索与 `sqlglot` AST 只读 SQL 沙箱、`conversations.py` 来信闭环、`forger.py` 缺口聚合、`web.py` FastAPI 服务）
- `demo/`：中文交互工作台前端、启动入口与沙箱数据构建脚本
- `docs/`：[证据摘要](docs/evidence.md) · [验证记录](docs/validation.md) · [演进脉络](docs/provenance.md)
- `tests/` & `scripts/`：核心单元测试与自动化 HTTP 冒烟脚本

---

> 说明：公开仓默认挂载脱敏沙箱数据源，不含任何平台私有协议或个人求职数据。代码与文档采用 [MIT 许可证](LICENSE)。
