# 云端托管执行 — 部署与使用

> 对应规格书 `docs/local/CLOUD_EXECUTION_DECISIONS.local.md`。本地 keeper 只是客户端；控制面（PostgreSQL + RabbitMQ + FastAPI + Celery）必须部署在云端，代码与产物全部通过 Git Remote 交换。

## 1. 组成

| 组件 | 位置 | 作用 |
| :--- | :--- | :--- |
| 本地 keeper | `keeper/web/cloud_routes.py`、`web/src/components/cloud/` | 设置、前置检查、派发、轮询、本地验收 |
| 控制面 API | `keeper/cloud/api.py` | 鉴权、任务签收、状态 / 日志查询、重试、取消 |
| Worker | `keeper/cloud/worker_tasks.py` | 执行任务、心跳、超时、取消、日志脱敏、Git 收尾 |
| 沙箱 | `keeper/cloud/runners/` | `LocalDirRunner`（联调）/ `DockerRunner`（生产） |
| 队列 | RabbitMQ + Celery Beat | 任务队列、僵尸任务巡检 |
| 存储 | PostgreSQL | `cloud_tasks` / `cloud_task_attempts` / `cloud_task_logs` |

## 2. 部署控制面

前置：Docker Engine + Compose v2；一个可被云端访问的 Git remote；建议用反向代理提供 HTTPS。

```bash
cd deploy/cloud

export KEEPER_CLOUD_TOKEN="$(openssl rand -hex 32)"
export KEEPER_CLOUD_DB_PASSWORD="change-me-db"
export KEEPER_CLOUD_RABBITMQ_PASSWORD="change-me-mq"
export KEEPER_CLOUD_WORKSPACE_DIR="/srv/keeper-cloud/workspaces"

docker compose up -d --build
docker compose ps
curl http://127.0.0.1:8000/healthz   # {"ok": true}
```

受限网络（无法直连 pypi.org）时，用镜像源构建：

```bash
docker compose build \
  --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
docker compose up -d
```

Compose 会启动：

- `postgres:16`
- `rabbitmq:3`
- `cloud-api`（`uvicorn keeper.cloud.api:create_app --factory`）
- `llm-proxy`（`uvicorn keeper.cloud.llm_proxy:create_app --factory`，持有真实模型 Key，只转发模型接口）
- `egress-proxy`（`python -m keeper.cloud.egress_proxy`，按域名白名单放行任务容器的 HTTPS/HTTP 出口）
- `celery-worker`（同时是任务容器镜像 `keeper-cloud-worker:latest`）
- `celery-beat`（每 30s 调度一次僵尸任务巡检）

任务容器只加入内部网络 `keeper-task-net`（`internal: true`）：没有直连外网的路，只能访问同网络的 `llm-proxy` 和 `egress-proxy`；`llm-proxy` / `egress-proxy` 同时接默认网络访问外部。Worker 与任务容器都不再拿真实的 `KEEPER_API_KEY`。

> **工作区路径**：`KEEPER_CLOUD_WORKSPACE_DIR` 在宿主机与 Worker 容器内必须是**同一个绝对路径**。Worker 通过宿主 `docker.sock` 启动任务容器，并按这个宿主机路径做 bind mount。

### 2.1 从 keeper 界面一键部署（推荐）

不用手工敲上面的命令：本地 keeper 的 **设置 → 可用能力 → 云端执行** 里展开「部署到我的云服务器」，填：

- 服务器地址（公网 IP）、SSH 端口（默认 22）、SSH 用户名（默认 `ubuntu`）
- SSH 私钥文件（云控制台下载的 `.pem`；留空则使用本机默认 SSH 密钥）
- 高级（可选）：云端 API 端口（默认 80）、代码仓库地址、代码分支、PyPI 镜像源

