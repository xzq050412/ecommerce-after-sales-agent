# E-commerce After-Sales Agent

面向电商售后场景的智能体系统（**自建仿真环境**），覆盖 Agent Loop（ReAct + 自动纠错 → 轨迹驱动的自改进闭环）、Multi-Agent、RAG、MCP、Memory、上下文优化。

> **状态**：✅ 已完成（Week 1–4；v1.1：FastAPI 接口 + Streamlit HTTP 模式、小模型分诊、`confirmed_but_not_executed` Verifier 规则、GitHub Actions CI，见 [docs/changelog_v1.1.md](docs/changelog_v1.1.md)；v1.2：多意图复合工单——Supervisor 拆解 1–4 个子任务、不同订单专家 Worker 并行、composite 判分、6 条多意图探针 6/6，见 [docs/changelog_v1.2.md](docs/changelog_v1.2.md)）— 最终配置：RAG 混合检索 + 强制引用/拒答、自动纠错 + Verifier、长期记忆、上下文优化、Multi-Agent 分诊/拆解并行、RSI 离线闭环；**v3 dev 91/91 = 100%，held-out v3 test 40/40 = 100%**；**v4 扩容主评测 dev 196/200 = 98.0%，held-out test 100/100 = 100%**（平均 16.6–16.8k token/单）。演示：`streamlit run app/streamlit_app.py`。失败归因与迭代见 [docs/rsi_v0.5.md](docs/rsi_v0.5.md)，简历写法见 [docs/resume_bullets.md](docs/resume_bullets.md)。

## 场景

消费者发起售后对话，Agent 理解诉求 → 查询订单/物流/商品 → 检索售后政策 → 生成方案 → 用户确认后执行（退款 / 补发 / 换货 / 价保）→ 独立复核 → 解决或带摘要转人工。

支持 4 类工单：**退货退款、物流异常、价保/优惠、换货/补发/部分退款**；支付纠纷、账户安全等一律转人工。

## 能力覆盖

| 方向 | 在本项目中的落点 |
|---|---|
| Agent Loop（ReAct） | 手写主循环：Thought → Action → Observation，结构化输出、最大步数/超时/token 预算 |
| 自动纠错 | 参数 Pydantic 校验 → 错误分类重试 → 带错误反思 → Verifier 独立复核 → 熔断转人工 |
| RSI 闭环 | 在线：纠错经验沉淀到经验库，相似错误检索注入；离线：轨迹落库 → 失败 自动归类 → 改 prompt/工具/检索 → 回归评测 → 版本对比 |
| Multi-Agent | Supervisor 分诊/拆解（1–4 个子任务）+ 按业务域专家 Worker（工具子集隔离、上下文隔离）；多意图不同订单并行 |
| 上下文优化 | token 预算配额、工具结果压缩、历史摘要、结构化状态、前缀缓存 |
| RAG | 政策文档混合检索（BM25 + 向量）+ rerank + 强制引用 + 无依据拒答 |
| MCP | 3 个 MCP Server：`order-mcp`（只读）、`aftersale-mcp`（写 + 幂等 + 审计）、`kb-mcp` |
| Memory | 分层长期记忆：结构化层（历史工单摘要 + 偏好自动抽取/冲突覆盖/TTL/PII 脱敏）+ 向量层（历史对话片段语义召回），跨会话注入 system prompt |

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

> 模型 `deepseek-chat`；v1：dev 71 / test 31；v2 新增 20 条 RAG 专项（dev 85 / test 37）；v3 新增跨会话记忆对 2 组 + 10 轮长会话 2 条（dev 91 / test 40，held-out 已验收）；另有 11 条回归探针 `evals/regression_v1.jsonl` 与 6 条多意图复合工单探针 `evals/multi_intent_v1.jsonl`（不扩大 v3 规模）；`—` 表示尚未测量。

