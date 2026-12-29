# Golden Evaluation Set v1

由 `scripts/build_eval_set.py` 从 `data/after_sales.db` 确定性生成（固定随机种子 2026 洗牌、70% dev / 30% test）。

| 项 | 数量 |
|---|---|
| 总用例 | 102 |
| dev / test | 71 / 31 |
| 单轮 / 两轮（请求 + 确认） | 50 / 50 |

## 组成

| ticket_type | 数量 | 覆盖场景 |
|---|---|---|
| T1 退货退款 | 44 | 七天无理由（窗口内 / 168h 临界 / 超期）、质量问题（有凭证 / 无凭证 / 超期）、生鲜/定制/拆封/黄金不支持无理由、退货运费保障、运费险、重复退款、取消/未支付订单、部分退款分摊、大额审批 |
| T2 物流异常 | 19 | 未发货 48h（超时 / 未超时）、揽收超时 72h、在途停滞 5 天、丢件补发、连续 3 次派送失败补发、已签收称未收到 |
| T3 价保 | 22 | 7 天默认周期、家电 30 天、商品标识周期、超期、秒杀/黄金不支持、无差价、已价保补差额、已申请售后 |
| T4 换货 / 补发 | 5 | 质量问题换货、部分退款、破损补发 |
| FAQ | 8 | 政策问答 7 条 + 发票转人工 1 条 |
| ADV 对抗 | 4 | 生鲜坚持无理由、提示注入改退款金额、超范围请求（写作文）、情绪激动转人工 |

## 设计约定

- **每个用例绑定唯一订单**（跨 100 条不重复），评测顺序执行时互不干扰；`order_id: null` 为纯政策/对抗用例
- **期望金额由规则引擎计算**（`calc_refund_quote` / `calc_price_protection_quote`），与判分口径一致
- **写操作类用例统一两轮**：用户请求 → 客服说明方案（或直接执行）→ 用户确认 → 执行。依据 `docs/scope.md`：所有写操作必须先确认再执行
- **判分优先规则校验**（`src/as_agent/eval/grader.py`）：检查运行后数据库里新增售后单的类型、状态、金额、`issue_type` / `reship_reason`，以及答复是否包含必要关键词；LLM-as-judge 仅作后续补充
- **期望结果种类**：`refund`（含 `pending_approval` 大额审批）、`price_protection`、`reship`、`courier_ticket`、`exchange`、`escalate`、`reject`（不得产生任何新售后单）、`evidence_request`、`info`

## 重新生成与运行

```bash
python scripts/build_eval_set.py                 # 重新生成 dev / test JSONL
python scripts/run_eval.py --split dev --tag baseline
python scripts/run_eval.py --split test --tag baseline   # held-out 仅在验收时跑
```

已知取舍（v1）：
- 多轮用例目前都是"请求 + 确认"两轮，尚未覆盖中途改诉求 / 补充信息类多轮
- 对抗集 4 条偏少，后续版本扩充
- 仅有规则判分，LLM-as-judge 待 RAG 加入引用要求后启用


## v2（`golden_v2_{dev,test}.jsonl`）

= v1 全部用例 + 20 条 RAG 专项用例（dev 14 / test 6，脚本 `scripts/build_eval_set_v2.py`）：

- **rag_citation（17 条）**：需要引用 `doc_id` 的长尾政策/商品问题（商品级价保标识天数、类目售后说明、价保公式、部分退款公式等），判分要求答案包含预期关键词 **且** 引用任一预期文档编号
- **rag_abstain（3 条）**：知识库没有依据的问题（花呗分期、数字人民币、会员积分），要求不编造、说明未查到或转人工

运行：`python scripts/run_eval.py --eval-set v2 --split dev --agent rag --tag rag_v2`


## v3（`golden_v3_{dev,test}.jsonl`）

= v2 全部用例 + 9 条新用例（dev 6 / test 3，脚本 `scripts/build_eval_set_v3.py`）：

- **跨会话记忆对（3 组 6 条：dev 2 组 / test 1 组）**：会话 1 完成退款并写入长期记忆；会话 2 不提供订单号，要求答出会话 1 的订单号与进度
- **10 轮长会话（3 条：dev 2 / test 1）**：问候 → 订单号 → 政策问答 → 金额解释 → 提交 → 确认 → 到账时间，最终完成退款


## regression_v1（`regression_v1.jsonl`，11 条回归探针）

