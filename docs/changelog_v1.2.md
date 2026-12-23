# v1.2 增量说明（多意图复合工单）

在 v1.1.0 基础上补齐此前唯一标注“未做”的架构能力：**多意图复合工单**（一条消息/一段对话同时包含多个独立售后诉求或多个订单）。不扩大 v3 评测集规模，新增独立 6 条探针集 `evals/multi_intent_v1.jsonl`。

## 1. Supervisor 拆解（multi-v3）

- 原 multi-v2 每单只输出一个 `route`；multi-v3 输出 `{"subtasks": [{"route", "order_id", "request"}], "reason"}`，单意图兼容旧 `{"route": ...}` 格式
- 规则（`src/as_agent/agent/multi_agent.py` 的 `SUPERVISOR_PROMPT`）：
  - 只拆**当前尚未解决的待办**（通常是最后一轮/最后几轮）；前面轮次里客服已解答的政策/商品咨询属于对话背景，不再拆成子任务
  - 同一订单上的办理 + 收尾追问（如“退款多久到账”）合并为同一个子任务
  - 只有同时存在 2 个及以上彼此独立的待办（不同业务或不同订单）才拆多个子任务，最多 4 个（`MAX_SUBTASKS=4`）
  - 每个 `request` 必须自包含；用户已明确确认时保留“用户已确认，直接办理”
  - 长对话规则：只要对话包含明确的订单办理诉求，必须交给对应业务专家，不能因为前面多轮政策问答判成 faq