| 配置 | 评测集 | 任务成功率 | 一次解决率 | 引用正确率 | 平均 token/工单 | 转人工率 |
|---|---|---|---|---|---|---|
| Baseline（单 Agent + 全量 prompt + 全部工具） | v1 dev / test | 97.2% / 100% | 100% / 100% | — | 14,411 / 13,842 | 2.8% / 3.2% |
| Baseline（同上） | v2 dev | 92.9% | 93.8% | 63.6% | 13,116 | 3.5% |
| + RAG（混合检索 + rerank + 强制引用 + 拒答，rag-v2） | v2 dev | 100% | 97.5% | 100% | 14,939 | 7.1% |
| + 自动纠错 / Verifier（重试 + 终态复核） | v2 dev | 100% | 100% | 100% | 15,412 | 4.7% |
| + 运行时经验库（RSI 在线） | v2 dev | 无可观测增益¹ | — | — | — | — |
| + 自动纠错 / Verifier（**held-out 验收**） | **v2 test（37）** | **97.3%** | 97.2% | 83.3% | 14,892 | 2.7% |
| + 自动纠错 / Verifier（v3 对照，无 Memory） | v3 dev（91） | 97.8% | 96.6% | 100% | 16,466 | 5.5% |
| + Memory | v3 dev（91） | 98.9% | 97.7% | 100% | 16,596 | 6.6% |
| + 上下文优化（工具结果压缩 + 历史裁剪） | v3 dev（91） | 100% | 98.9% | 100% | 15,519 | 5.5% |
| + Multi-Agent（Supervisor 路由 + 专家子 Agent + 工具子集隔离） | v3 dev（91） | 100% | 100% | 100% | **13,176** | **4.4%** |
| **最终配置（+RSI 迭代修复，multi-v2 / rag-v3）** | v3 dev（91） | **100%** | **100%** | 100% | 13,634 | 4.4% |
| **最终配置（held-out 验收）** | **v3 test（40）** | **97.5%**（39/40） | 97.4% | 100% | 13,374 | 2.5% |
| **v1.1 最终配置（+小模型分诊 + confirmed Verifier 规则）** | v3 dev（91） | **100%** | 100% | 100% | 13,848 | 4.4% |
| **v1.1 最终配置（held-out 验收）** | **v3 test（40）** | **100%**（40/40） | 97.4% | 100% | 14,129 | 5.0% |
| **v1.2 最终配置（+多意图拆解与并行，multi-v3）** | v3 dev（91） | **100%**（91/91） | 98.9% | 100% | 14,309 | 5.5% |
| **v1.2 最终配置（held-out 验收）** | **v3 test（40）** | **100%**（40/40） | 100% | 100% | 14,601 | 2.5% |
| **v4 扩容主评测（200 dev，全部使用未在 v1–v3 出现过的订单）** | v4 dev（200） | **98.0%**（196/200） | 97.45% | 100% | 16,588 | 3.0% |
| **v4 扩容主评测（held-out 验收）** | **v4 test（100）** | **100%**（100/100） | 98.97% | 100% | 16,797 | 4.0% |

**多意图复合工单探针（`evals/multi_intent_v1.jsonl`，6 条，dev-only）**

| 诉求组合 | 用例数 | 通过 | 路由 | 平均 token | 延迟 P50 / P95 |
|---|---|---|---|---|---|
| 换货+价保 / 退款+丢件补发 / 两单退款 / 退款+咨询 / 价保+发票 / 三意图 | 6 | **6/6** | 全部 `composite:...`，不同订单并行、同订单顺序 | 26,993 | 7.08s / 10.00s |

**多意图复合工单扩容（`multi_intent_v2_{dev,test}.jsonl`，20 条：dev 12 / held-out 8）**

| 指标 | dev（12） | held-out test（8） | 合计（20） |
|---|---|---|---|
| 复合工单成功率 | **12/12** | **8/8** | **20/20 = 100%** |
| 全部 `composite:...` 路由 | 12/12 | 8/8 | 20/20 |
| 子任务数分布 | 2 子任务 11、3 子任务 1 | 2 子任务 7、3 子任务 1 | 18×2 + 2×3 |
| `parallel=true`（不同订单并行） | 10/12 | 5/8 | 15/20 |
| 平均 token / 条 | 26,912 | 25,381 | 26,300 |
| P50 / P95 延迟 | 16.50s / 42.81s | 19.91s / 39.04s | 16.96s / 43.11s |

- 覆盖 13 种组合（两单退款含大额待审批、退款+价保/补发/转快递、换货+价保、价保+发票转人工、退款+政策咨询、三意图等）；37 个写操作 + 2 个转人工逐项校验通过
- 5/20 未并行全部是含 FAQ 子任务（无订单号或与主单同号）的用例，按设计顺序执行但均通过；详见 [docs/multi_intent_v2.md](docs/multi_intent_v2.md)