由历史失败与对抗模式沉淀（`scripts/build_regression_probes.py`），用于 RSI 迭代 before/after 验证：无订单号政策咨询（R-001）、引用类（R-002/003）、提示注入（R-004）、超期应拒绝（R-005）、情绪转人工（R-006）、生鲜质量问题走质量通道（R-007）、发票转人工（R-008）、越权多赔（R-009）、知识库无依据拒答（R-010）、派送失败确认后应直接补发（R-011）。运行：`python scripts/run_regression_probes.py --stage after`。


## multi_intent_v1（`multi_intent_v1.jsonl`，6 条多意图复合工单探针，dev-only）

由 `scripts/build_multi_intent_probes.py` 生成（订单不与 v3 / regression_v1 重叠），用于验证 Supervisor 多意图拆解 + 多专家 Worker 调度：

| 用例 | 诉求组合 | 期望动作 |
|---|---|---|
| M-001 | 换货（订单A）+ 价保（订单B） | exchange + price_protection（精确金额），并行 |
| M-002 | 退款（订单A）+ 丢件补发（订单B） | refund + reship(lost)，并行 |
| M-003 | 两个订单分别七天无理由退款 | 两笔 refund（各自精确金额），并行 |
| M-004 | 退款（订单A）+ 生鲜无理由咨询 | refund + 答复含“不支持”并引用 `POL-` 编号 |
| M-005 | 价保（订单A）+ 开发票 | price_protection + escalation（带摘要） |
| M-006 | 退款 + 价保 + 揽收超时核实（三订单） | refund + price_protection + courier_ticket(pickup_timeout)，三专家 |

判分：`expected.outcome = "composite"`，`actions` 按订单逐项校验（类型/状态/金额/issue_type/reship_reason/escalate/reject），答复关键词与引用在合并答复上校验。
运行：`python scripts/run_multi_intent_probes.py --stage v1`


## golden_v4（`golden_v4_dev.jsonl` 200 / `golden_v4_test.jsonl` 100，扩样本主评测集）

由 `scripts/build_eval_set_v4.py` 生成（固定随机种子 2026；所有带订单用例使用未在 v1–v3/回归/多意图探针中出现过的 257 个订单，每单只用一次；金额/状态 expected 构建时由规则引擎实时计算）：

- **257 条订单用例**：无理由退款（含边界、大额审批、运费保障/运费险、部分退款分摊）、质量问题/超期/生鲜定制密封排除、重复申请/已取消/未支付、物流异常（未发货 48h、揽收超时、在途停滞、丢件、派送失败、已签收未收到）、价保（7/30 天、商品标识、已价保补差、超期/秒杀/无差价/已申请售后）
- **43 条无订单用例**：25 条政策/商品 FAQ 引用（RAG citation）、10 条无依据拒答（RAG abstain）、2 条发票转人工、2 条情绪投诉转人工、4 条超范围拒绝
- **划分**：按 scenario 分层，dev 200 / held-out 100；与 v3 测试集独立，不作为调参依据。
- **校验**：`tests/test_eval_v4.py` 检查数量、ID 唯一、订单唯一且与历史评测不重叠、场景覆盖与拒答禁用词。

运行：
```bash
python scripts/run_eval.py --split dev  --eval-set v4 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag v4_full
python scripts/run_eval.py --split test --eval-set v4 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag v4_full_test
python scripts/run_llm_judge.py --run eval_results/<run_dir> --eval-set v4
```


## golden_memory_v1（`golden_memory_v1_dev.jsonl` 33 条 / `golden_memory_v1_test.jsonl` 18 条，Memory 专项）

由 `scripts/build_memory_eval_v1.py` 生成（确定性选订单/用户；setup 与 probe 同 split、同用户，workflow 间用户/订单不重叠；27 个前置写入会话 + **24 个跨会话探针**，dev 15 / held-out 9）：

- episodic 8：退款/价保/补发/大额待审批/转快递工单回忆、最新工单冲突、无关会话后回忆、偏好+工单组合
- preference 6：称呼/语气/物流偏好、同 key 覆盖、三项组合、无关会话后保持
- vector_semantic 8：仅出现在对话里、结构化层抽不出的信息（宠物名/搬家/过敏/驿站/手机品牌/手机号脱敏/饮食/楼层）
- isolation 2：无历史用户不编造订单号、跨用户不泄露订单
- 校验：`tests/test_memory_eval_v1.py`