点「开始部署」后，本地 keeper 通过 SSH 在自己的服务器上自动完成：必要时安装 git / Docker（需要服务器支持免密 sudo）、拉取代码到 `/opt/keeper-cloud`（保留已有的 `deploy/cloud/.env`，不会覆盖数据库数据）、首次部署生成 Token 和服务密码、构建镜像并 `docker compose up -d`、探测 `/healthz` 并用 Token 鉴权。成功后云端地址和 Token 会自动写入本地 keeper 设置，页面只显示进度日志，不显示 Token。若提示健康检查失败，请确认云厂商安全组已放行云端 API 端口。

## 3. 配置项

| 环境变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `KEEPER_CLOUD_DATABASE_URL` | `postgresql+psycopg://keeper:keeper@localhost:5432/keeper` | SQLAlchemy URL |
| `KEEPER_CLOUD_BROKER_URL` | `amqp://keeper:keeper@localhost:5672//` | RabbitMQ |
| `KEEPER_CLOUD_TOKEN` | 空 | 控制面 Bearer Token；为空时拒绝所有鉴权请求 |
| `KEEPER_CLOUD_TASK_TIMEOUT` | `1800` | 单任务总时长（clone + Agent + push） |
| `KEEPER_CLOUD_HEARTBEAT_TIMEOUT` | `60` | 心跳超时，超过即由巡检标记 `WORKER_LOST` |
| `KEEPER_CLOUD_REAP_INTERVAL` | `30` | Beat 巡检间隔 |
| `KEEPER_CLOUD_VERIFY_COMMANDS` | 空（关闭） | 验收 Hook 命令列表：JSON 字符串数组（推荐，如 `'["python -m pytest -q","npm run build"]'`）或按行分隔；每条命令按 POSIX 规则切分 argv，不经过 shell，在任务容器工作区里依次执行 |
| `KEEPER_CLOUD_VERIFY_MAX_RETRIES` | `2` | 验收失败后把失败输出回传 Agent 自修的最大轮数；`0` = 失败直接挂起转人工 |
| `KEEPER_CLOUD_VERIFY_TIMEOUT` | `300` | 单条验收命令超时秒数 |
| `KEEPER_CLOUD_WORKSPACE_ROOT` | `/tmp/keeper-cloud` | 任务工作区根目录（生产用同路径 bind mount） |
| `KEEPER_CLOUD_TASK_IMAGE` | `keeper-cloud-worker:latest` | 每个任务使用的镜像 |
| `KEEPER_CLOUD_DOCKER_NETWORK` | `bridge` | `docker run --network` 的值；compose 默认设为 `keeper-task-net`。生产建议用 `--internal` 网络 + 出口代理，或 `none` 完全断网 |
| `KEEPER_CLOUD_LLM_PROXY_URL` | 空（compose 默认 `http://llm-proxy:8787`） | 设置后任务容器只拿到这个地址和假 Key；真 Key 留在 `llm-proxy` |
| `KEEPER_CLOUD_EGRESS_PROXY_URL` | 空（compose 默认 `http://egress-proxy:8888`） | 设置后任务容器注入 `HTTP_PROXY` / `HTTPS_PROXY`，且要求 Docker 网络是 internal，否则拒绝启动任务 |
| `KEEPER_CLOUD_EGRESS_ALLOWED_HOSTS` | 空 = 全部拒绝 | `egress-proxy` 的域名白名单，逗号分隔，支持 `*.example.com`；裸 IP 需要显式写入才放行 |
| `KEEPER_CLOUD_EGRESS_ALLOWED_PORTS` | `80,443` | `egress-proxy` 允许的目标端口 |
| `KEEPER_CLOUD_DOCKER_USER` | `1000:1000` | 任务容器运行的普通账号；空 = 跟 Worker 同 UID。默认值下 Worker 会把每个任务的工作区改属主给该 UID |
| `KEEPER_CLOUD_DOCKER_READ_ONLY` | `true` | 只读根文件系统 + `/tmp` tmpfs |
| `KEEPER_CLOUD_DOCKER_MEMORY` | `4g` | `--memory` / `--memory-swap` |
| `KEEPER_CLOUD_DOCKER_CPUS` | `2` | `--cpus` |
| `KEEPER_CLOUD_DOCKER_PIDS_LIMIT` | `512` | `--pids-limit` |
| `KEEPER_CLOUD_DOCKER_BIN` | `docker` | Worker 内 Docker CLI 路径 |
| `KEEPER_CLOUD_MULTI_USER` | `false` | 开启后分支为 `<user>/keeper/<slug>-<id6>` |
| `KEEPER_CLOUD_WORKER_CONCURRENCY` | `2` | Celery Worker 并发数 |
| `KEEPER_CLOUD_API_PORT` | `8000` | 控制面在宿主机的映射端口；只放行 80 时可设为 `80` |

