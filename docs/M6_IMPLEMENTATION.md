# M6 实施计划（本地草稿）

> 本地文件（`docs/` 已 gitignore）。来源：`REQUIREMENTS.md` §6 M6、D-025 / D-018。
> 原则：先做可验证的最小闭环，不扩范围；worker 测试一律 fake，不联网。

## 依赖顺序

R1 是地基，其余按「数据 → 上下文 → 执行 → 记录 → 交接」推进：

1. **R1 项目注册表** — 全局 `projects.json`、root 解析、`keeper project` 子命令。其余阶段都依赖「当前项目」。
2. **R3 名册 + R11 私有记忆路径** — 名册是纯数据；先定 `WorkerSpec`、默认四类 worker、`.agent/sub_agents/<slug>/MEMORY.md` 路径。R11 的写入限制随 R4 的工具边界落地。
3. **R2 管理者 + R5 worker 输入** — 管理者 prompt 复用项目记忆注入；上下文包 = 四个记忆路径 + 自己的 / 同伴的 `MEMORY.md` + recap + 会话日志路径 + brief。R2 的「运行结束」先接现有会话结束边界（当时由 CLI 入口触发）。
4. **R4 派发 + R10 审批** — 单发 / fanout（内存、`ThreadPoolExecutor`、2–5）；派发前一次审批展示项目、worker、brief、可写范围；worker 内部 hands-off。
5. **R6 完成记录** — 统一 `CompletionRecord`；外部 CLI 由退出码 + 回复归一化，管理者判定；纯文本不算完成。
6. **R8 队列指派 + R7 交接** — `Task` / `Attempt` 增 worker 字段；完成记录即下一项上下文；不新增 handoff 文件。
7. **R9 记忆记录回合** — 运行结束自动跑受限记录回合（工具只到四个记忆文件），复用备份 / id 守恒 / run record。

R10、R11 不单独排期：分别是 R4 的审批路径和 R3/R5 的路径约束。

## 可复用入口

- root 与 `.agent/`：`Session.create(root)`、`TaskStore.load(root)`、`memory.MEMORY_DIR`、`tidy.*` 全部已按 root 参数化，不需要改数据布局。
- 记忆注入：`memory.render_memory(root, context_window=...)`、`inject_view`（D-020 已抽纯函数）。
- 整理安全网：`tidy.run_tidy` / `postpass` / 备份 / run record；R9 记录回合应复用备份与守恒，不另写一套。
- 会话证据：`session.collect_session_evidence` 可做 recap 素材。
- 任务恢复：`TaskStore.recover()`、attempt 打开状态收尾。
- 审批：`approval.StdioApprover.review`；派发审批走同一 fail-closed 路径。
- 工具：`Registry` 按名分发；R4 新增派发工具，R9 复用 `tidy_memory` 的受限读写思路。

## 各阶段接口草案

### R1 注册表（本次实现）

```python
# keeper/projects.py
@dataclass(frozen=True)
class Project:
    id: str; name: str; root: Path
    workers: tuple[str, ...] = ("built-in",)
    default_worker: str = "built-in"
    instructions: str = ""

class RegistryError(RuntimeError): ...
def keeper_home() -> Path              # KEEPER_HOME 或 ~/.keeper
def registry_path() -> Path            # keeper_home()/projects.json
def load_registry() -> Registry        # 缺失 = 空；损坏 = RegistryError
def save_registry(reg) -> None         # tmp + os.replace
def register_project(root, *, project_id=None, name=None, workers=None,
                     default_worker=None, instructions="") -> Project
def use_project(project_id) -> Project
def current_project() -> Project | None
```

CLI：`keeper project register|list|show|use`。root 解析：显式 `--root` > 已选项目 > cwd；显式 `--root` 与已选项目不同时打印提示，数据只写 `--root`。注册表损坏时只读路径回退并提示，写路径报错且绝不覆盖。

测试要点：KEEPER_HOME 覆盖、缺失不建目录、注册字段、重复 id / 重复目录 / 非法 id、默认 worker 校验、两个项目 `.agent/` 隔离、旧 `--root` 与 cwd 仍然可用、冲突提示、损坏文件字节不变、只读不创建全局状态。

### R3 名册 + R11 路径

> 状态（2026-11-26）：R3 名册与 R11 私有记忆路径已完成，见 `keeper/workers.py`、`tests/test_workers.py`；写入限制仍随 R4。

```python
# keeper/workers.py
@dataclass(frozen=True)
class WorkerSpec:
    slug: str; name: str; kind: str          # built-in | cli
    description: str; routing_hint: str
    permissions: str; autonomy: str; available: bool = True

def default_workers() -> tuple[WorkerSpec, ...]   # built-in / claude-code / codex / pi
def roster_for(project: Project) -> list[WorkerSpec]   # project.workers 过滤
def render_roster(workers) -> str                      # 进管理者 prompt

# keeper/workers/memory.py 或 paths.py
def worker_memory_path(root, slug) -> Path   # .agent/sub_agents/<slug>/MEMORY.md
```

测试要点：名册数据渲染、项目启用的 worker 过滤、未知 worker 报错、私有记忆路径不越界。

### R2 管理者 + R5 worker 输入