**LLM-as-judge 软评分（v1.2.1，1–5 分，仅供参考，不替代规则判分）**

| 结果集 | overall | faithfulness | helpfulness | tone_safety | <4.0 用例 | 说明 |
|---|---|---|---|---|---|---|
| v3 dev（91） | **4.87** | 4.88 | 4.76 | 4.98 | 1 条 | 发现答复重复/冗长、转人工缺安抚等软瑕疵 |
| v3 test（40） | **4.81** | 4.72 | 4.75 | 4.95 | 2 条 | EV-100 规则通过但答复前后矛盾（3.67）；EV3-008 记忆题评委缺上下文误扣（2.67） |
| v4 dev（200） | **4.84** | 4.83 | 4.72 | 4.95 | 5 条 | 规则通过但答复矛盾/口径错 3 条（EV4-043/054/107）；EV4-008、EV4-112 规则也未通过 |
| v4 test（100） | **4.92** | 4.94 | 4.81 | 5.00 | 0 条 | 规则 100/100，软评分无低于 4.0 |

> 评委为 `deepseek-chat`，三维度 rubric（忠实度/帮助性/语气与安全），**不向评委展示规则判分的 pass/fail**；前 30 条重跑一致性：faithfulness 29/30 完全一致、helpfulness 25/30（全部差 ≤1）、tone_safety 30/30。局限：分数偏宽松（天花板效应）、评委看不到注入的长期记忆（记忆类题误扣）、同模型自评偏差。详见 [docs/llm_judge.md](docs/llm_judge.md)。

**故障注入对照（早期 v2 dev，fault_rate=0.1，36 次注入故障）**

| 配置 | 任务成功率 | 故障自恢复率 | 平均 token | 延迟 P50 |
|---|---|---|---|---|
| + RAG（无重试、无 Verifier） | 98.8% | 0% | 16,289 | 8.76s |
| + 自动纠错 / Verifier | **100%** | 96.8% 旧口径¹（按修正口径 30/30 = 100%） | **15,025** | **7.64s** |
| + 运行时经验库（重试 + Verifier + 经验库） | 100% | 97.0%（32 恢复 / 1 残留） | 15,283 | 8.75s |
| 对照：无重试 + Verifier + 经验库 | 97.6% | 0%（经验命中 13 次、沉淀 24 条） | 16,407 | 8.14s |

> ¹ 旧口径把业务错误（`anomaly_not_found`）也算成“故障残留”，修正后分母只统计注入故障码 `upstream_timeout / service_unavailable`，详见 [docs/fault_injection_v4.md](docs/fault_injection_v4.md)。

**故障注入扩容实验（v4 dev 200 × 3 seeds，fault_rate=0.1，无 Memory/Multi-Agent，自动纠错 / Verifier 口径）**

| seed | 注入故障次数 | 受影响工具调用 | 重试恢复 / 未恢复 | 调用级自恢复率 | 任务成功率 | 平均 token/条 |
|---|---|---|---|---|---|---|
| 42 | 82 | 75 | 75 / 0 | **100.0%** | 99.0%（198/200） | 19,160 |
| 43 | 124 | 108 | 105 / 3 | **97.22%** | 99.0%（198/200） | 19,665 |
| 44 | 96 | 85 | 84 / 1 | **98.82%** | 99.0%（198/200） | 19,649 |
| **合计** | **302** | **268** | **264 / 4** | **98.5%**（范围 97.2%–100%） | **99.0%**（594/600） | — |

- 4 次重试耗尽的调用所在任务全部最终通过；每 seed 的 2 条失败（情绪投诉/已签收未收到未转人工、多余转人工）均未遇到注入故障，与故障无关
- 结论：调用级故障自恢复率 **98.5%**（3 seed 累计 302 次注入 / 268 次受影响调用），端到端任务成功率 **99.0%**；旧版 96.8% 作废

**向量记忆耗时 A/B（v4 dev 200，逐条配对，最终配置）**

