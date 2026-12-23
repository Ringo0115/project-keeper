# 权限模式（Permission Modes）

> 状态：生效中
> 参照：`E:\tool\deepseek harness\deepseek-harness` 的 `permission-presets`
>   与 `sandbox-policy`（`read-only` / `workspace-write` / `danger-full-access`）。

## 1. 为什么做

原来的 `review()` 把所有写入和 shell 都当 `ASK`，每次工具调用都要弹一次
`[y/N]`，日常改代码时几乎不可用。deepseek harness 的做法是把权限收敛成
**一个用户可选的预设**，预设背后同时决定两件事：

- **边界**：能读到哪、能写到哪。
- **审批**：边界内的操作还要不要问人。

keeper 采纳同样的三个预设，但不复制其代码（GPL 只借结构）。

## 2. 三个模式

| 模式 | 读 | 项目根内写 | 项目根外写 | shell（白名单内） |
|---|---|---|---|---|
| `read-only` | 放行 | 拒绝 | 拒绝 | 拒绝 |
| `workspace-write`（默认） | 放行 | 放行，不弹审批 | 弹一次审批，批准后本次放行 | 逐次审批，批准后本次放行 |
| `full-access` | 放行 | 放行 | 放行 | 放行 |

`workspace-write` 的可写范围等于「项目根 + 平台临时目录 +
`KEEPER_EXTRA_WRITABLE_ROOTS` 配置的目录」。落在这组根内直接放行；落在
根外时问一次，批准只对本次工具调用生效，拒绝则本次不执行。这与 dsh
的 `workspace-write` 预设（`approval: ask`）一致：越界不是永久拒绝，
而是把决定权交给用户一次。

**隔离会话（worktree）的差异（D-081）**：会话工作在独立 git worktree
（`working_root` 不等于项目根）时，`workspace-write` 下文件写落在
worktree 之外直接拒绝，不再弹审批——用户选 worktree 就是为了隔离，
越界写按 Agent 错误处理。shell 仍按逐次审批 + OS 沙箱执行；`full-access`
仍然全盘放行。需要恢复「越界弹审批」旧行为可设
`KEEPER_WORKTREE_STRICT=0`。

shell 也走同一套「逐次审批」：白名单只保证命令可执行，不保证它不越界
（`python -c` 可以读写任意路径，`pip` / `git` 会写项目外），所以在
`workspace-write` 下每条命令都要确认一次；`full-access` 才免审批。

## 3. 不变的安全底线

权限模式只移动「文件访问范围」和「是否问人」，下面这些在任何模式下都
仍然生效：

- `shell` 的命令白名单：`git / python / python3 / py / pytest / pip / pip3`，
  `shell=False`，`cwd` 固定项目根。
- 高危命令直接拒绝：裸删除命令（`rm/del/rd/...`）、`format`/`shutdown`、
  `git reset --hard`、`git push --force`、`git clean -f`。
- git 的持久化入口直接拒绝：`git config`、`git -c` / `--config-env`
  （借配置执行 pager / fsmonitor / alias）、`--exec-path`（换掉
  `git-<command>` 程序）、`--template`、`git clone -c/--config`、
  `git lfs install`（写 hooks）、`git maintenance start/register`
  （装常驻调度）、`git credential*`（写凭据到磁盘）。
- git 的跨仓库入口直接拒绝：`-C` / `--git-dir` / `--work-tree` 指向项目
  根之外（相对路径按项目根解析，软链接也先还原）；指向项目内的用法仍
  可用（例如 `git -C sub status`）。
- git 的环境变量 / env 包装重定向直接拒绝：`GIT_DIR` / `GIT_WORK_TREE` /
  `GIT_COMMON_DIR` 指向项目根之外，包括前置 `VAR=value` 与
  `env [-i/-u/-C/-S/--] ...` 包装；`env -C <dir>` 越界同样拒绝，无法静态
  解析的 `env` 选项 fail-closed（D-079）。
- git 的写目标直接拒绝越界：`git clone` 的目标目录、`git init` 的目录、
  `git worktree add/move/remove/...` 的路径、`git submodule add` 的子模块
  目录，以及 `--separate-git-dir` 的值，都必须落在项目根内。clone /
  submodule add 的源仓库（URL 或项目外本地路径，只读）不在此列。
- `.gitmodules` 里的 `path` 直接拒绝越界：`git submodule ...` 和带
  `--recurse-submodules` 的命令在执行前校验；嵌套 `.gitmodules` 只在
  递归时检查，path 相对子模块目录解析、边界仍是项目根。
- 受保护目录不可写：`.git`、`.agent`、`keeper/`（即使 `full-access`，
  根内的这三个目录仍拒绝写入）。
- Windows 上 shell 走受限令牌：`workspace-write` 只能写工作区和
  `.keeper-tmp`，`read-only` 完全不能写；越界写在 OS 层拒绝。受限令牌
  只限制写，读和进程可见性不受影响（这是该机制的边界）。
