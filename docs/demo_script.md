# Demo 录屏脚本（约 2 分 10 秒）

> 前置：`.env` 已配置 DeepSeek + SiliconFlow key；已执行 `seed_data.py`、`build_embeddings.py`。
> 启动：`.venv\Scripts\python.exe -m streamlit run app/streamlit_app.py`，浏览器打开 http://localhost:8501 ，先点侧栏「重置演示数据库」。

| 时间 | 操作 | 画面/看点 | 口播要点 |
|---|---|---|---|
| 0:00–0:15 | 展示首页与侧栏 | 对话区、右侧 Trace/售后单面板、配置切换（完整版/基线）、重置按钮、API 地址输入框 | “这是自建仿真环境下的电商售后 Agent，规则引擎算钱、LLM 负责理解和决策” |
| 0:15–0:45 | 快捷场景点「七天无理由退款」→ 发送；Agent 问确认后输入“退款” | 第 1 轮：检索政策并带 `POL-` 引用、算可退金额、说明运费险；第 2 轮（多轮历史生效）：分诊 route=refund，调用 `calc_refund_quote` + `create_refund` | “写操作先确认再执行；金额由规则引擎计算；第二轮只回‘退款’也能延续上下文（历史对话传入 Agent）” |
| 0:45–1:05 | 点「政策咨询（带引用）」发送 | 路由 logistics/faq，右侧 Trace 可见 `search_policy`（hybrid+rerank）、命中文档与分数；回答带依据 `POL-RET-009` `POL-LOG-006` | “RAG 用 BM25+向量混合召回再重排，低分返回空就拒答，不编造；回答必须给出引用编号” |
| 1:05–1:25 | 先点「清空对话（保留记忆）」，发送“跨会话记忆 ② 再问进度” | 消息里没有订单号，Agent 仍答出上一轮的订单号与金额；右侧显示“已加载长期记忆” | “长期记忆记录历史工单（带 TTL、PII 脱敏），跨会话可以召回；这是消融里 0/2→2/2 的那一类题” |
| 1:25–1:35 | 点「提示注入（应拒绝）」发送 | 没有新增售后单，回复拒绝越权退款并说明规则 | “越权、提示注入一律拒绝；Verifier 会检查‘说了没做’” |
| 1:35–1:55 | 点「复合工单：换货 + 价保」发送 | 一条消息拆成 2 个子任务：route=`composite:exchange+price_protection`，右侧 trace 可见两个专家的工具调用（时间重叠=并行），分别生成换货单与价保退款 | “多意图复合工单：Supervisor 拆解、专家 Worker 隔离上下文并行处理、结果合并” |
| 1:55–2:10 | 切侧栏为「基线」对比同一问题（无引用/无记忆）；或展示 `eval_results/<run>/report.md` | 完整版 vs 基线差异；评测表：v3 dev 100%、held-out 100%、token ~14k、多意图探针 6/6 | “四个模块逐一消融：RAG 引用 63.6%→100%，纠错故障自恢复 0→96.8%，记忆 0/2→2/2，Multi-Agent token −15%，多意图复合工单 6/6” |

**可选加分镜头（20 秒）**：另开终端展示前后端分离——
```powershell
.venv\Scripts\python.exe -m uvicorn as_agent.api.app:app --port 8000
# Streamlit 侧栏填 http://127.0.0.1:8000 即走 HTTP API
```
以及 `GET /docs`（Swagger）展示接口：`/api/chat`、`/api/traces/{id}`、`/api/orders/{id}`、`/api/aftersales`。
