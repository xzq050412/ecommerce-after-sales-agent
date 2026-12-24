# 部署成公网网址（Streamlit Community Cloud）

目标：让别人直接打开一个 `https://xxx.streamlit.app` 链接就能体验 Demo，不需要安装任何东西。

- 部署的是 Streamlit 页面（**本地直连模式**，不需要单独跑 FastAPI；FastAPI 留给本地/Docker 的前后端分离演示）
- 免费方案，仓库公开即可；首次打开/闲置后唤醒需要几十秒（Cloud 会休眠 + 首次自动建库/向量）
- 代码已适配云端：[app/streamlit_app.py](../app/streamlit_app.py) 会自动读取 Streamlit Secrets 并转成环境变量；`data/after_sales.db` 不存在时自动生成仿真数据，配了 `EMBEDDING_API_KEY` 还会自动建向量索引；根目录 `requirements.txt` 让 Cloud 安装依赖

## 部署步骤（约 5–10 分钟）

1. **确认代码已推到 GitHub 公开仓库**
   - 仓库：`https://github.com/xzq050412/ecommerce-after-sales-agent`（Public）
   - 根目录有 `requirements.txt`，入口文件为 `app/streamlit_app.py`

2. **打开 Streamlit Community Cloud 并登录**
   - https://share.streamlit.io
   - 用 GitHub 账号登录并授权访问该仓库

3. **New app**
   - Repository：`xzq050412/ecommerce-after-sales-agent`
   - Branch：`main`
   - Main file path：`app/streamlit_app.py`
   - （可选）在 Advanced settings 里把 Python 版本选为 **3.11**

4. **配置 Secrets（Advanced settings → Secrets，TOML 格式）**

   ```toml
   LLM_API_KEY = "sk-你的DeepSeekKey"
   LLM_BASE_URL = "https://api.deepseek.com/v1"
   LLM_MODEL = "deepseek-chat"

   SMALL_LLM_BASE_URL = "https://api.siliconflow.cn/v1"
   SMALL_LLM_API_KEY = "sk-你的SiliconFlowKey"
   SMALL_LLM_MODEL = "deepseek-ai/DeepSeek-V4.1-Flash"

   EMBEDDING_API_KEY = "sk-你的SiliconFlowKey"
   EMBEDDING_BASE_URL = "https://api.siliconflow.cn/v1"
   EMBEDDING_MODEL = "BAAI/bge-m3"
   RERANK_MODEL = "BAAI/bge-reranker-v2-m3"

   # 强烈建议设置：公网地址访问口令，防止别人刷你的 API 额度
   APP_ACCESS_CODE = "设一个只有你知道的口令"
   ```

   > 说明：`EMBEDDING_API_KEY` 与 `SMALL_LLM_API_KEY` 可以共用同一个 SiliconFlow key；不填 `EMBEDDING_API_KEY` 也能跑（检索自动回退 BM25 + rerank，但引用/召回的完整度会下降）。

5. **Deploy**：等待构建完成（首次安装依赖约 2–5 分钟），拿到形如 `https://<name>.streamlit.app` 的网址。

6. **第一次打开**：会看到“首次启动：生成仿真数据 / 构建政策向量索引”，大约 10–30 秒；之后就能像本地 Demo 一样点快捷场景、看右侧 Trace。

## 要把链接分享给别人时

- 把网址 + `APP_ACCESS_CODE` 口令一起发给对方（口头/私信，不要写进公网 README）
- 不设 `APP_ACCESS_CODE` 时任何拿到链接的人都能对话并消耗你的 DeepSeek/SiliconFlow 额度；建议在 DeepSeek/SiliconFlow 控制台设置用量上限
- 同一时间多人访问可能互相同步 `data/demo.db` 的演示状态（单人演示更合适）；需要隔离可让每个人在侧栏换用户 ID，或本地/Docker 演示

## 已知限制（如实说明）

- **国内访问速度**：`*.streamlit.app` 在国内可能偏慢或不稳定；如果主要给国内面试官看，更稳的是国内云服务器（如阿里云/腾讯云轻量应用服务器，40–100 元/月）用本项目 `Dockerfile + docker-compose.yml` 部署，配 Nginx 反向代理和域名/HTTPS；链接写进简历前先自测
- **休眠**：闲置一段时间后休眠，再次访问需要几十秒唤醒
- **数据与记忆是临时的**：Cloud 磁盘在重启/重新部署后会重置，每次冷启动重新 seed；不适合存真实数据
- **无登录体系**：除可选的统一访问口令外，没有用户注册/权限；本地 SQLite 也不适合高并发
- **功能差异**：Cloud 部署只提供 Streamlit 直连模式；FastAPI 前后端分离、Docker Compose 在本地演示

## 其它可选平台

| 平台 | 特点 |
|---|---|
| Streamlit Community Cloud | 最省事、免费、HTTPS；国内访问一般；适合快速获得公网链接 |
| Hugging Face Spaces | 免费 CPU 容器，可改 Docker 命令起 Streamlit（端口 7860）；国内访问受限 |
| 阿里云/腾讯云轻量服务器 | 需付费但国内访问稳定，可跑 Docker Compose（api + ui）+ 域名；适合放进简历长期展示 |