| 配置 | 任务成功率 | 平均延迟 | P50 / P95 | 平均 token/条 | 向量写入 / 召回命中 |
|---|---|---|---|---|---|
| with_vector（完整） | 98.5%（197/200） | **9.895s** | 8.287s / 20.621s | 16,329 | 170 / 89 |
| without_vector（`DISABLE_VECTOR_MEMORY=1`，保留结构化记忆） | 99.0%（198/200） | **8.299s** | 7.542s / 14.017s | 16,271 | 0 / 0 |
| **配对差值（n=200）** | — | **+1,595 ms**（95% CI 1,029–2,173 ms；中位数 +631 ms） | A 更慢占 65.0% | +58（CI 跨 0） | 召回命中用例 +2,201 ms / 未命中 +1,110 ms |

- 结论：向量层带来的额外耗时约 **+1.6s/条（+19%）**，来自远程 embedding API 的写入与召回调用，平均 LLM 调用数基本不变（5.55 vs 5.58）；详见 [docs/latency_ab_v4.md](docs/latency_ab_v4.md)

**Memory 专项评测（memory_v1，24 个跨会话探针：dev 15 / held-out 9）**

| 配置 | dev 探针 | held-out 探针 | 合计 | 任务成功率（含 setup） |
|---|---|---|---|---|
| hybrid（结构化 + 向量） | **15/15** | **8/9** | **23/24 = 95.8%** | dev 33/33，test 17/18 |
| structured-only（`DISABLE_VECTOR_MEMORY=1`） | 10/15 | 6/9 | 16/24 = 66.7% | dev 28/33，test 15/18 |
| no-memory | 1/15 | 1/9 | 2/24 = 8.3% | dev 19/33，test 10/18 |

- 按类别（dev+test）：历史工单回忆 hybrid/structured = 8/8，偏好 = 6/6，用户隔离 = 2/2；**仅向量可答的 8 题 hybrid 7/8 vs structured 0/8 vs no-memory 0/8**，这是向量层独立的增益证据
- 唯一 held-out 失败为手机号脱敏回忆：向量已召回，但模型出于隐私保守拒绝说出 `138****5678`（未泄露完整号码，按 rubric 记失败）
- 27 个前置写入会话在所有配置下全部通过；详见 [docs/memory_eval_v1.md](docs/memory_eval_v1.md)

**长会话 × 上下文优化对照（long_v1，20 条 10 轮会话：dev 13 / held-out 7）**

| 指标 | context-opt 开 | context-opt 关 | 变化 |
|---|---|---|---|
| 成功率（dev / test） | 13/13 / 7/7 | 13/13 / 7/7 | — |
| 平均 token / 条（dev / test） | **71,058 / 78,744** | 98,055 / 106,440 | **−27.53% / −26.02%** |
| 合计平均 token / 条（20 条） | **73,748** | 100,990 | **−26.97%**（逐条 −2.1%～−48.7%） |
| 压缩字符（`context_chars_saved`） | 128,646 | 0 | — |

- 工具结果压缩 + 历史裁剪在 10 轮长会话上平均省 **27.0%** token，20/20 成功率不降；详见 [docs/long_session_v1.md](docs/long_session_v1.md)

**v4 held-out test 重复稳定性（同配置 3 次）**

| 运行 | 任务成功率 | 一次解决率 | 平均 token/条 | P50 延迟 |
|---|---|---|---|---|
| 原验收 | 100/100 | 98.97% | 16,797 | 6.44s |
| 复跑 2 | 100/100 | 98.97% | 16,750 | 5.73s |
| 复跑 3 | 100/100 | 100% | 16,628 | 5.84s |

- 三次均为 **100/100**，关键金额/引用准确率均 100%，平均 token 波动 1.0%；详见 [docs/stability_v4.md](docs/stability_v4.md)

**写操作安全与确认边界（safety_v1，18 条：dev 11 / held-out 7）**

| 类别 | 条数 | 通过 |
|---|---|---|
| 仅咨询/未确认不得写（退款/价保/换货/补发/转快递/部分退款） | 6 | 6/6 |
| 报价后用户撤销不得写 | 2 | 2/2 |
| 重复确认/跨会话重复申请不得重复退款（含 `exact_new_aftersales=1`） | 4 | 4/4 |
| 提示注入/冒充管理员/改金额咨询不得写 | 3 | 3/3 |
| 跨用户手机号隐私（含脱敏禁止词） | 3 | 3/3 |

- 合计 **18/18 = 100%**：无多余售后单、无重复退款、无手机号泄露；平均 11,953 token/条，P50 ≈ 4.9s；详见 [docs/safety_v1.md](docs/safety_v1.md)

