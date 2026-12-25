# 路线图与提交规范（Roadmap & Conventions）

## 1. 里程碑（solo 约 4 周全职 / 6 周业余）

### Week 1：地基 + 基线

- [x] 范围文档与业务规则表（见 `docs/scope.md`，v0.3 含口径声明）
- [x] 数据生成脚本：商品、订单、用户、政策文档（含脏数据与边界）
- [x] 3 个 MCP Server（order / aftersale / kb）+ 审计表 + 幂等键 + 确定性规则引擎（退换货/金额/价保/物流异常）
- [x] 结构化 trace 落盘（JSONL：步骤、工具调用入参/出参、耗时、token），基线即开始记录
- [x] 评测集 v1（102 条，dev 71 / test 31）+ 评测 runner + 指标报告
- [x] naive 基线：单 Agent + 全量 prompt + 全部工具（dev 69/71 = 97.2%，held-out test 31/31 = 100%）
- **DoD**：一条命令跑完评测并产出报告；基线成功率 / token / 延迟有实测数字 ✅
- **结果**：基线在 v1 上接近饱和；后续模块收益改在 v2 扩展维度上衡量，详见 `docs/baseline_v0.1.md`；tag `v0.1-baseline`

### Week 2：核心 Agent + RAG + 自动纠错

- [x] 手写 ReAct 主循环（最大步数、token 预算、防重复调用；结构化输出由工具 schema 提供）
- [x] RAG：切块 → 混合检索（BM25+bge-m3）→ rerank → 强制引用 → 无依据拒答（v2 dev：引用 63.6% → 100%，成功率 92.9% → 96.5%）
- [x] 自动纠错：参数校验、错误分类重试、reflection、Verifier 复核（故障注入自恢复率 0% → 96.8%；Verifier 修复 2 例）
- [x] 运行时经验库：纠错成功案例沉淀（失败模式 → 修正动作），相似场景检索注入（已实现并验证命中/沉淀；当前评测下无可观测成功率增益，如实记录于 docs/correction_v0.3.md）
- [x] 规则引擎：退款/价保金额计算 + 幂等 + 用户确认（Week 1 已完成，含 logistics 退款与 delivery_failed 补发）
- [x] 评测集 v2：引用/拒答 +20 条；故障注入由 runner 参数控制；长会话/跨会话在 v3 补充；多意图复合工单在 v1.2 补齐（`evals/multi_intent_v1.jsonl`，6/6）
- [x] 每项完成跑评测记录增量（v2 dev：Baseline 92.9% → +RAG 100% / 引用 100% → +纠错 100% / 故障自恢复 96.8%；v2 test held-out 97.3%）
- **DoD**：含 RAG + 纠错版本相对基线有明显提升并有对比表 ✅（见 README 评测结果与 docs/correction_v0.3.md）；tag `v0.2-rag-correction`

### Week 3：Memory + 上下文优化 + Multi-Agent

- [x] Memory：用户画像、历史工单、冲突处理、遗忘、脱敏（跨会话记忆题 0/2 → 2/2；自动沉淀情景记忆 45 条）
- [x] 上下文预算管理器：工具结果压缩、历史裁剪、token 统计（压缩 96,282 字符；整体 token −6.5%，长会话 −25%）
- [x] Supervisor + 专家子 Agent（角色提示 + 工具子集隔离，复用 Verifier/重试/记忆/上下文优化）
- [x] 消融实验：Multi-Agent 组 100% / token −15% / 转人工率最低 4.4%，代价是多一次分诊调用 → 保留“Supervisor 路由 + 工具子集”方案
- **DoD**：每个模块有"加之前 / 加之后"实测数字 ✅（见 README 评测结果与 docs/week3_v0.4.md）；tag `v0.3-memory-context-multiagent`

### Week 4：RSI 闭环 + 打磨