### 3.1 Worker 的模型配置与密钥隔离

任务 Agent 在 Worker（Docker 模式则在任务容器）里运行，需要模型 Provider 配置。现在有**两层来源**：

1. **云端模型配置（推荐，运行时改）**：保存在控制面数据库 `cloud_model_config`，在本地 keeper「设置 → 可用能力 → 云端执行 → 云端模型配置」里修改（见 §4）。保存后即生效：Worker 在每个新任务开始时读取配置；`llm-proxy` 每次请求读取配置（5 秒短缓存）。**不用重启容器、不用 SSH**。不是每个任务/项目单独配置，整套云端共用一份。
2. **环境变量（初始值 / 回落）**：数据库里某字段为空时回落到下面的环境变量，所以已有部署不保存也能继续跑。

```bash
export KEEPER_PROVIDER=anthropic
export KEEPER_BASE_URL=https://opencode.ai/inference/go/anthropic
export KEEPER_API_KEY=oc_sk_...
export KEEPER_MODEL=deepseek-v4.1-flash
export KEEPER_MAX_TOKENS=8192
export KEEPER_MAX_STEPS=30
export KEEPER_CONTEXT_WINDOW=65536
export KEEPER_REASONING_EFFORT=off   # off / low / medium / high
```

`KEEPER_REASONING_EFFORT`（思考强度）在各协议上的映射：`openai` 传 `reasoning_effort`；`openai-responses` 传 `reasoning.effort`；`anthropic` 启用扩展思考 `thinking.budget_tokens`（low 2048 / medium 8192 / high 16384，且不超过 `max_tokens - 1024`）；`gemini` 传 `thinking_config.thinking_budget`（low 1024 / medium 4096 / high 16384）。`off` 不发送任何推理参数。

`KEEPER_BASE_URL` / `KEEPER_API_KEY` 只传给 `llm-proxy`（以及控制面用于配置展示和「测试模型调用」）；Worker 拿到 `KEEPER_CLOUD_LLM_PROXY_URL` 后，启动任务容器时只注入代理地址和占位 Key（`keeper-proxy-placeholder`），不会把真 Key 放进容器。代理会删掉客户端带来的鉴权头，按 `KEEPER_PROVIDER` 换成真实鉴权后再转发，并且只允许模型接口路径。需要自定义鉴权头时设 `KEEPER_CLOUD_LLM_PROXY_AUTH_HEADER` / `KEEPER_CLOUD_LLM_PROXY_AUTH_SCHEME`；允许的路径前缀可用 `KEEPER_CLOUD_LLM_PROXY_ALLOWED_PATHS` 覆盖。

也可写进 `deploy/cloud/.env` 后 `docker compose up -d`。已验证的 OpenAI 兼容 / Anthropic 兼容端点均可按 `KEEPER_PROVIDER` 切换。

> 在界面保存的 `KEEPER_API_KEY` 存在云端控制面数据库里（与 `cloud_tasks.repo_url` 同级敏感，靠限制数据库访问保护）；接口永不返回明文，只返回 `api_key_set` 和末 4 位提示。任务 Agent 仍只通过 `llm-proxy` 拿 Key。