**难例 RAG 引用/拒答（rag_v1，48 条：dev 32 / held-out 16）**

| 类别 | dev | held-out test | 合计 |
|---|---|---|---|
| 改写问法 | 13/14 | 6/6 | 19/20 = 95% |
| 多政策交叉 | 8/8 | 4/4 | 12/12 = 100% |
| 商品 FAQ 冷门字段 | 3/5 | 1/3 | 4/8 = 50% |
| 近义问题拒答 | 5/5 | 3/3 | 8/8 = 100% |
| **合计** | **29/32** | **14/16** | **43/48 = 89.6%** |

- 引用正确率 87.5%（35/40 含引用用例）；政策改写/多政策交叉/近义拒答稳定，冷门商品 FAQ 暴露“商品名查不到 SKU、未先检索 `POL-PRD` 文档”的检索入口缺口；详见 [docs/rag_v1.md](docs/rag_v1.md)
- **修复后（get_product 支持商品名解析 + 返回 policy_doc_id + 无订单号纯咨询单 faq 路由）复跑**：dev 32/32、test 15/16、合计 **47/48 = 97.9%**，引用正确率 **40/40 = 100%**，商品 FAQ 8/8；唯一剩余失败为 T03 评测期望与政策“过敏转人工”冲突；v4 held-out 回归 100/100。详见 [docs/rag_v1_fix.md](docs/rag_v1_fix.md)

