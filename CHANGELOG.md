# Changelog

格式参考 [Keep a Changelog](https://keepachangelog.com/)，版本号遵循 [Semantic Versioning](https://semver.org/)。

## [Unreleased]

## [0.5.0] - 2026-12-21

### Added

- 标准 MCP Server（`keeper mcp`）：支持 stdio 与仅绑定 `127.0.0.1` 的 Streamable HTTP（Bearer token 存 `~/.keeper/mcp_server_token.json`，可用 `KEEPER_MCP_TOKEN` 覆盖）；Resources 暴露四份项目记忆与活跃/最近失败任务快照；Tools 支持读取记忆、查询/标记任务状态、触发验收、查看会话 worktree；写项目记忆、改验收配置、回滚 worktree 只生成待审批提议（D-078）。
- 共享服务层 `keeper/services.py`：Web / CLI / MCP 共用项目记忆、任务、验收与会话 worktree 的逻辑与校验；新增 `keeper/proposals.py`、`keeper/mcp_server.py`、`keeper/web/proposal_routes.py`。
- `keeper proposal list|show|approve|reject` CLI 与 `/api/v2/projects/{project_id}/proposals` Web API，用于审批外部 Agent 的提议。
- 本地验收钩子（`keeper/verification.py`）：项目级 `verify_commands`（argv 数组）、自动修复重试次数、单命令超时与整轮总预算（registry / CLI / Web 项目设置）；所有完成路径（`complete_task` 工具、内置 loop、外部 worker、管理者判定）共用同一检查，失败输出回喂同一 worker 重试，超过次数后标记 blocked。
- 云端执行子系统（`[cloud]` extra）：控制面数据层与 REST API（SQLAlchemy、PostgreSQL/SQLite、Bearer 鉴权、任务状态机、幂等创建、游标日志）、Celery worker / beat 与心跳、时间/取消处理；`LocalDirRunner` / `DockerRunner` 隔离工作区，Docker 每任务容器（UID 1000、内部网络与出口代理、失败快照、工作区清理）；任务提交前验收钩子与自动修复重试；云端模型配置（服务商、密钥、模型、推理强度，密钥只写）与从 keeper 设置页一键部署控制面；每日数据库备份脚本；部署与验收文档（`docs/CLOUD_EXECUTION.md`、`docs/CLOUD_EXECUTION_ACCEPTANCE.md`）。
- 会话级 git worktree（`keeper/worktrees.py`）：每个会话独立 checkout（`keeper/<slug>` 分支、`.worktreeinclude` 复制、安全清理规则）；文件工具、shell、审批边界与 worker cwd 跟随 worktree；`GET /projects/{id}/worktrees` 与前端工作目录选择；`GET`/`POST` 恢复接口与 `keeper worktree restore` / 会话菜单「Restore to project folder」可丢弃会话 worktree 恢复项目目录。
- 管理者会话搜索（`list_sessions` / `read_session`）：列出/搜索本项目各会话记录（按当前 session-tree 叶子隔离废弃分支），支持 grep、since、分页与结果预算（D-060）。
- 聊天历史分页（移植 Orbital v0.27.0 的 `chatHistoryWindow` / `useLoadOnTopReach`）：运行中到空闲的重取覆盖已加载历史，「Load earlier」按修正后的偏移重读，滚到顶部每次只加载一页。
- 项目用量与成本页（`GET /projects/{id}/usage`）：token 四桶、今日/7 天/30 天/总计、按模型/Agent/会话分解、缓存命中率与基于定价表的成本估算；队列任务可检查化（`origin=queue` 标记、任务卡片打开最近尝试、进度广播、耗时/尝试次数/token/成本）。
- 文件历史与文件面板：文件路由按会话 `?session_id=` 解析 worktree 目录；跳过浏览器/Playwright 缓存目录，并在加载时压缩重复的 append-only 索引。
- 上下文窗口推断与缓存/推理配置：已知模型未设窗口时自动推断（如 `deepseek-v4.1-flash` 为 1M），选择已知模型时自动回填且保留手工值；新增 `KEEPER_REASONING_EFFORT`（四种协议映射）；`.env.example` 列出提示词缓存与会话亲和选项（`KEEPER_CACHE_RETENTION`、`KEEPER_PROMPT_CACHE_KEY_MODE`、`KEEPER_CACHE_CONTROL_FORMAT`、`KEEPER_SESSION_AFFINITY_FORMAT`、`KEEPER_CACHE_WARMING` 等）。
- 会话树视图改进：`/tree` 默认隐藏工具噪音、只在真实分叉处缩进，并增加显示工具开关。
- UI 小功能：项目/文件右键菜单复制路径（共享 portal ContextMenu、键盘导航与成功反馈）。

### Changed

- 新项目默认直连单个已安装的强 CLI Agent（`claude-code` → `codex` → `pi`）；显式 `--pinned-target` / `--manager-default` / `default_pinned_target` 仍保留 Manager、派发审批、worker 名册与 fanout（7e38192）。
- 提示词按执行器精简：内置 loop 移除由确定性规则、沙箱与验收钩子保证的重复约束，外部 worker 保留相应约束。
- tidy 后置校验：检查条目格式、真实 `session:<id>` 引用与 token 余量；允许一次返工，仍不合格则恢复备份。
- 桌面构建与发布文档：构建前显式安装 `.[desktop-build]`（`pyproject.toml` 新增可选依赖组 `pyinstaller>=6`）并执行 `npm ci`；补充 Release 二进制可能滞后于 `main` 的说明；修正桌面端口说明为优先 `8123`、冲突时自动选择空闲端口。
- README 中英文同步更新（架构图、MCP 客户端 Claude Code `.mcp.json` / Codex `config.toml` 配置、验收门禁注册与配置步骤、`.env` 位置、模型设置实际入口）；删除过期的实现笔记 `docs/M6_IMPLEMENTATION.md`、`docs/BACKGROUND_TIDY_FEASIBILITY.md`；整理 `docs/REFERENCES.md` 与 `ATTRIBUTION.md` / `NOTICE` 的许可证来源口径。

### Fixed

- 历史索引重复与浏览器缓存膨胀（98175c9）；停止服务后重建 SPA 仍提供旧资源、缺少资源返回 404，以及新建会话空白页问题（f3e3426）。
- Web 附件 `<attached_files>` 块发送与 worktree 附件路径解析；会话树对话框被项目列遮挡；fork 后会话列表刷新；验收命令按总 deadline 限时并优先报告 `TASK_TIMEOUT`；Windows 沙箱 `.keeper-tmp` 运行后清理并从文件列表隐藏（06298a4）。
- Web 停止生成后的提示、连接测试状态反馈、队列新增后自动启动（bdec08c）。
- 派发时快照 worker 环境变量；中止批次时取消未启动的 fanout future 并把排队 worker 标记中断（ebb27ee）。
- 云端真实模型端到端运行：关闭 Anthropic 客户端时忽略已关闭事件循环错误、向任务容器转发 provider/model 白名单环境变量、Celery Beat 使用独立镜像 tag、CLI one-shot 在 LLM 报错时返回非零退出码（f1ef58e、31417c5、a41732b）。
- 本次体检修复：凭据卡修改 endpoint 后重新验证连接；record round 后 pinned 条目还原与校验；worktree 路径校验；Windows 受保护目录大小写判断；providers/test 输出脱敏；桌面构建脚本失败即停且避免嵌套复制 SPA；monorepo worktree 回滚；CLI `.env` 读取、冷启动与 `python -m keeper` 被项目 `keeper/` 目录遮蔽问题。

### Security

- 权限与审批边界加固：`workspace-write` 下每条 shell 命令都需批准；git 拒绝工作区外重定向（`-C` / `--git-dir` / `--work-tree`）、clone/init/worktree/submodule-add 越界目标、`.gitmodules` 越界路径及配置持久化入口（`git config`、`-c`/`--config-env`、`--exec-path`、`--template`、`git lfs install`、`git maintenance start/register`、`git credential*`）；Web 审批支持超时默认拒绝且迟到批准为 no-op（b0b4ebd）。
- OS 级写边界：Windows shell 使用受限令牌 + Job Object（`workspace-write` 限工作区与 `.keeper-tmp`，`read-only` 不可写；内存/进程数/CPU 上限可配置）；Linux 优先 `bwrap`、回退纯 Python Landlock，`workspace-write` 限工作区与 `/tmp`，`read-only` 除 `/dev/null` 外不可写，探测失败 fail-closed 返回 `SANDBOX_UNAVAILABLE`；被策略拒绝的写返回 `SANDBOX_DENIED`（20e58c2、8adcb16、D-077）。
- Web 服务写请求校验：Host 白名单、`Origin`、`Content-Type`（写请求仅 JSON，上传例外）与 WebSocket 握手 Origin；默认仅监听 `127.0.0.1`。
- MCP `complete_task` 对未注册项目 fail-closed 拒绝（不会标记 done）；`run_verification` 在未配置 `verify_commands` 时返回 `configured: false` 且不被视为验收通过。

### Notes

- `v0.4.0` 是首个公开 Release，只包含早期基础版本；从 `v0.4.0` 到本版本共合入 47 个提交（MCP Server、本地验收、会话 worktree、云端执行、OS 沙箱、用量页、会话搜索等），因此统一升级版本号为 `0.5.0`（`pyproject.toml`、`keeper/__init__.py`、`web/package.json`、`web/package-lock.json` 顶层与 root 包）。
- 本次未创建或推送 git tag；Release 资产（Windows 便携包、安装包、云端镜像）需由维护者按新版本重新构建发布。
- 自动整理仍只在 CLI 会话/任务边界运行；Web 仅 pinned 会话自动记录回合、不自动 tidy，需手动 `keeper memory tidy`。

## [0.4.0] - 2026-12-09

### Added

- GitHub Actions CI：后端 `pytest -q`、前端 `npm ci && npm run build`；前端单元测试与 lint 暂为非阻塞作业。
- 公开文档入库：`REQUIREMENTS.md`、`DECISIONS.md`、`MAINTENANCE.md`、`REFERENCES.md`、`PERMISSION_MODES.md`、`M6_IMPLEMENTATION.md`、`BACKGROUND_TIDY_FEASIBILITY.md`。
- Web / 桌面优先的 README，包含源码运行与桌面构建步骤。
- keeper 应用图标与主题色。
- 社区文件：`CONTRIBUTING.md`、`SECURITY.md`、`CODE_OF_CONDUCT.md`、issue / PR 模板、`.editorconfig`。

### Changed

- 项目采用 GPL-3.0-or-later，补充 `NOTICE` 与 `ATTRIBUTION.md` 记录 Orbital 与 pi-agent 的来源。

### Notes

- 首个公开 Release 为 `v0.4.0`。仓库内此前的 `0.3.0` 只是开发版本号，未单独发布。
