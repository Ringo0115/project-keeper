# 云端托管执行 — M7 验收报告

- 日期：2026-12-13
- 规格：`docs/local/CLOUD_EXECUTION_DECISIONS.local.md`（Steps 1–7 冻结版）
- 范围：M1–M7 实现与 AC-01 ~ AC-15 验收
- 结论：**AC-01 ~ AC-15 全部通过**；AC-02 采用「显式模式开关」解释，详见文末偏差说明。

## 1. 验收环境

| 项 | 值 |
| :--- | :--- |
| 本地 | Windows 11，Python 3.11.4，Node / Vite / Vitest |
| 控制面 | 完整 `docker compose` 栈部署在腾讯云 Ubuntu 24.04（Docker 29.1.3 / Compose 2.40.3）与本地 VM；另在本机 PostgreSQL 15.18 上跑过单测 |
| 队列 | RabbitMQ 3（VM Docker，`192.168.188.131:5672`）+ Celery 5.7 |
| 执行隔离 | Docker 26.1.3（VM）；生产 `DockerRunner`，联调 `LocalDirRunner` |
| Agent | 默认注入确定性测试命令；真实模型使用 OpenCode `deepseek-v4.1-flash`（Anthropic 端点），`local_dir` 与 Docker 容器均跑通。ZenMux `meta/muse-ember-1.1` 因云服务器网络不可达未启用，见 §5 |

## 2. 自动化测试总览

| 套件 | 结果 |
| :--- | :--- |
| 后端全量 `pytest -q` | `1109 passed, 13 skipped` |
| 前端全量 `vitest run` | `3344 passed, 4 failed`（3 项既有问题 + 1 项负载下时序抖动，见 §5） |
| M6 云端组件测试 | `15 passed` |
| ChatView 云端集成测试 | 1 项通过 |
| 真实链路 E2E `scripts/cloud_e2e_acceptance.py` | **10/10 通过**（8 项测试 Agent + 2 项真实模型） |
| Docker 容器 + 真实模型 | 通过：模型配置在容器内、控制面 Token 不在容器内、Agent 退出 0、产物已提交、无残留容器 |
| 完整 compose 栈 + 真实模型 | 通过：API/Worker/Beat/PG/RabbitMQ 全部 Up，HTTP 派发真实模型任务成功，分支与产物正确，日志无密钥，工作区清理 |
| 腾讯云服务器部署 | 通过：完整栈已部署；安全组放行 80 后公网 `http://43.142.66.99/healthz` 正常，本地 keeper 测通 |
| 云上 Docker 模式 + 真实模型 | 通过：`worker_type=docker`，任务容器内运行 `deepseek-v4.1-flash`，任务 `succeeded`，无残留容器与工作区 |
| 前端类型检查 / 构建 | `tsc -b` 通过；`npm run build` 通过 |

复现真实链路：

```bash
KEEPER_CLOUD_TEST_DATABASE_URL="postgresql+psycopg://postgres:***@127.0.0.1:5432/keeper_cloud_test" \
KEEPER_CLOUD_TEST_BROKER_URL="amqp://keeper:***@<rabbitmq-host>:5672//" \
python scripts/cloud_e2e_acceptance.py
```

脚本启动真实 FastAPI + PostgreSQL + RabbitMQ + Celery Worker。默认只把 Worker 的 Agent 命令替换为测试命令；设置 `KEEPER_CLOUD_E2E_REAL_AGENT=1` 并传入 `KEEPER_PROVIDER` / `KEEPER_BASE_URL` / `KEEPER_API_KEY` / `KEEPER_MODEL` 后，会额外跑一个真实模型任务。

2026-12-13 已用真实模型跑通：

- Provider：`anthropic` 协议，`https://opencode.ai/inference/go/anthropic`
- 模型：`deepseek-v4.1-flash`
- 任务：在云端仓库创建 `hello.txt`，Worker 完成 commit / push，分支上文件内容正确
- 结果：`Real model agent completes a cloud task` 与 `Real model logs do not leak the provider key` 均通过

