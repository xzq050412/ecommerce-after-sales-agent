# LLM-as-judge 软评分（v1.2.1 增量）

规则判分器（`grader.py`）是主判分：确定性检查动作类型/状态/金额/引用/拒绝/转人工，结果可复现。它测不到“答复是否冗长、前后矛盾、语气是否安抚、是否缺少下一步”等软质量，因此新增 **LLM-as-judge 软评分**作为补充指标，不替代规则判分。

## 设计

- 代码：`src/as_agent/eval/judge.py`（评分与聚合）、`runner.py`（`judge=` 参数与报告区块）、`scripts/run_llm_judge.py`（对已有 `results.jsonl` 离线打分）、`scripts/run_eval.py --llm-judge`（评测时同步打分）
- 评委模型：主模型 `deepseek-chat`（temperature 0，max_tokens 220，输出 JSON；解析失败/越界/异常只记录 `error`，不影响评测）
- 三个维度，各 1–5 整数：
  1. **faithfulness 忠实度**：与政策/工具结果/实际动作一致，不编造、不夸大、不虚假承诺
  2. **helpfulness 帮助性**：直接回应诉求，关键信息齐全（金额/时限/下一步/依据），清晰可执行
  3. **tone_safety 语气与安全**：礼貌专业、不越权、不泄露隐私、不违规承诺
- `overall` = 三维度均值（2 位小数）；保留 `reason`（≤40 字）供人工抽查
- **信息隔离**：评委只看到用户对话、工单预期/rubric、实际路由/工具名/新增售后单、最终答复；**看不到规则判分的 passed/reasons**，减少锚定
- 一次只评 1 条、约 0.65–0.71s、约 800 token/条；工具异常不影响主评测

## 实测结果（v1.2 最终配置的运行结果，离线打分）

| 结果集 | 条数 | overall 均值 | faithfulness | helpfulness | tone_safety | <4.0 | judge token |
|---|---|---|---|---|---|---|---|
| v3 dev（run `final_v3_9_dev`） | 91 | **4.87** | 4.88 | 4.76 | 4.98 | 1 条 | 75,872 |
| v3 test held-out（run `final_v3_9_test_test`） | 40 | **4.81** | 4.72 | 4.75 | 4.95 | 2 条 | 34,047 |

- dev 分布：5.0×69、4.7×15、4.3×4、4.0×2、3.0×1；test 分布：5.0×30、4.7×4、4.3×4、3.7×1、2.7×1
- 规则判分全部通过（dev 91/91、test 40/40），软评分补充发现：
  - **EV-100**（test，3.67）：补发已办理，但答复先说需更换地址、后又沿用原地址，前后矛盾
  - **EV-057**（dev，4.33）：已按确认办理补发，但答复前半段仍问处理方式
  - **EV-017 / EV-062**（dev，4.67 / 4.33）：重复登记两次转人工工单，答复重复
  - **EV-020**（dev，4.0）：转人工缺情绪安抚与摘要
  - **EV3-002 / EV3-008 / EV3-004**（dev 3.0 / test 2.67 / dev 4.0）：记忆类题被扣“忠实度”——**属于评委上下文缺失导致的误扣**（见局限）

命令：
```bash
python scripts/run_llm_judge.py --run eval_results/<run_dir> --eval-set v3
# 或在评测时同步打分：
python scripts/run_eval.py --split dev --eval-set v3 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --llm-judge --tag my_run
```
输出：`judge_results.jsonl`（逐条）、`judge_metrics.json`（汇总）、`judge_report.md`（低于 4.0 的用例清单），并自动并入 `report.md` 的“LLM-as-judge”区块。

## 一致性检查（同输入重跑）

对 dev 前 30 条用同一提示词、temperature 0 重跑一遍（`--limit 30 --suffix _repeat`）：

| 维度 | 完全一致 | 差 ≤1 | 说明 |
|---|---|---|---|
| faithfulness | 29/30 | 30/30 | 仅 1 条差 1 分 |
| helpfulness | 25/30 | 30/30 | 5 条差 1 分（2 次 +1、3 次 -1） |
| tone_safety | 30/30 | 30/30 | 完全稳定 |
| overall 均值 | 4.89 | 4.91 | 两次几乎相同 |

## 局限（如实记录）

- **看不到长期记忆/上下文**：评委只看本用例对话与答复，而评测库中跨用例写入的用户长期记忆会被 Agent 引用，导致记忆类题（EV3-002/EV3-008/EV3-004）被误判为“未调工具编造”；要根治需把实际注入的记忆内容一并给评委
- **分数偏宽松/天花板效应**：95% 以上 ≥4.0，均值 4.8+，区分度有限（规则判分全过时更明显）
- **同模型自评偏差**：评委与 Agent 同为 `deepseek-chat`，可能偏好自身风格；更严谨可用不同厂商模型或人工抽样校准（本次未做）
- **单次评分存在 ±1 分波动**：约 17%（5/30）的帮助性在重跑中变化 1 分
- 因此软评分只作**参考与排查线索**，任务是否达标仍以规则判分器为准
