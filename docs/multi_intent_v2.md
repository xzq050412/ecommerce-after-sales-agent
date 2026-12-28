# 多意图复合工单评测 v2（20 条：dev 12 / held-out 8）

## 目的

把多意图探针从 v1 的 6 条 dev-only 扩展到 20 条并做 dev/held-out 切分，验证 Supervisor 拆解（1–4 子任务）、专家 Worker 工具/上下文隔离、不同订单并行与 composite 逐项判分的稳定性。

## 数据集

- 文件：`evals/multi_intent_v2_dev.jsonl`（12 条）、`evals/multi_intent_v2_test.jsonl`（8 条）
- 生成：`scripts/build_multi_intent_v2.py`（确定性选择单商品订单；20 条共使用 **37 个互不重复的订单**，且不与 `multi_intent_v1` 订单重叠；金额/状态由规则引擎计算）
- 题面：单轮消息包含 2–3 个独立诉求，明确“都确认按规则直接办理”（Supervisor 需把“用户已确认”写入子任务，Worker 直接执行）
- 覆盖 13 种场景组合：两单退款、两单退款含大额 pending_approval、退款+价保、退款+丢件补发、退款+连续派送失败补发、退款+揽收超时核实、退款+在途停滞核实、换货+价保、换货+丢件补发、价保+发票转人工、退款+生鲜无理由咨询、退款+换货时限咨询、三意图（退款+价保+物流；退款+补发+价保到账咨询）
- 判分：`outcome=composite`，`actions` 逐订单校验类型/状态/金额/issue_type/reship_reason/escalate；答复关键词与引用在合并答复上校验
- 校验：`tests/test_multi_intent_v2.py`

## 运行

```bash
python scripts/run_multi_intent_probes.py --stage v2 --split dev
python scripts/run_multi_intent_probes.py --stage v2 --split test   # held-out 仅验收跑一次
```

结果目录：`eval_results/20261229-003300_multi_intent_v2_dev`、`eval_results/20261229-003737_multi_intent_v2_test`

## 结果

| 指标 | dev（12） | held-out test（8） | 合计（20） |
|---|---|---|---|
| 复合工单成功率 | **12/12 = 100%** | **8/8 = 100%** | **20/20 = 100%** |
| route 全部为 `composite:...` | 12/12 | 8/8 | 20/20 |
| 子任务数 | 2 子任务 11 条、3 子任务 1 条 | 2 子任务 7 条、3 子任务 1 条 | 18 条×2 + 2 条×3 |
| `parallel=true`（不同订单并行） | 10/12 | 5/8 | 15/20 = 75% |
| verifier 触发次数 | 1 | 0 | 1 |
| 平均 token / 条 | 26,912 | 25,381 | **26,300** |
| P50 延迟 | 16.50s | 19.91s | **16.96s** |
| P95 延迟 | 42.81s | 39.04s | **43.11s** |

- 全部 37 个售后写操作（退款/价保/补发/换货/转快递核实）+ 2 个转人工动作均按预期订单、状态、金额、原因通过校验
- 三意图用例两条均正确拆成 3 个子任务：
  - `MI2-D12`：refund + price_protection + logistics（pickup_timeout，3 个不同订单，并行）
  - `MI2-T08`：refund + reship(lost) + faq（价保到账政策，带引用 POL-PP-005）
- 大额 pending_approval 与普通 completed 混合（`MI2-D02`）分别按预期终态落库，未把待审批订单误标为已退款

## 观察与局限

- **路由归属**：丢件/派送失败补发诉求被 Supervisor 归到 `exchange` 专家（`exchange` 工具子集包含 `create_reship`），结果正确，因此 `composite:refund+exchange` 出现 4 次；说明结果导向判分不绑定具体路由名是合理的
- **并行判定**：`parallel = all(order_ids) and len(set(order_ids)) == len(order_ids)`；含 FAQ 子任务的复合工单（`order_id=None`）或 FAQ 被附上同一订单号时会退化为顺序执行（本批 5/20 未并行：D10/D11、T06/T07/T08），但全部通过。后续可把只读 FAQ 子任务排除出并行判定条件以提升速度
- 题面均为单轮显式多诉求 + 已确认，未覆盖多轮中途改诉求/撤销、同一订单两个互斥写操作、4 子任务上限边界
- 单一模型 `deepseek-chat` + 小模型 Supervisor（SiliconFlow Flash）；单次运行，未做多轮重复
- 新增仅用于记录的 `subtasks` / `parallel` 字段与 `composite_cases` / `parallel_cases` 指标，不改变 Agent 行为；回归探针 11/11 通过（run `20261229-005510_probes_after`，平均 11,296 token/条，verifier 触发 2 次）