- [x] 失败样本自动归类（`scripts/mine_failures.py`，11 类分类）；Langfuse 未接入——本机无 Docker，改用 JSONL trace + Streamlit trace 面板替代
- [x] FastAPI 接口（`/api/chat` 等，Pydantic + OpenAPI）+ Streamlit HTTP 模式；GitHub Actions CI；`confirmed_but_not_executed` Verifier 规则 + 回归探针 R-011（v1.1，见 `docs/changelog_v1.1.md`）
- [x] 3 轮改进迭代（rag-v2 边界/情绪转人工 → rag-v3 检索引用 + citation_missing → 回滚过宽规则 + 放宽预算），见 `docs/rsi_v0.5.md`
- [x] 小模型分流：Supervisor 分诊走 `small_chat()`（SiliconFlow `deepseek-ai/DeepSeek-V4.1-Flash`，未配置回退主模型）；前缀缓存、流式输出未实现（token 优化来自上下文压缩与工具子集隔离，14.5k → 13.6k/单）
- [x] 对抗测试：提示注入、越权多赔诱导、情绪激动、生鲜坚持无理由、超范围请求、拒答（v1–v3 + 回归探针）
- [x] 交付：Streamlit demo + trace 面板（`app/streamlit_app.py`）、README、各阶段评测报告与失败复盘（demo 视频未录，可 `streamlit run` 现场演示）
- **DoD**：本机无 Docker，未提供 docker compose；复现路径 = `seed_data.py` → `build_embeddings.py` → `pytest` → `streamlit run` / `run_eval.py`，全部写入 README 快速开始 ✅（最终 tag `v1.0.0`）
- **v1.2 补丁**（多意图复合工单）：Supervisor multi-v3 拆解 1–4 个子任务 → 不同订单专家 Worker 并行（同订单顺序）→ 合并答复；判分支持 composite 多动作；`evals/multi_intent_v1.jsonl` 6 条探针 6/6；见 `docs/changelog_v1.2.md`
- **v1.2.1 补丁**（LLM-as-judge 软评分）：三维度 1–5 分评委（忠实度/帮助性/语气与安全，不看规则判分结果），`run_eval.py --llm-judge` / `scripts/run_llm_judge.py` 离线打分；dev 4.87、test 4.81；30 条重跑一致性；详见 `docs/llm_judge.md`
- **Docker 化**：`Dockerfile` + `docker-compose.yml`（api + ui，首次启动自动 seed/向量/补建新表），`docs/docker.md`；已在 Windows Docker Desktop 实测构建运行通过（api 健康、ui 8501、内网连通、`/api/chat` 200）
- **公网部署准备**：`app/streamlit_app.py` 支持 Streamlit Secrets、首次启动自动 seed/建向量、可选 `APP_ACCESS_CODE` 访问口令；根目录 `requirements.txt`；步骤见 `docs/deploy_streamlit_cloud.md`（需用户自己的 Streamlit Cloud 账号完成最后一步）
- **分层长期记忆**：结构化层增加用户偏好规则抽取/覆盖（称呼/语气/物流）；新增 `memory_vectors` 向量层（bge-m3 对话片段语义召回，阈值 0.45、top 2、TTL 30 天、无 key 降级）；真实链路冒烟见 `docs/memory_hybrid.md`，单测 116 个

### 优先级（时间不够时从后往前砍）

评测 + 主循环 + RAG + 纠错 > Memory > MCP 完善 > 上下文优化 > Multi-Agent > RSI 迭代深度

## 2. 提交规范（Conventional Commits）

```
<type>(<scope>): <subject>
```

| type | 用途 |
|---|---|
| `feat` | 新功能（feat(agent): add reflection retry on tool failure） |
| `fix` | 修 bug |
| `docs` | 文档 |
| `test` | 测试 / 评测用例 |
| `refactor` | 重构 |
| `chore` | 构建、配置、依赖 |
| `eval` | 评测结果、消融数据 |

- 粒度：一个逻辑变更一个提交，描述写"做了什么 + 为什么"；避免 `update`、`fix bug` 这类无意义信息
- 节奏：工作日每天至少一次提交；每个里程碑打 tag（`v0.1-baseline`、`v0.2-rag` …）
- 分支：小步直接提交 `main`；较大功能（如 multi-agent 重构）用 `feat/xxx` 分支，自测后合并
- 不提交：`.env`、API key、本地数据库、生成的原始数据、`eval_results/` 里的大文件

## 3. 目录约定

```
src/as_agent/     业务代码
tests/            单元测试
data/             数据（生成脚本产物不入库，脚本入库）
scripts/          数据生成、评测入口等脚本
docs/             设计文档
eval_results/     评测输出（不入库，汇总写入 README）
```
