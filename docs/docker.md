# Docker Compose 启动说明

> 已在 Windows 11 + Docker Desktop 29.10.2（Linux 引擎 / Docker VMM，Compose v5.8.1）实测：`docker compose up --build -d` 构建成功，`api` 健康检查通过，`ui`（8501）可访问，容器内 `ui → api` 内网连通，`POST /api/chat` 返回 200。无 Docker 时用 README 的「快速开始」本地流程即可。

## 一键启动什么

`docker-compose.yml` 定义两个服务，共用同一镜像：

| 服务 | 容器内命令 | 宿主机端口 | 作用 |
|---|---|---|---|
| `api` | `uvicorn as_agent.api.app:app --host 0.0.0.0 --port 8000` | 8000 | FastAPI 后端（Swagger: http://127.0.0.1:8000/docs） |
| `ui` | `streamlit run app/streamlit_app.py` | 8501 | Streamlit 演示界面（默认通过 `AS_AGENT_API_URL=http://api:8000` 走 HTTP） |

- `ui` 等 `api` 健康检查通过（`/api/health`）后启动，避免两个容器同时初始化数据库
- 共享宿主机目录：`./data`（SQLite 数据库）与 `./traces`（trace 落盘）
- 首次启动（`data/after_sales.db` 不存在）entrypoint 会自动 `seed_data.py`；若 `.env` 配了 `EMBEDDING_API_KEY` 会自动 `build_embeddings.py`（已存在向量则跳过）；没有 key 时跳过并回退 BM25 检索
- `.env` 通过 `env_file` 注入容器，不会打进镜像（`.dockerignore` 已排除 `.env`）

## 前置：安装 Docker Desktop（Windows）

1. 下载 Docker Desktop for Windows：https://www.docker.com/products/docker-desktop/
2. 安装时可选 **Per-user installation (Recommended)** + **Docker VMM**（无需 WSL2/管理员权限）；若选 WSL 2 后端则需先 `wsl --install` 并重启
3. 安装后打开 Docker Desktop，等左下角状态变为 **Engine running**
4. 在 PowerShell 验证：

```powershell
docker --version
docker compose version
```

### 国内网络：Docker Hub 拉不到基础镜像时

若 `docker compose up --build` 报 `dialing registry-1.docker.io:443 ... timeout`，在 `C:\Users\<用户名>\.docker\daemon.json` 增加镜像加速并重启 Docker Desktop：

```json
{
  "registry-mirrors": [
    "https://docker.1ms.run",
    "https://docker.m.daocloud.io",
    "https://dockerproxy.net"
  ]
}
```

`docker info` 的 `Registry Mirrors` 出现上述地址即生效；`Dockerfile` 的 pip 源默认使用清华镜像（可用 `--build-arg PIP_INDEX_URL=https://pypi.org/simple` 覆盖）。

## 启动步骤

在项目根目录（`d:\AI大模型\电商agent`）：

```powershell
# 1. 准备 .env（若已有可跳过；Docker 容器内不能用 127.0.0.1 访问宿主机服务，这里只放 API key 与第三方地址）
copy .env.example .env
#    编辑 .env 填入 LLM_API_KEY、EMBEDDING_API_KEY（以及可选 SMALL_LLM_*）
#    注意：DATABASE_URL 保持 sqlite:///data/after_sales.db 即可

# 2. 构建并启动（首次会拉取 python:3.11-slim 并安装依赖，约 3–8 分钟）
docker compose up --build -d

# 3. 查看状态与日志
docker compose ps
docker compose logs -f api
```

启动后访问：

- Streamlit 演示：http://localhost:8501
- FastAPI 文档：http://localhost:8000/docs
- 健康检查：http://localhost:8000/api/health

> 说明：`ui` 容器里 Streamlit 侧栏默认已填 `http://api:8000`（compose 内网地址，由 Streamlit 服务端调用 API，不需要浏览器能解析 `api` 这个主机名）。如果清空该输入框，则变成**本地直连**模式，容器内直接操作 `data/demo.db`，同样可用。

## 常用操作

```powershell
# 停止（保留数据）
docker compose down

# 重启
docker compose restart

# 重新构建（改了依赖/Dockerfile 后）
docker compose up --build -d

# 查看 API 日志
docker compose logs -f api

# 重置演示数据：停掉后删除 data/demo.db 再启动，或用界面侧栏「重置演示数据库」
docker compose down
del data\demo.db
docker compose up -d

# 完全清理（包含数据卷；注意 data/ 里是宿主机目录，需手动删）
docker compose down --rmi local
```

## 可选：不用 Compose，单独跑镜像

```powershell
docker build -t ecommerce-after-sales-agent:local .
docker run --rm -p 8000:8000 --env-file .env -v "${PWD}/data:/app/data" ecommerce-after-sales-agent:local
```

## 常见问题排查

| 现象 | 原因与处理 |
|---|---|
| `docker: command not found` | Docker Desktop 没装或没启动；确认托盘图标 Engine running，重开终端 |
| `dialing registry-1.docker.io ... timeout` | Docker Hub 被墙/超时；配置上面的 `registry-mirrors` 后重启 Docker Desktop |
| `/api/chat` 返回 502 且日志 `no such table: memory_items` | 挂载的旧版 `data/after_sales.db` 缺新表；入口与 API 首次初始化已自动 `init_db()` 补表，重建镜像并重启即可 |
| `env file .env not found` | 根目录缺 `.env`；`copy .env.example .env` 并填好 key |
| 首次启动很久 | 拉镜像 + pip 安装依赖正常需要几分钟；`docker compose logs -f api` 看进度 |
| API 日志 `/api/health` 一直 unhealthy | 看 `docker compose logs api`；常见是 `.env` 格式错误（key 含空格/引号）或 8000 端口被占用 |
| 回答没有引用/检索异常 | `EMBEDDING_API_KEY` 未配置或 `build_embeddings.py` 失败，此时自动回退 BM25-only；可 `docker compose exec api python scripts/build_embeddings.py` 后重启 |
| 宿主机 8501/8000 端口被占用 | 改 `docker-compose.yml` 的 `ports` 左侧端口，如 `"18501:8501"` |
| Windows 下 `entrypoint.sh` 报 `\r` 错误 | 确认 `.gitattributes` 生效且文件为 LF；仓库已配置 `*.sh text eol=lf`，重新 `git checkout -- docker/entrypoint.sh` |
| 修改代码后容器没变化 | 镜像里是构建时拷贝的代码；重新 `docker compose up --build -d`（当前未挂载源码目录） |
