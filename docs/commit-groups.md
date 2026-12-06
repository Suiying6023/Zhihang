# 发布提交导航

发布提交按以下模块组织，日期使用实际发布整理时间；历史里程碑见 [provenance.md](provenance.md)。本次解耦修改不回填到旧日期。

| 顺序 | 提交标题 | 精确文件范围 |
|---|---|---|
| 1 | `init: add SQLite business schema and release configuration` | `.gitignore`、`.gitattributes`、`requirements.txt`、`src/zhihang/__init__.py`、`src/zhihang/db.py` |
| 2 | `feat: add synthetic scoring and simulated channel boundaries` | `src/zhihang/scorer.py`、`src/zhihang/preferences.py`、`src/zhihang/staffing_terms.txt`、`src/zhihang/adapters.py` |
| 3 | `feat: preserve evidence-linked drafts and paced delegation` | `src/zhihang/engine.py`、`src/zhihang/forger.py` |
| 4 | `feat: expose standalone synthetic workbench and local inbox` | `src/zhihang/conversations.py`、`src/zhihang/web.py`、`demo/__init__.py`、`demo/run_demo.py`、`demo/seed_demo_db.py`、`demo/workbench.py`、`demo/demo.html`、`demo/demo.js`、`demo/demo.css` |
| 5 | `test: verify offline workflows and document historical evidence` | `tests/test_demo.py`、`tests/test_existing_flows.py`、`scripts/smoke_demo.py`、`README.md`、`docs/evidence.md`、`docs/provenance.md`、`docs/validation.md`、`docs/commit-groups.md` |

根提交同时包含 MIT 许可证；Git 署名使用项目所有者的公开昵称和隐私邮箱。`runtime/` 与环境文件不进入任何提交。
