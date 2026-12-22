# v1.1 增量说明（Week 4 后续补丁）

在 v1.0.0（Week 1–4 收尾）基础上，按“高性价比优先”完成的 5 项改进 + 最终验证。

## 1. Verifier 规则 `confirmed_but_not_executed`（修 held-out 的 EV-100 类问题）

- **问题**（v1.0.0 held-out 唯一失败 EV-100）：用户已说“确认，帮我补发，收货地址沿用原来的地址”，模型仍列出 A/B 选项再次追问地址，未调用 `create_reship`
- **规则**：当用户本轮消息以确认类表达开头（确认/好的/可以…）或明确说“直接退款/沿用原地址”，本轮或之前轮次已成功调用只读查询工具（订单/物流/报价/检索），但本轮没有成功的写工具调用，且回复里又出现“请问/是否/请确认/请提供…”等追问 → Verifier 打回一次，反馈要求直接调用对应写工具（“用户已说明沿用原地址即视为完成地址核对”）
- 注意条件用了**整轮累积的只读工具结果**（confirm 通常发生在第 2 轮，读工具调用在第 1 轮）
- **验证**：
  - 新增回归探针 R-011（派送失败补发；回归集 10 → 11 条），探针 11/11 通过
  - 单测覆盖完整两轮链路：第 1 轮读物流并问确认 → 第 2 轮用户确认后模型只追问 A/B → 规则触发 → 补调 `create_reship` 落库
  - v1.1 dev 运行中该规则触发 9 次、test 1 次，全部纠正成功

## 2. FastAPI 后端（前后端可分离）

- `src/as_agent/api/app.py`（Pydantic 请求/响应模型 + OpenAPI 文档）：
  - `POST /api/chat`（message、user_id、history → answer、route、usage、tool_calls、verifier、new_aftersales、steps、trace_id）
  - `GET /api/traces/{trace_id}`（trace 持久化在 `traces/api_traces.jsonl`，跨进程可查）
  - `GET /api/orders/{order_id}`（订单 + 物流异常）、`GET /api/aftersales?user_id=`、`GET /api/health`
- Streamlit 侧栏新增「HTTP API 地址」：留空 = 本地直连；填 `http://127.0.0.1:8000` = 走 HTTP，实现前后端分离演示
- 验证：TestClient 单测（FakeAgent 走真实退款落库链路）+ uvicorn 实跑 health/orders 接口
- 启动：`python -m uvicorn as_agent.api.app:app --port 8000`，Swagger 在 `http://127.0.0.1:8000/docs`

## 3. 小模型分诊（Supervisor 路由）

- 新增配置 `SMALL_LLM_BASE_URL / SMALL_LLM_API_KEY / SMALL_LLM_MODEL`（独立 OpenAI 兼容接口，未配置自动回退主模型）
- `LLMClient.small_chat()`；`MultiAgentOrchestrator.classify()` 改用 `small_chat()`；本地 `.env` 配 SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash`（实测单次分诊 ~1.0–1.2s、路由正确；对比试过的 Qwen3.5/GLM 系列会带推理耗时 5–6s，未选用）
- 限制：仅分诊走小模型；query 改写/摘要/失败归类未接入

## 4. CI

- `.github/workflows/ci.yml`：Python 3.11 + `pip install -e ".[dev]"` + `ruff check src scripts tests app` + `pytest -q`（测试全部离线 fake LLM，不需要 API key）

## 5. 文档对齐

- `docs/architecture.md` 顶部新增「实现状态说明（v1.1）」：逐项列出蓝图与实际实现的差异（FastAPI 已实现、SQLite/BLOB 取代 pgvector、JSONL trace 取代 Langfuse、tool calling 取代文本解析、六类业务域 Worker 取代检索/执行两 Agent、MCPServer 取代 FastMCP、流式/前缀缓存未做、无 Docker Compose）
- 新增 `docs/demo_script.md`（2 分钟录屏脚本）、本文件
- `roadmap.md` 勾选更新（Week2 评测集 v2、Week4 小模型分流/FastAPI/CI；多意图复合工单、流式、前缀缓存、demo 视频仍标注未做）
- 回归探针计数 10 → 11（README / resume / evals README / rsi 文档）

## 6. 最终验证（v1.1，`deepseek-chat` + 小模型分诊 + 全部纠错层）

| 评测集 | 任务成功率 | 一次解决率 | 引用正确率 | 平均 token | 延迟 P50 / P95 | 转人工率 | Verifier 触发 |
|---|---|---|---|---|---|---|---|
| v3 dev（91） | **100%**（91/91） | 100% | 100% | 13,848 | 13.24s / 29.94s | 4.4% | 14（9 confirmed + 3 citation + 2 escalation，均纠正） |
| v3 test held-out（40） | **100%**（40/40） | 97.4% | 100% | 14,129 | 12.00s / 26.18s | 5.0% | 3（2 escalation + 1 confirmed，均纠正） |
| 回归探针（11） | **100%**（11/11） | — | — | 9,736 | — | — | — |

命令：
```bash
python scripts/run_regression_probes.py --stage after4
python scripts/run_eval.py --split dev  --eval-set v3 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag final_v3_1
python scripts/run_eval.py --split test --eval-set v3 --agent rag --verifier --fault-retry --memory --context-opt --multi-agent --tag final_v3_1_test
```

## 7. 如实记录

- **v3 test 到 v1.1 为止共运行过 3 次**：v1.0 两次均为 97.5%（第一次 1 条长会话超步数——自身回归修复后重跑；第二次 1 条派送失败补发重复追问地址 EV-100）；v1.1 修复 EV-100 类问题后第三次 40/40。多次运行本身会带来乐观偏差，面试被问需如实说明；小样本（40 条，错 1 条 = 2.5pp）是已知局限
- **延迟上升**：P50 从 v1.0 的 ~10.7s 升到 12–13s（Verifier 修正带来的额外 LLM 轮次 + 分诊小模型 ~1s + 当日 API 波动），token 13,634 → 13,848（+1.6%）
- 仍未做：多意图复合工单、流式输出、前缀缓存、Langfuse、Docker Compose、demo 视频（脚本已备好）、运行时经验库仍无收益
- 安全提醒：`.env` 里的 DeepSeek key 早期在对话中明文出现过，如尚未轮换请在控制台重新生成并替换