真实模型验证还暴露并修复了一个 CLI 收尾 bug：Anthropic SDK 的连接绑定在已关闭的事件循环上，`_close_llm` 会抛 `Event loop is closed`，把成功回合变成非零退出。修复为只吞掉该特定错误，并新增 `tests/test_cli_close_llm.py`。

生产 Docker 模式也在 VM 中单独验证过：

- 用当前代码构建 `keeper-cloud-worker:latest`（受限网络用 `--build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`）；
- `DockerRunner` 启动真实任务容器，容器内 `KEEPER_MODEL=deepseek-v4.1-flash` 可见；
- 控制面 `KEEPER_CLOUD_TOKEN` 在容器内为 `ABSENT`（白名单不转发控制面凭据）；
- keeper CLI 在容器内退出 0，创建 `hello.txt`，Worker 完成 commit（`b922a5e9`）；
- 清理后无残留容器与工作区。

完整 compose 栈也已在 VM 上部署并验证：

- `cloud-api`、`celery-worker`、`celery-beat`、`postgres`、`rabbitmq` 全部启动，`GET /healthz` 返回 `{"ok": true}`；
- 本地 `CloudClient.check()` 对已部署控制面返回 `ok=true`（地址与 Token 均有效）；
- 通过 HTTP 派发真实模型任务（`worker_type=local_dir`，测试用本地裸仓库作为 Git remote），任务 `succeeded`；
- 远端分支 `keeper/deploy-real-model-3eaea7` 指向 commit `544f2fb2`，`hello.txt` 内容正确；
- 任务日志 16 行，未出现 Provider Key；工作区清理后仅保留 Git 镜像目录；无残留任务容器。

> 说明：完整栈这一轮用 `local_dir` 是因为测试用的裸仓库是宿主机路径，任务容器没有挂载它；`DockerRunner + 真实模型` 已在上一项单独验证。生产默认 `worker_type=docker` 的代码路径已分别覆盖。

腾讯云 `43.142.66.99`（Ubuntu 24.04）也已部署：

- Docker 29.1.3 + Compose 2.40.3，部署目录 `/opt/keeper-cloud`，`.env` 权限 600；
- `cloud-api`、`celery-worker`、`celery-beat`、`postgres:16`、`rabbitmq:3` 全部启动，容器内 `GET /healthz` 返回 `{"ok": true}`；
- 通过服务器本地 HTTP 派发真实模型任务，首次因测试裸仓库属主导致 `GIT_CLONE_FAILED`，修正属主后重试 attempt 2 成功；
- 分支 `keeper/cloud-real-model-8223b8` 内容正确，日志无 Provider Key，工作区清理；
- 公网安全组放行 80 后，`http://43.142.66.99/healthz` 返回 `{"ok": true}`；本地 keeper 配置 `base_url=http://43.142.66.99`，`POST /api/v2/cloud/test` 返回 `ok=true`；
- `cloud-api` 映射到宿主 80，8000 不再对外发布；443/TLS 尚未配置。
- 云上 Docker 模式真实模型任务：`worker_type=docker`，容器内 keeper CLI 退出 0，任务 `succeeded`、无改动、无残留容器；日志无 Provider Key。
- 云端 Token 已轮换并同步到本地 keeper；数据库每日备份已安装并验证（`/var/backups/keeper-cloud/`，保留 14 天）。
- LLM 调用失败不再误判成功：CLI 一次性回合遇到 `ErrorEvent` 返回 1，Worker 标记 `failed / AGENT_EXECUTION_FAILED`。用无效模型在云上实测：任务正确失败。
- ZenMux `zenmux.ai` 从云服务器不可达（DNS 被污染到 `157.240.0.18`；真实 Cloudflare IP 连接被重置），因此生产配置保持 OpenCode `deepseek-v4.1-flash`。ZenMux Key 未写入服务器配置。

## 3. AC 逐条验收

### A. 核心主流程

