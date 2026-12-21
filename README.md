# E-commerce After-Sales Agent

面向电商售后场景的智能体系统（**自建仿真环境**），覆盖 Agent Loop（ReAct + 自动纠错 → 轨迹驱动的自改进闭环）、Multi-Agent、RAG、MCP、Memory、上下文优化。

> **状态**：🚧 开发中 — Week 1 完成（数据底座、规则引擎、3 个 MCP Server、评测集 v1、trace、基线）。Week 2 进行中：**RAG 升级已完成并实测**（v2 dev：成功率 92.9% → 96.5%，引用正确率 63.6% → 100%，详见 [docs/rag_v0.2.md](docs/rag_v0.2.md)）；下一步接入自动纠错 / Verifier / 运行时经验库。

## 场景

消费者发起售后对话，Agent 理解诉求 → 查询订单/物流/商品 → 检索售后政策 → 生成方案 → 用户确认后执行（退款 / 补发 / 换货 / 价保）→ 独立复核 → 解决或带摘要转人工。

支持 4 类工单：**退货退款、物流异常、价保/优惠、换货/补发/部分退款**；支付纠纷、账户安全等一律转人工。

## 能力覆盖

| 方向 | 在本项目中的落点 |
|---|---|
| Agent Loop（ReAct） | 手写主循环：Thought → Action → Observation，结构化输出、最大步数/超时/token 预算 |
| 自动纠错 | 参数 Pydantic 校验 → 错误分类重试 → 带错误反思 → Verifier 独立复核 → 熔断转人工 |
| RSI 闭环 | 在线：纠错经验沉淀到经验库，相似错误检索注入；离线：轨迹落库 → 失败 自动归类 → 改 prompt/工具/检索 → 回归评测 → 版本对比 |
| Multi-Agent | Supervisor + 政策检索 / 订单执行 / 质检复核子 Agent，上下文隔离 |
| 上下文优化 | token 预算配额、工具结果压缩、历史摘要、结构化状态、前缀缓存 |
| RAG | 政策文档混合检索（BM25 + 向量）+ rerank + 强制引用 + 无依据拒答 |
| MCP | 3 个 MCP Server：`order-mcp`（只读）、`aftersale-mcp`（写 + 幂等 + 审计）、`kb-mcp` |
| Memory | 用户画像/偏好、历史工单、写入-合并-遗忘策略、PII 脱敏 |

**红线**：金额由确定性规则引擎计算，LLM 只负责选规则与解释；写操作必须用户确认 + 幂等 + 审计。

## 架构

```
用户 ─▶ FastAPI ─▶ Memory 加载 ─▶ 上下文预算管理 ─▶ Supervisor（分诊/路由）
                                                     ├─▶ 政策检索 Agent ─▶ kb-mcp（RAG）
                                                     └─▶ 订单执行 Agent ─▶ order-mcp / aftersale-mcp
                                                              │
                                                              ▼
                                                        Verifier 复核
                                                              │
                                       RESOLVED / 待确认执行 / ESCALATED（带摘要转人工）

全过程 Trace ─▶ 失败挖掘 ─▶ 改进 ─▶ 回归评测（RSI 闭环）
```

详见 [docs/architecture.md](docs/architecture.md)。

## 评测结果

> 模型 `deepseek-chat`；v1：dev 71 / test 31（held-out）；v2 在 v1 基础上新增 20 条 RAG 专项（dev 85 / test 37，v2 test 尚未用于验收）；`—` 表示尚未测量。

| 配置 | 评测集 | 任务成功率 | 一次解决率 | 引用正确率 | 平均 token/工单 | 转人工率 |
|---|---|---|---|---|---|---|
| Baseline（单 Agent + 全量 prompt + 全部工具） | v1 dev / test | 97.2% / 100% | 100% / 100% | — | 14,411 / 13,842 | 2.8% / 3.2% |
| Baseline（同上） | v2 dev | 92.9% | 93.8% | 63.6% | 13,116 | 3.5% |
| + RAG（混合检索 + rerank + 强制引用 + 拒答） | v2 dev | 96.5% | 95.1% | 100% | 15,418 | 8.2% |
| + 自动纠错 / Verifier | v2 dev | — | — | — | — | — |
| + 运行时经验库（RSI 在线） | v2 dev | — | — | — | — | — |
| + Memory | v2 dev | — | — | — | — | — |
| + 上下文优化 | v2 dev | — | — | — | — | — |
| + Multi-Agent | v2 dev | — | — | — | — | — |

