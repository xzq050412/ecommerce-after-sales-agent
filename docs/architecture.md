# 系统架构设计（Architecture）


> **实现状态说明（v1.1）**：本文档是设计蓝图；最终实现与蓝图的主要差异如下，以实测文档（`docs/*_v0.*.md`）与代码为准。
>
> | 蓝图 | 最终实现 |
> |---|---|
> | FastAPI 接入层 | 已实现 `src/as_agent/api/app.py`（`/api/chat`、`/api/traces/{id}`、`/api/orders/{id}`、`/api/aftersales`、`/api/health`）；Streamlit 支持本地直连或 HTTP 模式；无鉴权/限流 |
> | PostgreSQL + pgvector / Redis | 本地 SQLite（SQLAlchemy，可用 `DATABASE_URL` 切 PostgreSQL）；向量以 float32 BLOB 存 `chunk_embeddings` 表，未用 pgvector；会话短期上下文在 Agent 进程内存 |
> | Langfuse | 未接入（本机无 Docker），用 JSONL trace（`traces/`）+ Streamlit trace 面板替代 |
> | 结构化 `{thought, action, action_input}` 文本解析 | OpenAI tool calling：模型正文即思考，`tool_calls` 即结构化 Action，工具结果作为 `role=tool` 消息即 Observation |
> | 显式工单状态机 | 状态体现在售后单/订单状态与规则约束上，没有单独的 ticket 状态机类 |
> | 上下文预算配额表 / 小模型摘要 | 实现为按工具字段白名单压缩观测 + 旧消息截断（100 字符）+ 总 token 上限；无小模型摘要 |
> | 小模型分流 | Supervisor 分诊走 `LLMClient.small_chat()`（可配独立 `SMALL_LLM_*` 接口，如 SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash`；未配置回退主模型）；查询改写/摘要未接入 |
> | Multi-Agent：政策检索 Agent + 订单执行 Agent | 按业务域：Supervisor（multi-v3）拆解 1–4 个子任务 → refund / logistics / price_protection / exchange / faq / general 六类专家 Worker（角色提示 + 工具子集隔离）；单意图走原单专家路径，多意图时不同订单 Worker 并行（ThreadPoolExecutor）、同订单顺序执行 |
> | MCP：`FastMCP` | `mcp` SDK 2.x 的 `MCPServer`（FastMCP 更名而来）；工具参数以 `src/as_agent/mcp_servers/` 的最终签名为准 |
> | 前缀缓存 / 流式输出 | 未单独实现（DeepSeek 自动前缀缓存；前端非流式） |
> | Docker Compose | 已提供 `Dockerfile` + `docker-compose.yml`（`api`:8000 + `ui`:8501，首次启动自动 seed/建向量/补建新表），已在 Windows Docker Desktop 实测构建运行通过；说明见 `docs/docker.md` |
> | 评测判分 | 规则判分器为主（确定性动作/金额/引用/拒绝）；v1.2.1 增加可选的 LLM-as-judge 三维度软评分（1–5 分，不看规则判分结果，仅作参考；见 `docs/llm_judge.md`） |


## 1. 总览

```
                       ┌──────────────────────────────────────────────┐
  用户 ──对话──▶ FastAPI │  会话层：加载 Memory → 上下文预算管理器        │
                       └──────────────────────┬───────────────────────┘
                                              ▼
                                     ┌─────────────────┐
                                     │   Supervisor     │  分诊 / 拆解 / 路由
                                     └──┬────┬────┬─────┘
                        ┌───────────────┘    │    └───────────────┐
                        ▼                    ▼                    ▼
               ┌────────────────┐   ┌────────────────┐   ┌────────────────┐
               │ 政策检索 Agent  │   │ 订单执行 Agent  │   │  （简单工单直接    │
               │   RAG + 引用    │   │  写操作 + 确认  │   │    Supervisior 处理）│
               └───────┬────────┘   └───────┬────────┘   └────────────────┘
                       │                    │
                       ▼                    ▼
               ┌────────────────┐   ┌────────────────┐
               │    kb-mcp      │   │ order-mcp (只读) │
               │ 政策/FAQ 检索   │   │ aftersale-mcp(写)│
               └────────────────┘   └────────────────┘
                       │                    │
                       └─────────┬──────────┘
                                 ▼
                        ┌────────────────┐
                        │   Verifier     │ 政策合规 / 金额 / 权限 / 越权
                        └───────┬────────┘
                                ▼
               RESOLVED / 待确认执行 / ESCALATED（带摘要转人工）

   全过程 → Trace（步骤、工具调用、token、Verifier 结论、结果）
               → 失败挖掘 → 改进 prompt/工具/检索 → 回归评测（RSI 闭环）