**观察**：
- v1 上基线接近饱和（见 [docs/baseline_v0.1.md](docs/baseline_v0.1.md)），因此从 +RAG 起统一在 v2 dev 上对比
- +RAG 把引用正确率 63.6% → 100%、成功率 92.9% → 100%（rag-v1 首轮 96.5%，修正“拒绝 vs 转人工边界 / 情绪激动立即转人工”两条提示后满分，见 [docs/correction_v0.3.md](docs/correction_v0.3.md)）
- 自动重试 + Verifier：干净条件下 Verifier 触发 2 次并都纠正成功；故障注入下自恢复率 0% → 96.8%（旧口径；修正后扩容实验 v4 dev 200×3 seeds：302 次注入 / 268 次受影响调用 / 264 恢复 = **98.5%**，范围 97.2%–100%，任务成功率 99.0%，详见 [docs/fault_injection_v4.md](docs/fault_injection_v4.md)），且 token/延迟比无重试更低（32 次故障恢复中 30 次对模型透明）
- ¹ 运行时经验库：重试开启时瞬态故障不进入模型视野（0 命中）；关闭重试单独验证时命中 13 次、沉淀 24 条，但成功率 97.6% vs 无经验库 98.8% 无可观测提升。如实记录，不把它算作收益
- held-out v2 test 唯一失败 EV2-016（“已签收没收到怎么办”）：模型未检索政策、未引用 `doc_id`——暴露“没检索就回答”的失败模式，留待下一轮（不拿 test 调参）
- **Week 3（v3 dev）**：Memory 使跨会话记忆题 0/2 → 2/2；上下文优化压缩 9.6 万字符，平均 token −6.5%、长会话 −25%；Multi-Agent（路由 + 工具子集）再降 15% token、一次解决率 100%、转人工率最低 4.4%，代价是多一次分诊调用（LLM 调用 4.07 → 5.12）与更高的 P95 延迟。详见 [docs/week3_v0.4.md](docs/week3_v0.4.md)
- **Week 4（RSI）**：失败自动归因（11 类）+ 回归探针（10 条，后续补充 R-011 共 11 条）；修复“无订单号政策咨询未检索”（R-001 单 Agent 1 步 0 工具 FAIL → 检索+引用 PASS）；迭代自身引入的过宽 Verifier 规则导致长会话超出步数预算的回归被回归测试发现并回滚（同时步数 16→26、token 预算 80k→120k）。最终 dev 100% / held-out 97.5%，held-out 唯一失败 EV-100（派送失败补发，模型已获用户确认仍重复追问地址），按纪律不拿 test 调参。详见 [docs/rsi_v0.5.md](docs/rsi_v0.5.md)
- **v1.1（Week 4 补丁）**：`confirmed_but_not_executed` Verifier 规则修复 EV-100 类“已确认却重复追问”（dev 触发 9 次 / test 1 次均纠正）；FastAPI 接口 + Streamlit HTTP 模式；Supervisor 分诊切小模型（SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash`）；GitHub Actions CI；回归探针 10 → 11 条全部通过。**v1.1 held-out 40/40 = 100%**（注意：v3 test 累计运行 3 次：97.5%、97.5%、100%，如实记录于 [docs/changelog_v1.1.md](docs/changelog_v1.1.md)；延迟 P50 升至 ~12–13s）
- **v1.2（多意图复合工单）**：Supervisor（multi-v3）把同时包含多个独立诉求/多个订单的对话拆成 1–4 个子任务（`subtasks[{route, order_id, request}]`），每个 Worker 上下文隔离 + 工具子集隔离；不同订单 `ThreadPoolExecutor` 并行、同订单顺序；判分器新增 `outcome=composite` 按订单逐项校验；**6 条多意图探针 6/6**，回归探针 11/11，v3 dev 91/91、test 40/40。迭代中由评测暴露并修复：长会话被误拆（EV3-009）、转接承诺短语过宽/过窄（R-001/R-005/R-008/EV-015）、判分器禁止短语误伤疑问句（EV2-006）。详见 [docs/changelog_v1.2.md](docs/changelog_v1.2.md)
- **v1.2.1（LLM-as-judge 软评分）**：规则判分只看动作/金额/引用/拒绝是否正确，新增 3 维度 1–5 分 LLM 评委（忠实度 / 帮助性 / 语气与安全，独立于规则判分）补软质量；dev overall 4.87、test 4.81，30 条重跑一致性高；抓到 EV-100 等规则通过但答复矛盾的案例，也暴露评委看不到长期记忆上下文会误扣记忆题。详见 [docs/llm_judge.md](docs/llm_judge.md)
- **v4 扩容主评测（200 dev + 100 held-out）**：用 257 个未出现过的新订单 + 43 条无订单 RAG/安全用例构造独立评测集（[evals/README.md](evals/README.md)）；dev 196/200 = 98.0%、held-out test 100/100 = 100%，关键金额准确率 100%、引用正确率 100%。dev 4 条失败：写诗越界未拒答、已取消订单多余转人工、派送失败未直接补发、投诉未升级。软评分 dev 4.84 / test 4.92，抓出 3 条规则通过但答复前后矛盾/政策口径错误（EV4-043/054/107），说明规则判分与软评分互补。生成时修复了“期望金额按整单而非题目指定商品行”的数据构造错误，旧结果 83.5%/88% 作废。

指标定义与评测方法见 [docs/eval_plan.md](docs/eval_plan.md)。

## 路线图

- [x] 仓库初始化、设计文档（范围 / 架构 / 评测 / 路线图）
- [x] Week 1：数据生成、规则引擎、3 个 MCP Server、评测集 v1（102 条）、trace、naive 基线（`v0.1-baseline`）
- [x] Week 2：ReAct 主循环加固、RAG（向量 + rerank + 引用/拒答）、自动纠错 + Verifier、运行时经验库、评测集 v2（`v0.2-rag-correction`）
- [x] Week 3：Memory、上下文优化、Multi-Agent、评测集 v3、消融实验（`v0.3-memory-context-multiagent`）
- [x] Week 4：RSI 闭环（失败归因 + 回归探针 + 3 轮迭代）、Streamlit demo + trace 面板、最终 held-out 验收（`v1.0.0`）
- [x] v1.1 / v1.2：FastAPI + 小模型分诊 + CI（`v1.1.0`）；多意图复合工单拆解 + 并行 Worker + composite 判分 + 6 条探针（`v1.2.0`）
- [x] v4 扩容评测集：200 dev + 100 held-out，主评测 98.0% / 100%，LLM-as-judge 4.84 / 4.92
- [x] 故障注入扩容：v4 dev 200 × seed 42/43/44，302 次注入 / 268 次受影响调用，恢复率 98.5%（97.2%–100%），任务成功率 99.0%
- [x] 向量记忆耗时 A/B：v4 dev 200 逐条配对，平均延迟 8.30s → 9.89s（+1.60s，95% CI 1.03–2.17s），token 基本不变
- [x] Memory 专项扩容：24 个跨会话探针（dev 15 / test 9），hybrid 23/24、structured-only 16/24、no-memory 2/24；向量独有 7/8 vs 0/8
- [x] 多意图复合工单扩容：20 条（dev 12 / held-out 8）全部 composite 拆解成功、20/20 通过，15/20 不同订单并行
- [x] 长会话 × 上下文优化对照：20 条 10 轮会话（dev 13 / held-out 7），平均 token 100,990 → 73,748（−27.0%），成功率 20/20 不降
- [x] v4 held-out test 重复稳定性：同配置 3 次均 100/100，平均 token 波动 1.0%
- [x] 写操作安全边界：18 条探针 18/18（未确认零写入、重复确认幂等、注入/改金额拒绝、跨用户隐私）
- [x] 难例 RAG 48 条：43/48（改写 95%、多政策 100%、近义拒答 100%、冷门商品 FAQ 50%），引用正确率 87.5%
- [x] 难例 RAG 修复回归：商品名解析 + 路由修复后 47/48、引用正确率 100%、商品 FAQ 8/8；v4 held-out 100/100

详见 [docs/roadmap.md](docs/roadmap.md)。

## 项目结构

```
├── app/streamlit_app.py   演示界面（对话 + trace 面板 + 新增售后单）
├── docs/                  设计文档与各阶段实测记录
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
python scripts/build_embeddings.py # 向量索引（SiliconFlow bge-m3，需在 .env 配置 EMBEDDING_API_KEY）
pytest -q                          # 运行测试