### 3.2 验收 Hook（确定性提交门禁）

配置 `KEEPER_CLOUD_VERIFY_COMMANDS` 后，Worker 在 Agent 改完工作区、**commit/push 之前**，在同一个任务容器里依次执行这些验收命令（单测 / Build / Lint）：

1. 全部退出码 `0`：日志记 `verification passed (N command(s))`，照常 commit/push。
2. 首个失败即停：截取干净的失败输出（优先 `stderr`，去掉 ANSI 控制符，保留尾部最多 4000 字符），写进任务日志，并生成自修提示（含原始任务、验收标准、失败命令 / 退出码 / 失败输出）重新调用 Agent。
3. 每次自修后重跑全部验收命令；连续失败超过 `KEEPER_CLOUD_VERIFY_MAX_RETRIES` 轮后任务以 `failed` + `error_code=VERIFICATION_FAILED` 收尾（不推送分支），即**熔断转人工**——不会无限烧 Token，用户可在本地重新派发或在原任务上重试。

演示脚本（真实 Git + SQLite + Worker 状态机，假 Agent 故意写错再自修）：

```bash
python scripts/demo_verification_hook.py
```

### 3.3 容器网络与出口

`DockerRunner` 把 `KEEPER_CLOUD_DOCKER_NETWORK` 原样传给 `docker run --network`。Compose 默认创建内部网络 `keeper-task-net`（`internal: true`）并把任务容器放进去：

- 任务容器没有默认路由，不能直连外网；
- 模型请求走 `llm-proxy`（任务容器设置 `NO_PROXY=llm-proxy,...`）；
- Git 等 HTTPS/HTTP 请求通过 `HTTP_PROXY` / `HTTPS_PROXY` 走 `egress-proxy`，只放行 `KEEPER_CLOUD_EGRESS_ALLOWED_HOSTS` 里的域名和允许端口；
- `egress-proxy` 默认拒绝全部（白名单为空时任何外连都 403）；需要拉私有仓库时把对应域名写进 `.env` 的 `KEEPER_CLOUD_EGRESS_ALLOWED_HOSTS`，例如 `github.com,gitlab.com`；
- `git://` 和 SSH 不走 HTTP 代理，收紧网络后不可用；仓库地址使用 HTTPS deploy token。

设置了 `KEEPER_CLOUD_EGRESS_PROXY_URL` 后，Worker 启动任务容器前会检查目标 Docker 网络确实是 internal；不是的话任务直接失败，不会退回能直连外网的 bridge。

### 3.3 容器加固与资源上限

`DockerRunner` 默认给每个任务容器加上：

- `--cap-drop ALL` + `--security-opt no-new-privileges`；
- `--user 1000:1000`（普通账号；`KEEPER_CLOUD_DOCKER_USER` 可覆盖，空值才跟 Worker 同 UID）；
- `--read-only` 根文件系统 + `--tmpfs /tmp:rw,nosuid,noexec,size=1g`；
- `--memory` / `--memory-swap`、`--cpus`、`--pids-limit`。

只读根文件系统下，Agent 的 `HOME`、`XDG_CACHE_HOME` 被指到 `/workspace/keeper-home`；需要 `pip install` 写 site-packages 的任务应改用 `--user` 安装，或把 `KEEPER_CLOUD_DOCKER_READ_ONLY` 设为 `false`。

工作区目录必须对容器 UID 可写；默认 `1000:1000`，Worker 启动任务前会把任务工作区和 `keeper-home` 改成该 UID 所有。Worker 若以普通账号运行且无法改属主，工作区必须本来就可由该账号写入。

这些参数不是 user namespace。开 userns-remap 是 Docker daemon 级配置，会改变 bind mount 里的文件属主，需要额外处理工作区权限；它是可选的加固项，不是这里的一行开关。