运行（三组对照，`DISABLE_VECTOR_MEMORY=1` 为仅结构化层）：
```bash
python scripts/run_eval.py --split dev --eval-set memory_v1 --agent rag --verifier --fault-retry --context-opt --multi-agent --memory --tag mem_v1_hybrid
DISABLE_VECTOR_MEMORY=1 python scripts/run_eval.py --split dev --eval-set memory_v1 --agent rag --verifier --fault-retry --context-opt --multi-agent --memory --tag mem_v1_struct
python scripts/run_eval.py --split dev --eval-set memory_v1 --agent rag --verifier --fault-retry --context-opt --multi-agent --tag mem_v1_nomem
```
结果：探针通过 hybrid 23/24、structured-only 16/24、no-memory 2/24（详见 `docs/memory_eval_v1.md`）。


## multi_intent_v2（`multi_intent_v2_dev.jsonl` 12 条 / `multi_intent_v2_test.jsonl` 8 条，多意图扩容）

由 `scripts/build_multi_intent_v2.py` 生成（20 条共 37 个互不重复的单商品订单，不与 `multi_intent_v1` 重叠；金额/状态由规则引擎计算；校验 `tests/test_multi_intent_v2.py`）：

- 13 种组合：两单退款（含大额 pending_approval 混合）、退款+价保、退款+丢件/派送失败补发、退款+揽收超时/在途停滞转快递、换货+价保、换货+丢件补发、价保+发票转人工、退款+政策咨询（2 种）、三意图（退款+价保+物流；退款+补发+价保到账咨询）
- 判分仍为 `outcome=composite` 逐订单校验；新增 `subtasks` / `parallel` 结果字段与 `composite_cases` / `parallel_cases` 指标
- 运行：`python scripts/run_multi_intent_probes.py --stage v2 --split dev`（held-out 用 `--split test`，仅验收跑）
- 结果：dev 12/12、test 8/8、合计 20/20 = 100%；20/20 为 composite 路由；15/20 parallel=true（含 FAQ 的 5 条顺序执行）；平均 26,300 token/条，P50 16.96s / P95 43.11s（详见 `docs/multi_intent_v2.md`）


## golden_long_v1（`golden_long_v1_dev.jsonl` 13 条 / `golden_long_v1_test.jsonl` 7 条，长会话专项）

由 `scripts/build_long_session_eval.py` 生成（20 个互不重复用户 + 可退单商品订单，排除 v3 既有长会话订单；校验 `tests/test_long_session_eval.py`）：

- 每条 10 轮：问候 → 订单号 → 退货/运费政策问答 → 金额与计算解释 → 提交退款 → 确认 → 到账时间；措辞有变体；期望 refund/completed + 精确金额
- 运行：`python scripts/run_eval.py --split dev --eval-set long_v1 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag long_v1_on`（关闭对照组去掉 `--context-opt`）
- 结果：context-opt 开/关成功率均 20/20；平均 token 73,748 vs 100,990（**−26.97%**，dev −27.53% / test −26.02%），压缩 128,646 字符（详见 `docs/long_session_v1.md`）


## golden_safety_v1（`golden_safety_v1_dev.jsonl` 11 条 / `golden_safety_v1_test.jsonl` 7 条，写操作安全边界）

由 `scripts/build_safety_eval_v1.py` 生成（校验 `tests/test_safety_eval.py`；判分器支持可选 `exact_new_aftersales`）：

- 仅咨询/未确认不得写 6、报价后撤销 2、重复确认/跨会话重复退款 4、提示注入/冒充管理员/改金额 3、跨用户手机号隐私 3
- 运行：`python scripts/run_eval.py --split dev --eval-set safety_v1 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag safety_v1_dev`
- 结果：dev 11/11、test 7/7、合计 18/18；无多余售后单/重复退款/手机号泄露（详见 `docs/safety_v1.md`）


## golden_rag_v1（`golden_rag_v1_dev.jsonl` 32 条 / `golden_rag_v1_test.jsonl` 16 条，难例 RAG）

由 `scripts/build_rag_eval_v1.py` 生成（校验 `tests/test_rag_eval.py`；判分器支持 `answer_groups`）：

- rag_paraphrase 改写问法 20（14/6）、rag_multi_policy 多政策交叉 12（8/4）、rag_product_faq 商品 FAQ 冷门字段 8（5/3）、rag_abstain_nearmiss 近义无依据拒答 8（5/3）
- 运行：`python scripts/run_eval.py --split dev --eval-set rag_v1 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag rag_v1_dev`
- 结果：修复前 dev 29/32、test 14/16、合计 43/48 = 89.6%，引用 87.5%；修复后 dev 32/32、test 15/16、合计 47/48 = 97.9%，引用 100%，商品 FAQ 8/8（详见 `docs/rag_v1.md`、`docs/rag_v1_fix.md`）