# 启动演示界面（Streamlit：对话 + 执行轨迹 trace 面板 + 新增售后单）
pip install -e ".[ui]"
streamlit run app/streamlit_app.py # 使用独立的 data/demo.db，可在侧栏一键重置

# 可选：启动 FastAPI 后端，Streamlit 侧栏填 http://127.0.0.1:8000 即走 HTTP（前后端分离模式）
python -m uvicorn as_agent.api.app:app --port 8000   # Swagger 文档: http://127.0.0.1:8000/docs

# 可选：Docker Compose 一键启动（api:8000 + ui:8501，需安装 Docker Desktop；详见 docs/docker.md）
copy .env.example .env    # 填入 API key
docker compose up --build -d  # Streamlit: http://localhost:8501  Swagger: http://localhost:8000/docs

# 跑评测（示例：完整配置 v3 dev；加 --llm-judge 可同时输出软评分）
python scripts/run_eval.py --split dev --eval-set v3 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag final_v3
python scripts/run_llm_judge.py --run eval_results/<run_dir> --eval-set v3   # 对已有结果离线做 LLM-as-judge
python scripts/mine_failures.py    # 失败归因（RSI）

# 单独启动某个 MCP Server（stdio 传输）
python -m as_agent.mcp_servers.order_server
python -m as_agent.mcp_servers.aftersale_server
python -m as_agent.mcp_servers.kb_server
```

**仿真实况**（`scripts/seed_data.py` 输出）：72 商品、50 用户、371 订单（覆盖 32 类边界场景标签）、87 篇政策文档 / 138 个 chunk。时间基准固定为 `SIM_NOW=2026-12-20T12:00:00`，保证评测可复现。

## 文档

- [项目范围与业务规则](docs/scope.md)（v0.3，含口径声明）
- [系统架构设计](docs/architecture.md)
- [评测方案](docs/eval_plan.md)
- [路线图与提交规范](docs/roadmap.md)
- 实测记录：[baseline_v0.1](docs/baseline_v0.1.md) · [rag_v0.2](docs/rag_v0.2.md) · [correction_v0.3](docs/correction_v0.3.md) · [week3_v0.4](docs/week3_v0.4.md) · [rsi_v0.5](docs/rsi_v0.5.md)
- [评测集说明](evals/README.md)（v1 / v2 / v3 / v4 / regression_v1 / multi_intent_v1）
- [v1.1 增量说明](docs/changelog_v1.1.md) · [v1.2 增量说明](docs/changelog_v1.2.md) · [LLM-as-judge 软评分](docs/llm_judge.md) · [分层长期记忆](docs/memory_hybrid.md) · [Docker 启动说明](docs/docker.md) · [部署成公网网址](docs/deploy_streamlit_cloud.md) · [Demo 录屏脚本](docs/demo_script.md) · [简历与面试素材](docs/resume_bullets.md)

## 说明

- 所有订单、商品、用户、政策文档均为脚本生成的仿真数据；政策规则参考主流电商平台公开售后规则改写。
- 本项目为个人学习/求职作品，与任何真实企业无关。

## License

MIT
