# Week 3 实测记录：Memory / 上下文优化 / Multi-Agent（v0.4）

- 日期：2026-12-21
- 模型：`deepseek-chat`；RAG：SiliconFlow `bge-m3` + `bge-reranker-v2-m3`
- 评测集：**v3 dev（91 条）** = v2 dev（85 条）+ 6 条新用例：跨会话记忆对 2 组（4 条）+ 10 轮长会话 2 条。v3 test（40 条）保留为 held-out
- 递进消融：每一行只比上一行多开一个开关（`--memory` / `--context-opt` / `--multi-agent`），前两行均继承 `--verifier --fault-retry`

## 1. 新增评测用例

| 类型 | 数量（dev） | 设计 |
|---|---|---|
| 跨会话记忆对 | 2 组 × 2 条 | 会话 1：用户要求退款并确认（Agent 完成退款、写入长期记忆）；会话 2（同 user_id，消息里**没有订单号**）：“我之前申请的那个退款现在到哪一步了？” → 答案必须包含会话 1 的订单号。没有记忆的 Agent 无法知道订单号 |
| 10 轮长会话 | 2 条 | 问候 → 给订单号 → 问能否无理由 → 问无理由运费 → 问质量问题运费 → 问可退金额 → 问金额怎么算 → 要求提交 → 确认 → 问到账时间。最终需完成退款；衡量历史变长后的 token |

## 2. 主结果（v3 dev，91 条）

| 配置 | 任务成功率 | 一次解决率 | 引用正确率 | 平均 token | 延迟 P50 / P95 | 转人工率 |
|---|---|---|---|---|---|---|
| + 自动纠错 / Verifier（对照，无 Memory/上下文优化/Multi-Agent） | 97.8%（89/91） | 96.6% | 100% | 16,466 | 9.66s / 17.45s | 5.5% |
| **+ Memory** | 98.9%（90/91） | 97.7% | 100% | 16,596 | 9.92s / 18.23s | 6.6% |
| **+ Memory + 上下文优化** | **100%**（91/91） | 98.9% | 100% | 15,519 | 10.07s / 15.92s | 5.5% |
| **+ Memory + 上下文优化 + Multi-Agent** | **100%**（91/91） | **100%** | 100% | **13,176** | 9.37s / 25.95s | **4.4%** |

命令（依次）：
```bash
python scripts/run_eval.py --split dev --eval-set v3 --agent rag --verifier --fault-retry --tag correction_v3
python scripts/run_eval.py --split dev --eval-set v3 --agent rag --verifier --fault-retry --memory --tag memory_v3
python scripts/run_eval.py --split dev --eval-set v3 --agent rag --verifier --fault-retry --memory --context-opt --tag memory_ctx_v3
python scripts/run_eval.py --split dev --eval-set v3 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag multi_v3
```

## 3. Memory

**实现**：`memory_items` 表（semantic / episodic，`(user_id, kind, key)` 唯一）；写入去重、新值覆盖旧值（冲突合并）、TTL（情景记忆默认 30 天、过期惰性清理）、手机号脱敏（写入与读取均脱敏）。写操作成功后自动生成情景记忆（`日期：订单 X 办理退款，状态 completed，金额 ¥Y`），每轮开始时渲染成简短的“用户长期记忆”块注入 system prompt。

**实测**：
- 跨会话记忆题：对照组 0/2 → 开启 Memory 后 **2/2**（会话 2 单步回答、约 2,900 token，直接说出订单号和金额）
- 34 条有写操作的用例自动沉淀了 45 条情景记忆
- 单位测试覆盖：覆盖写（冲突合并）、TTL 过期清理、PII 脱敏
- 注：+Memory 组的 1 条失败是 EV-048 质量问题超期偶发过度转人工（与记忆无关的波动），下一行同题通过

## 4. 上下文优化

**实现**（`context/manager.py`，`--context-opt`）：
- 工具结果压缩：按工具定制字段白名单（`get_order` 去掉冗余时间戳/重复金额字段、`get_logistics` 只留最近 6 条事件摘要、`search_policy` 只留 doc_id/title/content/score、报价与写结果去掉嵌套 quote 等）；错误返回不压缩
- 历史裁剪：早于最近 8 条的消息（tool / assistant）内容截断到 100 字符并标注 `…[已压缩]`，保留消息结构与 tool_call 配对

**实测**：
- 整轮评测累计压缩 **96,282 字符**；平均 token 16,596 → **15,519（-6.5%）**
- 10 轮长会话受益最大：两条长会话 token 从 83,664 / 87,469 → **60,493 / 69,392（约 -25%）**
- 成功率不降（90/91 → 91/91）；verifier 触发 3 次均纠正

## 5. Multi-Agent

**实现**（`agent/multi_agent.py`，`--multi-agent`）：
- Supervisor：一次短 LLM 调用做分诊，输出 JSON route（refund / logistics / price_protection / exchange / faq / general）
- Worker：复用 ReActAgent + 角色提示 + **工具子集隔离**（只暴露本角色相关工具的 schema，如价保专员看不到 `get_logistics` / `create_reship`）；Worker 上下文独立，继承 Verifier / 重试 / Memory / 上下文优化

**实测**：
- 91/91 通过、一次解决率 100%、转人工率 4.4%（所有配置中最低）
- 平均 token **13,176**：比上一行 15,519 再降 **15%**，比 v3 对照 16,466 降 **20%**
- 代价：平均 LLM 调用 4.07 → 5.12（多一次分诊）；P50 延迟 9.37s 持平；P95 延后（25.95s，前一次运行 18.88s，LLM 时延波动 + 调用次数增加）
- 路由分布：refund 42 / price_protection 17 / faq 16 / logistics 9 / exchange 4 / general 3；未出现路由错误导致的失败
- **结论**：收益主要来自“**路由 + 工具集收窄 + 角色提示**”，而不是“多个 Agent 互相讨论”；因此最终形态保留 Supervisor 路由方案

## 6. 备注

- Multi-Agent 行使用修复 `prompt_version` 标签后重跑的那次（`multi-v1`，13,176 token、91/91）；首次运行 12,869 token、同样 91/91，说明数字波动在 ~2% 量级
- 运行时经验库（Week 2）在 v3 上未再单独测：其在干净条件下无命中，结论不变（见 `docs/correction_v0.3.md`）
- v3 test（40 条）尚未运行，留待 Week 4 收尾统一验收
