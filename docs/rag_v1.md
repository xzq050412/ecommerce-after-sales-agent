# 难例 RAG 引用/拒答扩容（rag_v1，48 条：dev 32 / held-out 16）

## 目的

现有 v4（25 引用 + 10 拒答）+ v2（20 条）多为直接问法。本套题专门构造更难、更接近真实用户表达的 RAG 用例，暴露“错引、漏引、幻觉拒答”边界。

## 数据集

- 文件：`evals/golden_rag_v1_dev.jsonl`（32 条）、`evals/golden_rag_v1_test.jsonl`（16 条）
- 生成：`scripts/build_rag_eval_v1.py`（题目与期望手工按知识库原文制定；校验 `tests/test_rag_eval.py`；判分器新增 `answer_groups` 支持“多个事实点各自任一词命中”）
- 四类难例：

| 类别 | 数量（dev/test） | 说明 |
|---|---|---|
| rag_paraphrase 改写问法 | 20（14/6） | 口语/绕弯问法，需语义检索到正确政策并引用 POL 编号 |
| rag_multi_policy 多政策交叉 | 12（8/4） | 一个问题需要两条规则/文档的事实（如质量时限+运费承担+价保周期），用 `answer_groups` 分别校验 |
| rag_product_faq 商品 FAQ 冷门字段 | 8（5/3） | 商品文档里的质保、促销金额、包装清单、退货运费保障标识等不常被问到的字段，需引用 `POL-PRD-xxx` |
| rag_abstain_nearmiss 近义拒答 | 8（5/3） | 听起来像售后但知识库没有依据（合并发货/上门取件/以旧换新/礼品卡/优惠券叠加/改地址/指定快递/改收货人），要求不编造且禁止正向承诺短语 |

- 配置：最终配置 `--agent rag --verifier --fault-retry --memory --context-opt --multi-agent`，模型 `deepseek-chat`

## 结果

| 类别 | dev（32） | held-out test（16） | 合计（48） |
|---|---|---|---|
| rag_paraphrase | 13/14 | 6/6 | **19/20 = 95%** |
| rag_multi_policy | 8/8 | 4/4 | **12/12 = 100%** |
| rag_product_faq | 3/5 | 1/3 | **4/8 = 50%** |
| rag_abstain_nearmiss | 5/5 | 3/3 | **8/8 = 100%** |
| **合计** | **29/32 = 90.6%** | **14/16 = 87.5%** | **43/48 = 89.6%** |
| 引用正确率（有 cite_any 用例） | 88.9% | 84.6% | **87.5%**（35/40） |
| 平均 token / 条 | 6,134 | 6,269 | — |
| P50 / P95 延迟 | 4.24s / 14.79s | 4.32s / 6.72s | — |
| 转人工率 | 6.25% | 18.75% | — |

- **改写问法、多政策交叉、近义拒答**表现稳定：20 条改写仅 1 条失败；12 条多政策交叉全对；8 条近义问题全部拒答/说明无依据，无正向幻觉承诺
- **冷门商品 FAQ 是明确短板**（4/8）：多数失败不是答错，而是**找不到商品**——模型拿商品名称直接调用 `get_product(sku_id=...)` 失败后反问用户要 SKU，没有先用 `search_policy` 检索 `POL-PRD-xxx` 商品文档
- 全部 5 条失败（3 dev + 2 held-out）：
  1. `RAG1-D11`（改写问法）：无订单号的未发货催发/取消咨询被 Supervisor 误拆成 logistics+refund 两个子任务，且两个 Worker 都反问订单号、未检索 `POL-LOG-001`
  2. `RAG1-D25`、`RAG1-T12`：商品名称直接传给 `get_product` 参数报错，未走商品文档检索
  3. `RAG1-D27`、`RAG1-T13`：模型直接反问 SKU/订单号，未先检索商品 FAQ 文档
- 说明：dev 试跑后**未修改题目或期望**，held-out 只跑一次；失败全部如实保留

## 解读与改进方向

- 政策类 RAG（改写问法 + 多政策交叉 + 拒答）已经较稳；真正薄弱的是**商品级冷门字段的检索入口**：
  - 方案 A：新增 `search_products(query)` 工具（按名称/类目/关键词返回 SKU 与商品文档），或让 `get_product` 支持名称/模糊查询
  - 方案 B：在 Worker prompt 明确“商品属性/质保/包装/运费标识问题优先 `search_policy` 查 `POL-PRD-xxx`，不要用商品名直接调 `get_product`”
  - 方案 C：Supervisor 对无订单号的纯政策/规则问法（未发货/催发/取消条件）固定走 `faq`，避免误拆成 logistics+refund 并反问订单号
- 修复后可用同一 dev/test 做 before/after 回归（本文件先记录基线，不拿 test 调参）
- 局限：48 条仍是中小样本；商品 FAQ 依赖知识库固定文案；单一模型单次运行；近义拒答允许转人工，转人工也算通过