```

## 2. 模块职责

| 路径 | 职责 |
|---|---|
| `src/as_agent/llm/` | LLM 客户端封装：chat、tool calling、结构化输出、token 统计、小模型分流 |
| `src/as_agent/trace/` | 轨迹持久化：每轮运行的输入、步骤、工具调用、token、时延、结果；JSONL 落盘（Langfuse 未接入） |
| `src/as_agent/agent/` | 手写 ReAct 主循环、工单状态机、自动纠错、Verifier、Supervisor 与子 Agent |
| `src/as_agent/mcp_servers/` | 3 个 MCP Server，模拟企业系统边界 |
| `src/as_agent/rag/` | 文档入库、切块、BM25 + 向量混合检索、rerank、引用约束 |
| `src/as_agent/memory/` | 用户画像、历史工单、写入/合并/遗忘策略、PII 脱敏 |
| `src/as_agent/context/` | 工具结果压缩（字段白名单）、旧消息历史截断、子 Agent 上下文隔离 |
| `src/as_agent/eval/` | golden set runner、规则校验、LLM-as-judge、指标与消融报告 |
| `src/as_agent/api/` | FastAPI：对话、trace、订单、售后查询接口（已实现，Pydantic 模型 + OpenAPI 文档） |

## 3. MCP Server 设计

| Server | 工具 | 权限 | 说明 |
|---|---|---|---|
| `order-mcp` | `get_order(order_id)` | 只读 | 订单详情（商品、金额、分摊、状态） |
| | `list_user_orders(user_id)` | 只读 | 用户订单列表 |
| | `get_logistics(order_id)` | 只读 | 物流轨迹（原始 JSON 很长，需压缩） |
| | `get_product(sku_id)` | 只读 | 商品属性（类目、是否生鲜/定制、当前价） |
| | `calc_refund_quote(order_id, items, reason)` | 只读 | 规则引擎：算可退金额（确定性） |
| `aftersale-mcp` | `create_return(order_id, items, reason)` | 写 | 创建退货单 |
| | `create_refund(order_id, amount, reason, idempotency_key)` | 写 | 退款（幂等 + 审计） |
| | `create_reship(order_id, items, address)` | 写 | 补发 |
| | `create_exchange(order_id, items)` | 写 | 换货 |
| | `create_price_protection(order_id, idempotency_key)` | 写 | 价保退差价 |
| | `create_courier_ticket(order_id, issue_type, idempotency_key)` | 写 | 转快递核实工单（揽收超时/丢件/派送失败）；需确认 + 幂等 + 审计 |
| | `escalate_ticket(ticket_id, summary)` | 写（转人工） | 带摘要转人工 |
| `kb-mcp` | `search_policy(query, category, top_k)` | 只读 | 混合检索 + rerank，返回带引用的 chunk |
| | `get_policy_doc(doc_id)` | 只读 | 读完整文档 |

约定：
- 每个工具参数用 Pydantic 定义 schema；写工具必须带 `idempotency_key`
- 工具调用写审计表（谁、何时、调用什么、参数摘要、结果）
- 工具错误分两类：`retryable`（超时、限流、临时故障）与 `fatal`（参数错、权限不足、业务规则拒绝）

## 4. Agent Loop 与自动纠错

**主循环（手写）**：`Thought → Action(tool call) → Observation → ... → Final / Escalate`

- 终止条件：到达终态 / 最大步数（默认 12）/ token 预算 / 超时 / 连续重复调用检测
- 每步输出结构化：`{thought, action, action_input}` 或 `{final_answer}`

**纠错分层（从便宜到贵）**：

1. 工具参数 Pydantic 校验失败 → 把校验错误回传模型重填
2. 工具返回可重试错误 → 指数退避重试（最多 2 次），仍失败则把错误信息交给模型反思
3. Reflection：模型根据失败 Observation 生成"错在哪 + 下一步怎么改"再重试（限制次数）
4. Verifier 独立复核：政策引用是否存在、金额是否与规则引擎一致、动作是否越权、是否该转人工
5. **运行时经验库（RSI 在线部分）**：纠错成功后把 `(失败模式, 错误上下文摘要, 修正动作)` 写入经验库；下次遇到相似错误时检索 top-k 注入为反思提示（few-shot），让系统"记住上次是怎么错的"
6. 熔断兜底：超过重试/反思上限 → 带摘要转人工，绝不带着不确定去执行写操作

**确定性规则**：退款金额、是否可无理由退货等判定由规则引擎/工具返回，LLM 不自行计算。

## 5. RAG 设计

- 入库：政策文档按语义段落切块（约 300–500 字，带重叠），metadata：`doc_id / category / doc_type / effective_date / version`
- 检索：BM25 + 向量（bge-m3）混合 → RRF 融合 → rerank（bge-reranker-v2-m3）→ 取 top-k
- 生成要求：回答必须引用 chunk 的 `doc_id`；检索无命中或低分 → 拒答/转人工/追问
- 评估：检索命中率（recall@k）与生成忠实度分开统计

## 6. Memory 设计

| 类型 | 内容 | 存储 | 策略 |
|---|---|---|---|
| 会话短期 | 当前工单对话 | 内存 / Redis | 滑动窗口 + 摘要 |
| 语义记忆（结构化层） | 用户偏好（称呼/语气/物流，规则自动抽取）、事实 | SQLite `memory_items` | 同 key 新覆盖旧、TTL 180 天、内容相同不重写、PII 脱敏 |
| 情景记忆（结构化层） | 历史工单摘要、执行过的操作 | SQLite `memory_items` | 写操作成功后自动写入，按用户取最近 3 条，TTL 30 天 |
| 对话情景记忆（向量层） | 每轮用户/客服对话片段 + bge-m3 向量 | SQLite `memory_vectors` | 按 user_id 过滤 + 余弦相似度 top 2（阈值 0.45），TTL 30 天，无 key 自动降级 |
| 程序记忆 | 流程性经验（可选，后期） | prompt 模板库 | 由 RSI 迭代沉淀为 few-shot |

约束：手机号/地址等 PII 落库前脱敏；用户可查看/清除记忆（接口预留）。

## 7. 上下文优化

- **结构化状态代替原始历史**：每轮注入状态机摘要 + 槽位，而不是全量对话
- **token 预算配额**：system 10% / 状态 10% / 历史 15% / 检索 20% / 工具结果 25% / 输出预留 20%
- **工具结果压缩**：物流/订单 JSON 先抽取关键字段或摘要，原始内容只存 trace
- **历史压缩**：超过阈值时由小模型摘要
- **子 Agent 隔离**：分诊/检索只回传结论与引用，不回传完整过程
- **前缀缓存**：system prompt 与工具定义保持稳定顺序

## 8. RSI 闭环（轨迹驱动的自改进）

**在线部分（运行时，Week 2 起）**：纠错成功后写入经验库；相似错误出现时检索 top-k 经验注入反思提示，见 §4 第 5 条。

**离线部分（轨迹驱动）**：

```
每条 run 落 trace
   → 失败自动归类（意图误判 / 检索未命中 / 规则引用错 / 参数错 / 计算错 /
                   循环 / 幻觉承诺 / 该转不转 / 多轮遗忘）
   → 针对最大失败类做改进（prompt / 工具描述 / 检索查询模板 / 新增确定性校验 / few-shot）
   → 新增回归用例 → 全量回归评测 → 对比版本指标 → 记录曲线
```

- 评测集拆 `dev`（用于迭代）与 `test`（最后验收，防过拟合）
- Prompt / 工具描述版本化管理，指标表按版本记录

## 9. 技术栈

- Python 3.11+ / FastAPI / Pydantic v2 / SQLAlchemy
- SQLite（本地默认，可切 PostgreSQL）；向量 float32 BLOB 存 `chunk_embeddings`
- OpenAI 兼容 API：主模型 DeepSeek `deepseek-chat`；小模型（分诊）SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash`，可回退主模型
- `mcp` Python SDK 2.x（`MCPServer`）实现 3 个 MCP Server
- bge-m3 + bge-reranker-v2-m3（SiliconFlow API）；rank-bm25
- 本地 JSONL trace + Streamlit trace 面板（Langfuse 未接入）
- Streamlit 演示界面（可切 HTTP API 模式）；pytest + 自研 runner 评测；GitHub Actions CI（ruff + pytest）