## 4. 本地 keeper 配置

### 4.1 连接控制面

1. 启动本地 keeper Web 服务。
2. 打开 **设置 → 可用能力 → 云端执行**。
3. 填写控制面地址（如 `https://cloud.example.com`）和 `KEEPER_CLOUD_TOKEN`，保存。
4. 点「测试连接」：地址可达且 Token 有效才算通过。

Token 只保存在本机 `~/.keeper/cloud.json`（POSIX 下 0600），接口只返回 `token_set`，不会把明文回传给页面。

### 4.2 云端模型配置

在同一页面的「云端模型配置」里填写（保存到云端控制面，所有云端任务共用）：

| 字段 | 说明 |
| :--- | :--- |
| 服务商协议 | `openai` / `openai-responses` / `anthropic` / `gemini` |
| 上游地址 | 模型服务地址（如 `https://opencode.ai/inference/go/anthropic`） |
| 服务商 API Key | 只写不读；已保存时占位符显示末 4 位，留空表示不修改 |
| 模型 | 模型名（如 `deepseek-v4.1-flash`） |
| 思考强度 | `off` / `low` / `medium` / `high` |
| 高级 | 单次输出上限（`max_tokens`）、最大步数（`max_steps`）、上下文窗口（`context_window`） |

保存后新任务立即使用新配置，**不需要重启任何容器**；点「测试模型调用」会用已保存的配置发一条最小请求，用来验证地址、Key 和模型名。

对应的控制面接口（`KEEPER_CLOUD_TOKEN` 鉴权）：`GET /api/v1/config`、`PUT /api/v1/config`、`POST /api/v1/config/test`；本地 keeper 代理为 `/api/v2/cloud/model-config` 与 `/api/v2/cloud/model-config/test`。

## 5. 使用流程

1. 在项目聊天输入框把执行环境切到 **云端**。
2. 输入任务描述并发送。keeper 先做本地 Git 前置检查：
   - 非 Git 仓库 / 无 remote / 无提交 / detached HEAD → 阻断派发；
   - 有未提交改动 → 黄色提醒「不会同步到云端」，用户仍可确认。
3. 在摘要确认卡里检查/修改标题与验收标准，点「确认派发到云端」。
4. 任务卡出现在聊天内：排队 → 准备 → 运行 → 推送 → 完成/失败/取消。
5. 任务结束后可：
   - 查看增量日志 / Diff；
   - 在本地检出分支；
   - 快进合并到基准分支；
   - 失败/完成/取消后重试（可附补充说明）。
6. 本地关机不影响云端执行；重新打开 keeper 后任务卡会从本地存储恢复并继续轮询。

## 6. 私有仓库凭据

`DockerRunner` 在任务容器内执行 `git clone <repo_url>`。当前没有向容器注入 SSH key 的机制，私有仓库请使用 HTTPS deploy token：

```text
https://<deploy-user>:<token>@github.com/acme/app.git
```

- 本地前置检查和任务响应会把 `user:token@` 显示为 `***@`；
- 完整 URL 会存入云端 `cloud_tasks.repo_url`，但 Worker 克隆时会把凭据从 URL 拆出来，只在 clone/push 那一次命令里临时注入鉴权头，不写进容器内的 `.git/config`；
- Worker 日志与错误信息会脱敏，但**数据库中的 repo_url 仍是明文**，请限制数据库访问。

SSH 形式（`git@github.com:...`）需要自行把只读 key 烘进任务镜像或提供凭据助手，当前未内置。

## 7. 运维

### 7.1 数据库备份

`deploy/cloud/backup.sh` 每天用 `pg_dump` 备份 PostgreSQL，默认保留 14 天：