- 小模型分诊沿用 v1.1 的 `LLMClient.small_chat()`（SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash`）
- `_parse_plan()`：容错解析 JSON，校验 route 白名单，从 request 正则兜底提取 `ORD-\d+`

## 2. 子任务执行：上下文隔离 + 按订单并行

- 每个子任务生成自包含的 `worker_case`（`history=[]`，不带共享历史），只暴露该角色工具子集（`FilteredRegistry` + `ROUTE_TOOLS`），独立 `TraceRecorder` 后合并并标注 `subtask` / `route`
- **不同订单**的多个子任务用 `ThreadPoolExecutor`（最多 4 并发）并行执行；**同订单**或缺少订单号时顺序执行，避免同单状态竞争
- 单个 Worker 异常不拖垮整张复合工单；合并 usage/llm_calls/steps/tool_calls/verifier/memory/context 指标
- 合并答复按 `【子任务 i · route · 订单 oid】` 分段；`route="composite:r1+r2"`；summary / FastAPI 响应 / Streamlit 界面增加 `subtasks`（含 `parallel` 标记）
- 单意图走原单专家路径，行为与 multi-v2 一致（仅多一次小模型分诊）
- SQLite 连接 `timeout=15`（并发写等待）

## 3. 评测扩展

- `evals/multi_intent_v1.jsonl`（6 条，dev-only，订单不与 v3 / regression_v1 重叠，`scripts/build_multi_intent_probes.py` 生成）：
  - M-001 换货 + 价保（两单，并行）
  - M-002 退款 + 丢件补发（两单，并行）
  - M-003 两个订单分别七天无理由退款（并行）
  - M-004 退款 + 生鲜无理由咨询（退款 + 答复含“不支持”并引用 `POL-`）
  - M-005 价保 + 开发票（价保 + 转人工）
  - M-006 退款 + 价保 + 揽收超时核实（三单，三专家）
- 判分器新增 `expected.outcome = "composite"`：按 `actions` 逐订单校验动作类型/状态/金额/`issue_type`/`reship_reason`/转人工/拒绝；答复关键词与引用在合并答复上校验
- 运行：`python scripts/run_multi_intent_probes.py --stage v2`
- **结果**：首轮（multi-v3 初版）6/6 通过、平均 25,234 token/单、P50 11.5s；Supervisor 长会话规则修正后最终复跑（`--stage v3`）仍 **6/6**，`composite` 路由全部正确、多 Worker 并行生效，平均 26,993 token/单，P50 7.08s / P95 10.0s（2–3 个专家并行，token 自然高于单意图 ~14k）

## 4. 回归探针与规则修补（v1.2 迭代中由评测暴露）

- **Supervisor 长会话误拆（EV3-009）**：10 轮长会话（前面政策问答、最后确认退款）被一次采样误拆成 `refund + faq`，refund Worker 单轮 10 步内反复检索政策、超步数未落单。修正 Supervisor 规则“只拆当前待办、已解答咨询不拆”；修正后对 EV3-009 连续 6 次分类均为单个 `refund`，EV3-005 3 次均为 `refund`，6 条多意图探针仍全部正确拆解
- **Verifier 转接承诺短语（R-008 / EV-015）**：扩短语清单时先后引入过宽匹配（“转交人工/为您转交/转给专员”等命中“如仍有争议可转交人工处理”类条件建议，导致 R-001 失败、dev 出现误触发转人工）。最终方案：
  - 保留原短语表；
  - 新增 `EXPLICIT_HANDOVER_PHRASES`（帮您转接人工/帮您登记并转接/为您转接专员/转交给专员…）并做**分句条件过滤**：同一句含“如果/若/如需/可以/建议/是否/请问/需要我/吗”等条件或疑问词时不视为承诺（例如“如果您对超时判定有异议，我可以帮您转接人工客服进一步核实处理”“请问需要我为您转接人工客服吗？”都不触发）；
  - 单测锁定 R-001/R-005 类条件建议与问句、R-008 类明确承诺句与 EV-015 类“帮您转接人工…帮您登记并转接”句
- **判分器禁止短语误伤（EV2-006）**：拒答题回答“支付相关同事会核实平台**是否**支持数字人民币支付”被 `answer_not_any` 子串匹配误判。改为 `_contains_forbidden()`：命中前紧跟否定/疑问前缀（是否/能否/暂不/不/未/没有/无法确认…）时不算肯定陈述；补充单测覆盖“是否/暂不支持/无法确认支持”均通过、“平台支持…”仍判失败
- 新增/累计：单元测试 106 → 107，ruff 干净；回归探针仍为 11 条

## 5. 最终验证（v1.2）

| 评测集 | 任务成功率 | 一次解决率 | 引用正确率 | 平均 token | 延迟 P50 / P95 | 转人工率 | Verifier 触发 |
|---|---|---|---|---|---|---|---|
| 多意图探针（6，dev） | **100%**（6/6） | — | 100% | 26,993 | 7.08s / 10.00s | 16.7%（M-005 发票） | 0 |
| v3 dev（91） | **100%**（91/91） | 98.9% | 100% | 14,309 | 5.48s / 9.76s | 5.5% | 13（6 confirmed + 4 citation + 3 escalation，均纠正） |
| v3 test held-out（40） | **100%**（40/40） | 100% | 100% | 14,601 | 5.38s / 8.50s | 2.5% | 3（2 confirmed + 1 escalation，均纠正） |
| 回归探针（11） | **100%**（11/11） | — | — | 11,553 | — | — | 1 |

命令：
```bash
python scripts/run_multi_intent_probes.py --stage v2
python scripts/run_regression_probes.py --stage after11
python scripts/run_eval.py --split dev  --eval-set v3 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag final_v3_8
python scripts/run_eval.py --split test --eval-set v3 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag final_v3_8_test
```

## 6. 如实记录与已知局限

- **多意图探针不进入 v3 规模**：按需求未扩大 v3 评测集，6 条探针独立统计；其订单与 v3/regression 不重叠，但 dev-only、未做 held-out 验收
- **长会话误拆是采样方差问题**：同一提示词下 EV3-009 曾在一次采样中被拆成 2 个子任务、另 6 次都是 1 个；修正规则后 6/6 稳定。说明小模型分诊仍存在低概率波动
- **复合工单的确认**：探查用例都是单轮（用户在同一条消息里给出多个明确诉求）；多轮场景下“用户已确认”主要依赖 Supervisor 把确认写入子任务 request，复杂多轮改诉求（如“第二单不退了改价保”）未覆盖
- **并行只在不同订单间启用**：同订单多子任务顺序执行；并发写 SQLite 采用等待超时，不保证高并发吞吐
- **v3 test 运行次数继续增加**：v1.2 开发与验收过程中对 held-out 先后运行 **8 次**（含 supervisor/verifier 修正前后的中间态），累计 v3 test 共运行 11 次（v1.0 2 次 + v1.1 1 次 + v1.2 8 次），存在乐观偏差风险，面试被问需如实说明
- **延迟不可直接跨版本比较**：v1.2 最终跑 P50 约 5.4–5.5s，明显低于 v1.1 记录的 12–13s，主要来自 API 响应波动与并行/调用次数差异，不代表架构本身加速；可比较的是 token（14,309 vs v1.1 的 13,848，+3.3%，来自偶发多子任务拆解与更多步数）
- **Verifier 规则迭代了 3 版才收敛**：先过宽（误触发转人工）→ 再收窄（漏掉 EV-015 的“帮您转接人工”）→ 最后加条件/疑问词过滤；最终规则仅覆盖常见表述，不是完整语义判断
- 仍未做：流式输出、前缀缓存、Langfuse、Docker Compose、demo 视频（脚本已备好）、运行时经验库仍无收益
- 安全提醒：`.env` 里的 DeepSeek key 早期在对话中明文出现过，如尚未轮换请在控制台重新生成并替换