| AC | 状态 | 证据 |
| :--- | :--- | :--- |
| **AC-01 模式切换** | ✅ | `CloudModeToggle.test.tsx`：本地/云端切换；ChatView 原有本地路径测试全部保持通过，云端组件只在 `cloudMode === 'cloud'` 时挂载 |
| **AC-02 意图分流** | ✅（显式开关） | 本地模式下原有问答完全不变；云端模式由用户显式切换后才进入派发流程，见 §5 说明 |
| **AC-03 摘要确认** | ✅ | `ChatView.test.tsx`「opens the confirmation card and dispatches only after confirming」：确认前 `cloudDispatchCalls` 为 0；`CloudDispatchCard.test.tsx` 覆盖目标/验收/仓库分支、取消不派发 |
| **AC-04 离线执行** | ✅ | E2E `AC-04 cloud completes without a local keeper`：未启动本地 keeper，控制面 + Worker 独立完成任务并归档；另以真实模型 `deepseek-v4.1-flash` 完成一次云端任务；`CloudTaskCard` 断网/重连测试；`cloudTaskStore` 刷新后恢复 |
| **AC-05 产物交付** | ✅ | E2E `AC-05 result pushed to its own branch`：`keeper/e2e-task-*` 分支指向任务 commit；真实模型任务的 `hello.txt` 已在该分支上；M3/M4 本地裸仓库与 Docker 测试同样断言分支 |
| **AC-06 任务卡与本地验收** | ✅ | `CloudTaskCard.test.tsx`：状态、日志、Diff、检出；`test_cloud_local_backend.py`：diff / checkout / merge；`merge` 脏工作区返回 409 |

### B. 前置条件与边界提示

| AC | 状态 | 证据 |
| :--- | :--- | :--- |
| **AC-07 非法仓库拦截** | ✅ | `test_preflight_blocks_non_git_project` / `_without_remote` / `_without_commits`；`test_dispatch_blocks_before_calling_cloud`（409 且不调用云端） |
| **AC-08 未提交改动提醒** | ✅ | `test_preflight_warns_about_uncommitted_changes`（`UNCOMMITTED_CHANGES`，`blocked=false`）；`test_dispatch_allows_dirty_worktree_with_warning`；确认卡黄色提醒测试 |
| **AC-09 云端不可达/鉴权失败** | ✅ | `test_cloud_client` 的 `CLOUD_UNREACHABLE` / `CLOUD_TIMEOUT` / `UNAUTHORIZED`；`test_test_connection_without_config_is_a_clear_failure`；确认卡错误 +「打开云端设置」测试 |

### C. 异常、取消与重试

| AC | 状态 | 证据 |
| :--- | :--- | :--- |
| **AC-10 重试机制** | ✅ | E2E `AC-10 retry creates a new attempt`（attempt 2、新 commit）与 `force-updates the same branch`；`test_retry_terminal_task_creates_new_attempt`；`CloudTaskCard` 重试+补充说明测试 |
| **AC-11 任务取消** | ✅ | E2E `AC-11 cancel stops the task`（`cancelled`）；`test_cancel_queued_task_and_revoke`；`CloudTaskCard` 取消测试 |
| **AC-12 超时与崩溃兜底** | ✅ | `test_worker_timeout_marks_task_timeout`（`TASK_TIMEOUT`）；`test_reap_stale_marks_worker_lost` + 真实 PostgreSQL 巡检冒烟（`WORKER_LOST`）；Beat 调度注册测试 |
| **AC-13 提交幂等** | ✅ | E2E `AC-13 duplicate submission is idempotent`（同 id、不新建）；`test_create_is_idempotent_on_client_request_id`；前端确认卡固定 `client_request_id` |

### D. 安全与隔离

| AC | 状态 | 证据 |
| :--- | :--- | :--- |
| **AC-14 执行隔离与清理** | ✅ | 真实 Docker 双容器冒烟：`alpha`/`beta` 各自只看到自己的文件，结束后无残留容器；`test_docker_runner_two_concurrent_tasks_do_not_interfere`；E2E `AC-14 workspace cleaned after cancel`；巡检 `cleanup_orphan` 测试 |
| **AC-15 凭据安全** | ✅ | E2E `AC-15 logs redact API keys`（日志无密钥、出现 `***`）；真实模型任务同样验证日志不含 Provider Key；`test_logs_redact_api_keys`；`test_proxy_masks_task_credentials`；`CloudExecutionSettings` 不回显 Token |

