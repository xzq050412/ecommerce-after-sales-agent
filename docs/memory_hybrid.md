# 分层长期记忆（结构化 + 向量）

对应运行开关 `AgentConfig.use_memory=True`（`--memory`）。两层都由后端 SQLite 持久化，按 `user_id` 隔离。

## 1. 结构化层（`memory_items`）

| kind | 存什么 | 写入方式 | TTL |
|---|---|---|---|
| `episodic` | 历史工单摘要：日期、订单号、办理事项、状态、金额 | `ReActAgent.run_case()` 结束后扫描成功的写工具（退款/补发/换货/价保/转快递/转人工）自动写入 `record_episode()` | 30 天 |
| `semantic` | 用户偏好：称呼（nickname）、回复风格（tone）、偏好物流（preferred_carrier） | 每轮用户消息由 `memory/preferences.py` 规则抽取并 `upsert`（同 key 新值覆盖旧值，内容相同不重复写） | 180 天 |

- 代码：`src/as_agent/memory/store.py`（表读写/冲突覆盖/惰性过期/`mask_pii` 手机号脱敏/`build_memory_context`）、`src/as_agent/memory/preferences.py`（偏好规则抽取）
- 注入：每轮开始前 `build_memory_context(user_id, query=user_text)` 取最近 3 条情景 + 5 条语义，拼进 system prompt（`react_agent.py`）

偏好抽取示例（规则，离线确定、无需 LLM）：

| 用户消息 | 写入 |
|---|---|
| 以后叫我张先生 | `semantic / nickname / 用户希望被称呼为：张先生` |
| 回复简洁点 | `semantic / tone / 用户偏好回复风格：简洁直接` |
| 以后默认发顺丰 | `semantic / preferred_carrier / 用户偏好物流：顺丰` |
| 以后称呼我李女士 | 覆盖 `nickname`（新值优先） |

## 2. 向量层（`memory_vectors`）

- 表：`memory_vectors(id, user_id, kind="dialogue", key, content, dim, vector BLOB, created_at, updated_at, expires_at)`，`(user_id, kind, key)` 唯一
- 写：每次 `run_case` 结束后，把本次 run 的多轮用户消息与最终答复合并成一条对话片段（用户/客服各截断 120/180 字、PII 脱敏），调 `bge-m3` 生成向量存入；TTL 30 天
- 读：下一轮/下一次会话开始时，用当前用户消息 embedding 与该用户未过期对话片段算余弦相似度，取 `>= 0.45` 的 top 2 注入 system prompt 的「相关历史对话片段」区块；无向量行时不调用 embedding API
- 防冲突：若用户消息里出现明确订单号则以其为锚点，否则使用结构化层「最近一次售后工单」的订单号；提到其他订单号的向量片段会被过滤；system prompt 同时标明“最近工单优先，与历史工单冲突时以工单为准，不要反问用户是哪个订单”（修复了评测中同用户跨用例对话片段导致 EV3-002 反问订单号的问题）
- 代码：`src/as_agent/memory/vector_store.py`（`record_dialogue` / `recall_dialogue` / `forget_expired`）、`memory/store.py` 的 `build_memory_context(query=...)`
- 降级：无 `EMBEDDING_API_KEY`、API 失败或 `DISABLE_VECTOR_MEMORY=1`（测试用）时写跳过、召回返回 `[]`，结构化记忆不受影响
- 上下文隔离：只按当前 `user_id` 查询，不跨用户召回

## 3. 跨会话效果

真实 API 冒烟（`eval_results/121433_memory_smoke`，临时拷贝库）：

1. 会话 1：用户说“以后叫我张先生，回复简洁点，以后默认发顺丰。另外请问七天无理由退货的运费谁承担？”
   - `memory_written=3`（3 条偏好）+ `vector_memory_written=1`
   - 回答以“好的张先生，已记下…”开头并简洁给出运费规则与引用
2. 会话 2（新 run、无聊天历史）：“你还记得我怎么称呼吗？我上次提到的快递偏好是什么？”
   - `memory_used=True, vector_memory_used=True`
   - 回答：“张先生，您希望被称呼为‘张先生’，快递偏好是默认发顺丰。”
3. 模糊情景召回（U-T9002）：
   - 会话 1：“我买的生鲜水果不想要了，能七天无理由退货吗？”
   - 会话 2（新 run）：“我上次问的那个不想要的东西，后来规则怎么说来着？”
   - `vector_memory_used=True`；回答复述上次结论（生鲜不支持七天无理由，依据 POL-RET-002 / POL-CAT-009）
   - 相似度校准：相关 query 0.51–0.58，不相关 query 0.36–0.37；阈值 0.45 位于两者之间

单测（`tests/test_hybrid_memory.py`）：偏好抽取/覆盖/去重/否定句、向量写入/召回/用户隔离/TTL 过期/PII 脱敏、跨会话注入、无 embedding 降级、`memory_vectors` 建表、冲突订单片段过滤——全量 117 测通过（测试默认 `DISABLE_VECTOR_MEMORY=1`，向量测试注入 fake embedder，离线确定性）。

**回归验证**（`final_v3_11_mem_dev`）：混合记忆开启下 v3 dev **91/91 = 100%**、一次解决率 100%，回归探针 11/11，多意图探针 6/6；本轮向量层写入 68 条对话片段、17 个用例发生语义召回（`vector_memory_recall_cases`）。此前曾出现同用户跨用例的冲突向量片段让 EV3-002 反问订单号（90/91），已通过“最近工单锚点 + 过滤其他订单片段 + prompt 优先级”修复。

## 4. 已知局限

- 偏好抽取是关键词/正则规则，只覆盖称呼、语气、物流三类；复杂表达或更多偏好类型需要 LLM 抽取，但会增加每轮成本
- 向量片段是逐轮原文截断，不是对话摘要；长对话后同一用户可能有较多片段，当前按相似度 top 2 召回，未做重要性/时间衰减加权
- embedding 调用本机实测约 1.7–2.1s/次（SiliconFlow bge-m3）；每次 run 约 1 次召回（有历史向量时）+ 1 次写入，增加约 3–4s 延迟，只影响开启 `--memory` 的请求；评测中 P50 也因此从 ~5s 升到 ~18s（叠加 API 波动）
- 评测库中同一 `user_id` 在多个用例间复用，向量记忆会被后续用例召回（与原有结构化记忆一致的行为）；因此评测结论需关注注入是否影响其它用例
- 仍然只做手机号 PII 脱敏；TTL 为固定值，无用户主动删除接口（重置演示库可整体清除）
