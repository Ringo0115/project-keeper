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
| `workspace-write`（默认） | 放行 | 放行，不弹审批 | 弹一次审批，批准后本次放行 | 放行，不弹审批 |
| `full-access` | 放行 | 放行 | 放行 | 放行 |

`workspace-write` 的可写范围等于「项目根 + 平台临时目录 +
`KEEPER_EXTRA_WRITABLE_ROOTS` 配置的目录」。落在这组根内直接放行；落在
根外时问一次，批准只对本次工具调用生效，拒绝则本次不执行。这与 dsh
的 `workspace-write` 预设（`approval: ask`）一致：越界不是永久拒绝，
而是把决定权交给用户一次。

## 3. 不变的安全底线

权限模式只移动「文件访问范围」和「是否问人」，下面这些在任何模式下都
仍然生效：

- `shell` 的命令白名单：`git / python / python3 / py / pytest / pip / pip3`，
  `shell=False`，`cwd` 固定项目根。
- 高危命令直接拒绝：裸删除命令（`rm/del/rd/...`）、`format`/`shutdown`、
  `git reset --hard`、`git push --force`、`git clean -f`。
- 受保护目录不可写：`.git`、`.agent`、`keeper/`（即使 `full-access`，
  根内的这三个目录仍拒绝写入）。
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
- Web：当前跟随 `KEEPER_PERMISSION_MODE`；设置页尚未接入该开关。
- 任务 / 管理器入口复用同一个 `config.permission_mode`。

## 5. 代码落点

- `keeper/permissions.py`：枚举、别名解析、能力查询、额外可写根
  （`extra_writable_roots`）。
- `keeper/approval.py:review()`：按模式给出 `ALLOW / ASK / DENY`；
  `workspace-write` 根外写返回 `ASK` 并标记 `allow_outside_on_approve`。
- `keeper/tools/fs.py:resolve_path()`：`allow_outside` 只在 full-access
  由工具注入；`extra_roots` 是 workspace-write 的额外可写目录。单次越界
  授权由 `OUTSIDE_WRITE_GRANTED` contextvar / `granted_outside_write()`
  承载。
- `keeper/loop.py:_gate_and_execute()`：审批通过后用
  `granted_outside_write()` 包住该次工具执行。
- `keeper/cli.py:_build_registry()`：把模式翻译成
  `allow_outside` / `extra_roots`。
- `keeper/loop.py`、`keeper/task_runner.py`、`keeper/web/runtime.py`：
  模式随 `AgentLoop` 传递。

## 6. 已知限制

- 越界写的审批是「一次性」的：批准只管当前这次工具调用，下一次越界写
  会重新问。会话级或目录级的持久授权尚未做。
- 跨项目派发（`dispatch`）仍走独立的派发审批，不受该模式影响。
- Web 设置页的权限模式开关已接通（D-031）；切换环境变量只影响没有
  保存过设置页值的入口。
- 审批器（`StdioApprover` / `WebApprover`）现在用于 `workspace-write`
  的根外写；`read-only` 直接 `DENY`，`full-access` 不产生 `ASK`。