> 状态（2026-11-26）：R2 管理者 prompt 与 R5 worker 输入拼装已完成，见 `keeper/prompts.py`、`keeper/context.py`、`keeper/dispatch.py`；未接派发 / 审批。

```python
# prompts.py
def manager_system_prompt(root, project, workers, context_window) -> str

# keeper/context.py
@dataclass
class WorkerBrief:
    label: str; task: str
    allowed: tuple[str, ...] = (); forbidden: tuple[str, ...] = ()

def worker_context(root, project, worker, brief, *, since=None,
                   completed: list[CompletionRecord] = ()) -> str
```

管理者复用现有 `AgentLoop`；R5 只拼字符串（记忆路径 + 私有记忆路径 + recap + 日志 + brief），不内联记忆正文。recap 取最近会话 / 上次派发之后的增量。

测试要点：prompt 含项目根、名册、部署指令优先；brief 中来源材料按「材料」框定；recap 首次全量、之后增量。

### R4 派发 + R10 审批

> 状态（2026-11-26）：R4/R10 核心已实现；R6 完成记录已扩展。外部 worker 适配、fanout、审批与管理者入口见 `keeper/dispatch.py`、`keeper/tools/dispatch.py`、`keeper/cli.py`。

R11 写入边界：内置 loop 在工具注册层使用专用 scoped writer，路径 `resolve()` 后按项目根、allowed / forbidden、共享记忆保护清单检查；shell、update_memory、checkpoint、任务队列和派发工具均不进入 worker 注册表。外部 CLI 由自身权限配置决定真实边界；keeper 对四份共享记忆做派发前字节快照，结束后发现差异即还原并将记录标为 failed。allowed 范围以外的普通文件改动只提示，不回滚。

取舍：内置 worker 暂不提供 shell，避免无法对任意命令的文件写入做可靠拦截；外部 CLI 使用 `KEEPER_WORKER_<SLUG>_ARGV` JSON argv 覆盖默认模板、`KEEPER_WORKER_TIMEOUT` 可由调用方配置超时。fanout 只并行独立子进程/loop，不写任务队列。

```python
# keeper/dispatch.py
@dataclass
class CompletionRecord:
    worker: str; result: str              # done | blocked | failed | interrupted
    summary: str; reply: str; transcript: str | None
    started_at: str; ended_at: str

def dispatch_one(project, brief, worker, approval) -> CompletionRecord
def dispatch_fanout(project, briefs, workers, approval) -> list[CompletionRecord]

# keeper/tools/dispatch.py：dispatch_task / dispatch_fanout 工具
```

内置 loop 直接走 `AgentLoop`；外部 CLI 只做一种子进程适配（argv 来自部署指令 + worker 配置），退出码 + 回复归一化。fanout 只存在内存，全部结束后一次性返回；进程中断整批作废。派发工具不暴露给 worker（manager-only registry）。

测试要点：fake worker、2–5 并行、全部结束才返回、不可递归、拒绝后不执行、审批超时按拒绝、brief 可写范围展示。

### R6 完成记录

外部 worker 的 transcript 落到 `.agent/sub_agents/<slug>/runs/<id>.log`；管理者被唤醒后静默核验，只报新增。队列项显式 `done` / `blocked`，纯文本不算完成。

测试要点：退出码异常 → failed 不静默成功；无法判定 → 保留原因；记录字段齐全。

### R7 交接 + R8 队列

> 状态（2026-11-26）：R7 交接与 R8 队列指派已完成，见 `keeper/tasks.py`、`keeper/task_runner.py`、`keeper/cli.py`；`keeper task add --worker`、`keeper task retry <id> [--worker]`，attempt 记录 worker / result / summary / transcript，旧 tasks.json 缺失字段按 None 读取。

```python
# tasks.py：Task.worker: str | None；Attempt 增 worker / result / summary / transcript
# 兼容旧 tasks.json（字段缺失按 None）
```

交接 = 同一份共享记忆 + recap + 日志路径 + 上一轮完成记录；队列每项新会话；阻塞项可重试或换 worker。

测试要点：指派 worker、attempt 记录、旧文件可读、阻塞重试换 worker、换 worker 不重讲背景。

### R9 记忆记录回合

运行结束（一次性 chat / REPL clean exit / task attempt / 管理者运行）同步先跑记录回合，再由原 due / 冷却闸门决定是否整理；工具只到四个精确路径，复用备份 / id 守恒 / run record，不逐条审批；`KEEPER_MEMORY_AUTO` / `--no-tidy` 同时关闭两者。

记录与整理分开：记录回合只写本次运行的长期事实，不做归档、合并或折叠；两者和人工 `update_memory` 共用 `TidyLock`，锁忙就跳过记录且不写文件。记录回合先跑、整理仍按原 due / 冷却闸门运行；全程同步，不启后台进程。

测试要点：工具只读写四个文件并拒绝越界路径；拒绝后继续；写前备份、id 守恒、失败回滚、run record 区分 record / tidy、锁忙跳过、无审批、开关生效及人工 update_memory 审批不回归。

## 本次范围

已完成：R1；R3 名册；R2 + R5；R4 派发、R6 完成记录、R10 审批及 R11 worker 写入限制；R7 交接、R8 队列及 R9 运行结束记忆记录回合。