```bash
sudo install -m 700 deploy/cloud/backup.sh /opt/keeper-cloud/backup.sh
sudo tee /etc/cron.d/keeper-cloud-backup >/dev/null <<'EOF'
0 3 * * * root /opt/keeper-cloud/backup.sh >> /var/log/keeper-cloud-backup.log 2>&1
EOF
sudo /opt/keeper-cloud/backup.sh
```

可用 `KEEPER_CLOUD_BACKUP_DIR` / `KEEPER_CLOUD_BACKUP_RETENTION_DAYS` 覆盖目录与保留天数。备份文件权限 600。

```bash
# 日志
docker compose logs -f cloud-api celery-worker celery-beat

# 扩容执行面（Beat 仍只跑一个）
docker compose up -d --scale celery-worker=3

# 查看任务
docker compose exec postgres psql -U keeper -d keeper \
  -c "select id,status,current_attempt,error_code from cloud_tasks order by created_at desc limit 10;"
```

- **僵尸任务**：Worker 心跳超过 `KEEPER_CLOUD_HEARTBEAT_TIMEOUT` 后，Beat 调度的巡检会把任务和 attempt 标记为 `failed / WORKER_LOST`，并尽力删除 Docker 残留容器与确定性工作区目录。
- **取消**：控制面先落 `cancelled`，再 revoke Celery 消息；运行中的 Worker 通过数据库状态协作式终止 Agent 并清理，不硬杀进程。
- **重试**：终态任务可重试，`current_attempt + 1`，复用目标分支并 `--force` 推送。

## 8. 安全边界

- 控制面 Token 是唯一鉴权；生产必须放在 HTTPS 反向代理之后，不要直接暴露 8000 端口。
- 任务 Agent 在容器内以 `full-access` 运行，但只能看到挂载的 `/workspace` 与容器文件系统；不要给任务容器挂载宿主敏感目录。
- 模型 API Key 只在 `llm-proxy` 服务里；任务容器只有代理地址和占位 Key。Git 凭据不落容器内 `.git/config`，只在 clone/push 命令执行时临时注入。
- 任务容器在内部网络 `keeper-task-net` 里，没有直接出网的路；只能通过域名白名单的 `egress-proxy` 访问外部。
- Worker 容器挂载了宿主 `docker.sock`，等价于宿主 Docker 控制权；请把它当成高权限组件，限制登录与网络暴露。
- 本地代码不会上传到云端；云端只接收任务元数据，产物通过 Git Remote 推送。

## 9. 常见问题

| 现象 | 排查 |
| :--- | :--- |
| `CLOUD_NOT_CONFIGURED` | 设置页未保存地址，或地址被清空 |
| `UNAUTHORIZED` | Token 与控制面 `KEEPER_CLOUD_TOKEN` 不一致 |
| `BROKER_UNAVAILABLE` | RabbitMQ 未启动 / 连接串错误；任务已标记 failed，可重试 |
| `GIT_CLONE_FAILED` | 仓库地址、分支或凭据错误；看任务日志里的 git 输出 |
| `GIT_PUSH_FAILED` | 远端保护分支 / 权限不足 / 网络 |
| `GIT_CLONE_FAILED` 且提示 `dubious ownership` | 自建 `file://` 裸仓库时，仓库属主必须与容器内用户一致；或在 Worker 内执行 `git config --global --add safe.directory <repo>` |
| 公网访问超时 | 云厂商安全组需放行 8000（或 443）；`ufw` 不是唯一的防火墙 |
| Provider 域名不可达（DNS 污染 / 连接重置） | 换一个云服务器可达的 Provider 端点，或给服务器配置可达代理；hosts 改 IP 不一定有效 |
| `WORKER_LOST` | Worker 崩溃或心跳中断；检查 `docker compose ps` 与 Worker 日志 |
| 任务一直排队 | Worker 未启动或未消费 `keeper-cloud` 队列 |
| 无残留容器但工作区还在 | `local_dir` 已不再开放给任务请求（只允许 `worker_type=docker`）；Worker 只用 DockerRunner |
