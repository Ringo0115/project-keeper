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
- `celery-worker`（同时是任务容器镜像 `keeper-cloud-worker:latest`）
- `celery-beat`（每 30s 调度一次僵尸任务巡检）

> **工作区路径**：`KEEPER_CLOUD_WORKSPACE_DIR` 在宿主机与 Worker 容器内必须是**同一个绝对路径**。Worker 通过宿主 `docker.sock` 启动任务容器，并按这个宿主机路径做 bind mount。

## 3. 配置项

| 环境变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `KEEPER_CLOUD_DATABASE_URL` | `postgresql+psycopg://keeper:keeper@localhost:5432/keeper` | SQLAlchemy URL |
| `KEEPER_CLOUD_BROKER_URL` | `amqp://keeper:keeper@localhost:5672//` | RabbitMQ |
| `KEEPER_CLOUD_TOKEN` | 空 | 控制面 Bearer Token；为空时拒绝所有鉴权请求 |
| `KEEPER_CLOUD_TASK_TIMEOUT` | `1800` | 单任务总时长（clone + Agent + push） |
| `KEEPER_CLOUD_HEARTBEAT_TIMEOUT` | `60` | 心跳超时，超过即由巡检标记 `WORKER_LOST` |
| `KEEPER_CLOUD_REAP_INTERVAL` | `30` | Beat 巡检间隔 |
| `KEEPER_CLOUD_WORKSPACE_ROOT` | `/tmp/keeper-cloud` | 任务工作区根目录（生产用同路径 bind mount） |
| `KEEPER_CLOUD_TASK_IMAGE` | `keeper-cloud-worker:latest` | 每个任务使用的镜像 |
| `KEEPER_CLOUD_DOCKER_NETWORK` | `bridge` | `docker run --network` 的值。生产建议用 `--internal` 网络 + 出口代理，或 `none` 完全断网 |
| `KEEPER_CLOUD_DOCKER_BIN` | `docker` | Worker 内 Docker CLI 路径 |
| `KEEPER_CLOUD_MULTI_USER` | `false` | 开启后分支为 `<user>/keeper/<slug>-<id6>` |
| `KEEPER_CLOUD_WORKER_CONCURRENCY` | `2` | Celery Worker 并发数 |
| `KEEPER_CLOUD_API_PORT` | `8000` | 控制面在宿主机的映射端口；只放行 80 时可设为 `80` |

### 3.1 Worker 的模型配置

任务 Agent 在 Worker（Docker 模式则在任务容器）里运行，需要模型 Provider 配置。Compose 从宿主环境读取以下变量并传给 Worker；Worker 再把白名单转发进任务容器（不会转发控制面 Token / DB / Broker 凭据）：

```bash
export KEEPER_PROVIDER=anthropic
export KEEPER_BASE_URL=https://opencode.ai/inference/go/anthropic
export KEEPER_API_KEY=oc_sk_...
export KEEPER_MODEL=deepseek-v4.1-flash
export KEEPER_MAX_TOKENS=8192
export KEEPER_MAX_STEPS=30
export KEEPER_CONTEXT_WINDOW=65536
```

也可写进 `deploy/cloud/.env` 后 `docker compose up -d`。已验证的 OpenAI 兼容 / Anthropic 兼容端点均可按 `KEEPER_PROVIDER` 切换。

### 3.2 容器网络与出口

`DockerRunner` 把 `KEEPER_CLOUD_DOCKER_NETWORK` 原样传给 `docker run --network`：

- `bridge`（默认）：保持原行为，容器可直连外网，只适合内网或联调。
- `none`：完全断网；clone 和模型调用都会失败，只适合仓库与产物由外部预置的任务。
- 生产推荐：创建 `--internal` 网络，让出口代理同时接入该网络和外部网络，任务容器只加入 internal 网络：

```bash
docker network create --internal keeper-egress
# proxy 容器同时 join keeper-egress 与外部网络，并按域名白名单转发
export KEEPER_CLOUD_DOCKER_NETWORK=keeper-egress
export HTTP_PROXY=http://proxy:3128
export HTTPS_PROXY=http://proxy:3128
```

任务容器没有默认路由，唯一出口是代理；白名单和鉴权头注入放在代理侧。容器内进程即使拿到本地文件，也只能发往被允许的域名。

## 4. 本地 keeper 配置

1. 启动本地 keeper Web 服务。
2. 打开 **设置 → 可用能力 → 云端执行**。
3. 填写控制面地址（如 `https://cloud.example.com`）和 `KEEPER_CLOUD_TOKEN`，保存。
4. 点「测试连接」：地址可达且 Token 有效才算通过。

Token 只保存在本机 `~/.keeper/cloud.json`（POSIX 下 0600），接口只返回 `token_set`，不会把明文回传给页面。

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
- 完整 URL 会存入云端 `cloud_tasks.repo_url` 并用于 clone；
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
| 无残留容器但工作区还在 | `local_dir` 联调模式的孤儿目录不会跨进程清理；生产用 DockerRunner |