**观察**：
- v1 上基线接近饱和（见 [docs/baseline_v0.1.md](docs/baseline_v0.1.md)），因此从 +RAG 起统一在 v2 dev 上对比。
- +RAG 把引用正确率拉到 100%、成功率 +3.5pp，同时修复了“发票转人工”和 3 条拒答题；代价是 token +17.5%、延迟变长、以及质量问题超期场景的过度转人工（转人工率 3.5% → 8.2%，见 [docs/rag_v0.2.md](docs/rag_v0.2.md)）。

指标定义与评测方法见 [docs/eval_plan.md](docs/eval_plan.md)。

## 路线图

- [x] 仓库初始化、设计文档（范围 / 架构 / 评测 / 路线图）
- [x] Week 1：数据生成、规则引擎、3 个 MCP Server、评测集 v1（102 条）、trace、naive 基线（`v0.1-baseline`）
- [ ] Week 2：~~ReAct 主循环加固、RAG（向量 + rerank + 引用/拒答）、评测集 v2~~ ✅ · 自动纠错 + Verifier、运行时经验库进行中
- [ ] Week 3：Memory、上下文优化、Multi-Agent、消融实验
- [ ] Week 4：RSI 闭环、对抗测试、demo 与交付

详见 [docs/roadmap.md](docs/roadmap.md)。

## 项目结构

```
├── docs/                  设计文档（scope / architecture / eval_plan / roadmap）
├── src/as_agent/
│   ├── db/                 SQLAlchemy 模型（商品/订单/物流/售后/审计/幂等/政策）
│   ├── domain/             确定性规则引擎：退换货判定、金额计算、价保公式、物流异常、写操作
│   ├── seed/               仿真数据生成（商品/用户/订单/政策文档）
│   ├── agent/             ReAct 主循环、状态机、纠错、Verifier、子 Agent
│   ├── llm/               LLM 客户端封装与 token 统计
│   ├── mcp_servers/       order-mcp / aftersale-mcp / kb-mcp
│   ├── rag/               切块、混合检索、rerank、引用约束
│   ├── memory/            用户画像、历史工单、记忆策略
│   ├── context/           token 预算、压缩、隔离
│   ├── eval/              评测 runner、judge、指标与消融报告
│   ├── trace/             轨迹落库与 Langfuse 对接
│   └── api/               FastAPI 服务
├── tests/                 单元测试（pytest）
├── data/                  数据目录（生成的 SQLite 不入库）
└── scripts/               数据生成、评测入口脚本
```

## 快速开始

需要 Python 3.11+（本地开发与评测默认使用 SQLite，无需额外数据库）。

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

python scripts/seed_data.py        # 生成 data/after_sales.db（固定种子，可复现）
pytest -q                          # 运行测试

# 单独启动某个 MCP Server（stdio 传输）
python -m as_agent.mcp_servers.order_server
python -m as_agent.mcp_servers.aftersale_server
python -m as_agent.mcp_servers.kb_server
```

**仿真实况**（`scripts/seed_data.py` 输出）：72 商品、50 用户、371 订单（覆盖 32 类边界场景标签）、87 篇政策文档 / 138 个 chunk。时间基准固定为 `SIM_NOW=2026-12-20T12:00:00`，保证评测可复现。

## 文档

- [项目范围与业务规则](docs/scope.md)
- [系统架构设计](docs/architecture.md)
- [评测方案](docs/eval_plan.md)
- [路线图与提交规范](docs/roadmap.md)

## 说明

- 所有订单、商品、用户、政策文档均为脚本生成的仿真数据；政策规则参考主流电商平台公开售后规则改写。
- 本项目为个人学习/求职作品，与任何真实企业无关。

## License

MIT