- Linux 上 shell 走 `bwrap` 优先、纯 Python Landlock 回退的 OS 写边界
  （D-077）：`workspace-write` 只能写工作区与 `/tmp`（`bwrap` 下 `/tmp`
  是私有 tmpfs，命令结束即丢弃；Landlock 下是宿主 `/tmp`），`read-only`
  除 `/dev/null` 外不能写；`bwrap` 额外隔离 PID 命名空间与 `/proc`。
  两者都探测失败时 fail-closed 返回 `SANDBOX_UNAVAILABLE`，不回退裸跑；
  被策略拦截的写返回 `SANDBOX_DENIED`。
- Windows 作业对象限制资源：默认每进程 4 GiB、整个作业 8 GiB、最多
  128 个进程、单进程 CPU 600s。`KEEPER_SANDBOX_PROCESS_MEMORY_MB` /
  `KEEPER_SANDBOX_JOB_MEMORY_MB` / `KEEPER_SANDBOX_MAX_PROCESSES` /
  `KEEPER_SANDBOX_CPU_SECONDS` 可调，设 `0` 关闭对应限制。
- 未知危险等级 fail-closed：`review()` 没有匹配到任何规则时返回拒绝。

## 4. 配置优先级

```
--permission-mode <mode>     # CLI 显式参数
KEEPER_PERMISSION_MODE       # 环境变量
workspace-write              # 默认值
```

`workspace-write` 下额外可写的目录：

```
KEEPER_EXTRA_WRITABLE_ROOTS  # os.pathsep 分隔的绝对目录列表，默认空
                             # 平台临时目录始终包含在内
```

- CLI：`keeper --permission-mode full-access "..."`
- Web：输入区的权限选择器写入 UI settings；聊天和任务队列都跟随它，
  `KEEPER_PERMISSION_MODE` 只是没有保存过值的兜底。
- 任务 / 管理器入口复用同一个模式（Web 读 UI settings，CLI 读 config）。

## 5. 代码落点

- `keeper/sandbox.py`：`confine()` 按平台返回包装后的 argv、隔离等级
  （`full` / `partial`）与失败归因器；`run_sandboxed` 统一负责 spawn、
  超时、进程树清理与临时目录回收。Windows 用 `keeper/sandbox_win_acl.py`，
  Linux 走 `bwrap` → `keeper/sandbox_linux_landlock.py`。
- `keeper/permissions.py`：枚举、别名解析、能力查询、额外可写根
  （`extra_writable_roots`）。
- `keeper/approval.py:review()`：按模式给出 `ALLOW / ASK / DENY`；
  `workspace-write` 的根外写和 shell 返回 `ASK`，越界写还标记
  `allow_outside_on_approve`。
- `keeper/tools/fs.py:resolve_path()`：`allow_outside` 只在 full-access
  由工具注入；`extra_roots` 是 workspace-write 的额外可写目录。单次越界
  授权由 `OUTSIDE_WRITE_GRANTED` contextvar / `granted_outside_write()`
  承载。
- `keeper/loop.py:_gate_and_execute()`：审批通过后用
  `granted_outside_write()` 包住该次工具执行。
- `keeper/cli.py:_build_registry()`：把模式翻译成
  `allow_outside` / `extra_roots`。
- `keeper/loop.py`、`keeper/task_runner.py`、`keeper/web/runtime.py`、
  `keeper/web/queue_runner.py`：模式随 `AgentLoop` 传递；队列 runner 在
  创建和设置变更时读取 UI settings。

## 6. 已知限制

- 越界写的审批是「一次性」的：批准只管当前这次工具调用，下一次越界写
  会重新问。会话级或目录级的持久授权尚未做。
- 跨项目派发（`dispatch`）仍走独立的派发审批，不受该模式影响。
- Web 设置页的权限模式开关已接通（D-031）；切换环境变量只影响没有
  保存过设置页值的入口。
- 审批器（`StdioApprover` / `WebApprover` / 队列的 `ThreadApprover`）现在
  用于 `workspace-write` 的根外写和 shell；`read-only` 直接 `DENY`，
  `full-access` 不产生 `ASK`。
- 三类审批器都有超时（`KEEPER_APPROVAL_TIMEOUT`，默认 60s），超时按拒绝
  处理并写进工具结果；Web 审批超时后迟到的 `/approve` 是 no-op，不会把
  已拒绝的调用重新放行。`0` 表示不设超时。
- Linux OS 边界只治理文件写（Landlock / bwrap 文件边界）；PID 隔离只有
  `bwrap` 路径有，Landlock 回退保持宿主进程可见性。Linux 资源限制
  （cgroup / rlimit）与 macOS Seatbelt 仍未接；`KEEPER_EXTRA_WRITABLE_ROOTS`
  目前未传给 shell 的 OS 级边界（Windows / Linux 同）。
