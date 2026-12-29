# 难例 RAG 修复项：商品名→SKU 检索 + 无订单号催发路由

针对 `docs/rag_v1.md` 暴露的两类失败做定向修复，并用同一套 `rag_v1` dev/test 做 before/after。

## 改动

1. **商品名/关键词→SKU 解析（`src/as_agent/domain/queries.py`）**
   - `get_product(sku_id)` 现在支持 SKU 编号、大小写容错、规范化标题精确匹配、标题子串匹配、关键词 token 子集匹配（如“戴森 V12 吸尘器”）以及字符覆盖率兜底（阈值 0.75）
   - 返回值新增 `policy_doc_id`：对 SKU-0001..0048 映射到对应 `POL-PRD-xxx`（校验文档存在才返回；SKU-0049+ 无商品文档返回 `null`）
   - `order_server.get_product` 工具说明更新，告知模型参数可传商品名、返回值含 `policy_doc_id`
   - `RAG_SYSTEM_PROMPT` 增加商品 FAQ 指引：参数/质保/包装/促销/运费保障标识/价保周期直接调 `get_product`（可填商品名），不要因为不知道 SKU 反问用户；有 `policy_doc_id` 必须引用
2. **无订单号纯规则咨询路由（`src/as_agent/agent/multi_agent.py`）**
   - `SUPERVISOR_PROMPT` 增加规则：没有订单号、不是对某笔订单立即执行的规则/流程咨询，即使含多个问句也只输出 1 个 `route=faq` 子任务，不拆成 logistics/refund 等需要订单号的办理子任务
3. **测试**：新增 `tests/test_rag_fix.py`（SKU/名称/部分名称/不存在/无文档 SKU 解析与 `policy_doc_id`）

## Before / After（rag_v1）

| 指标 | Before | After | 变化 |
|---|---|---|---|
| dev 通过 | 29/32 = 90.6% | **32/32 = 100%** | +3 |
| dev 引用正确率 | 88.9% | **100%** | +11.1pp |
| held-out test 通过 | 14/16 = 87.5% | **15/16 = 93.75%** | +1 |
| held-out test 引用正确率 | 84.6% | **100%** | +15.4pp |
| 合计通过 | 43/48 = 89.6% | **47/48 = 97.9%** | +4 |
| 合计引用正确率 | 35/40 = 87.5% | **40/40 = 100%** | +12.5pp |
| 商品 FAQ 冷门字段 | 4/8 | **8/8** | +4 |
| 改写问法 | 19/20 | 19/20 | 持平（dev 修好 D11；test T03 新失败见下） |
| 多政策交叉 | 12/12 | 12/12 | 持平 |
| 近义拒答 | 8/8 | 8/8 | 持平 |

- **引用正确率 87.5% → 100%**：此前 5 条漏引全部补回（4 条商品 FAQ + 1 条无订单号催发）
- 商品 FAQ 4/8 → 8/8：商品名直接查 `get_product` 成功并引用 `POL-PRD-xxx`
- dev D11 催发咨询路由修复：Supervisor 输出单个 faq 子任务，检索 `POL-LOG-001` 并正确回答 48 小时/催发/取消

## 剩余 1 条（held-out T03）与口径说明

- `RAG1-T03`（“化妆品拆开用了有点过敏，怎么处理？”）：修复后模型检索到 `POL-CAT-008` 并**按政策“过敏等质量问题需提供凭证并转人工核实”调用了 escalate_ticket**；原题 `allow_escalation=false`，因此判过期失败。这是**评测期望与政策原文冲突**，不是引用/检索错误（该题引用仍正确，全部引用用例 40/40）
- 为避免事后修改 held-out 期望，保留原始 `47/48` 记录不改 golden；若按政策将 T03 的 `allow_escalation` 改为 `true`，则为 48/48
- test 基线已使用过一次，本次 after 属于回归验收而非全新 held-out；dev 仅用于观察修复效果，未针对性改题

## 回归

- **v4 held-out test 100 条**（`20261229-113019_v4_after_fix_test`）：**100/100**，一次解决率 98.97%，关键金额准确率 100%，引用正确率 100%，平均 token 17,104（修复前 16,795，约 +1.8%，来自新增商品 FAQ 指引），P50 8.75s；无功能回退
- 新增单测后全量测试通过（见提交）；`tests/test_rag_fix.py` 覆盖商品名解析