## 4. 关键实现证据

- **控制面**：`keeper/cloud/api.py`、`service.py`、`models.py`、`celery_app.py`
- **执行面**：`worker_tasks.py`、`runners/local_dir.py`、`runners/docker_runner.py`
  - `DockerRunner` 会把 Provider / 模型配置白名单转发进任务容器；控制面 Token、DB、Broker 凭据不会进入任务容器（`test_start_container_forwards_agent_env_but_not_control_plane_secrets`）。
- **本地接线**：`keeper/cloud_client.py`、`keeper/web/cloud_routes.py`
- **前端**：`web/src/components/cloud/`、`ChatView.tsx`、`GlobalSettings.tsx`
- **部署**：`deploy/cloud/docker-compose.yml`、`Dockerfile.api`、`Dockerfile.worker`
- **文档**：`docs/CLOUD_EXECUTION.md`（部署与使用）

## 5. 偏差与已知限制

1. **AC-02 的意图判定采用显式模式开关**。规格写的是「keeper 在动手前判定意图」；当前实现没有额外的 LLM 分类器，云端模式由用户显式选择，本地模式的问答行为完全不变。这与第 5 步签字原型一致；若需要自动分类，需要新增一次本地意图判定调用。
2. **任务卡按项目持久化**，不写入会话历史；切换会话仍能看到该项目的云端任务。派发时不会额外生成一条用户消息气泡，卡片内的「要做什么」保留原文。
3. **附件不同步**：云端任务只发送文本元数据，确认卡会明确提示附件不会同步。
4. **私有仓库凭据**：当前通过 HTTPS URL 内嵌 deploy token；UI 与日志脱敏，但云端数据库中的 `repo_url` 仍是明文。SSH key 注入未实现。
5. **`local_dir` 孤儿目录**：巡检只清理 Docker 容器与确定性工作区；联调模式下 Worker 被硬杀后遗留的宿主机目录不会跨进程清理。
6. **真实模型验证范围**：已用 `deepseek-v4.1-flash` 在 `local_dir` 与 Docker 任务容器中分别跑通真实任务；默认 E2E 仍使用确定性测试 Agent，避免每次验收都产生模型费用。生产 Worker 需要配置可用的 Provider Key。
7. **前端既有失败**（与本次改动无关，已通过暂存 M6 改动复跑确认）：
   - `src/hooks/usePanelState.test.ts` — 1 项；
   - `src/components/connect/ConnectPanel.test.tsx` — 1 项；
   - `src/components/ChatView.test.tsx`「message actions」— 1 项；
   - 另有 ChatView 标注用例在全量负载下偶发超时，单独复跑通过。

## 6. 验收结论

按冻结规格的 M1–M7 里程碑全部完成；AC-01 ~ AC-15 在「AC-02 使用显式模式开关」的解释下全部通过。建议按 `docs/CLOUD_EXECUTION.md` 部署控制面，并在真实 Provider Key 下补一次人工成功任务作为上线前最后确认。

## 7. 上线前剩余动作

1. **轮换模型 Provider Key**：测试 Key 已出现在对话记录中，需要在 Provider 控制台生成新 Key 并更新 `/opt/keeper-cloud/deploy/cloud/.env` 后 `docker compose up -d`。当前使用的是 OpenCode 端点；若要改用 ZenMux，云服务器必须先有可达的代理。
2. **HTTPS / 443**：当前公网是 HTTP 80 明文；有域名后配置 nginx + 证书，把 80/443 反代到 `127.0.0.1:8000`。
3. **收紧安全组**：当前 80 来源较宽，建议只保留管理员公网 IP。
4. **可选**：监控/告警、备份异地保存。
