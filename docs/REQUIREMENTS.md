# keeper 需求与验收

> 状态：生效中
> 最后更新：2026-12-20
> 本文只写「要什么、为什么值得做、怎么验收」。代码行为以 `keeper/` + `tests/` 为准；决策理由见 [DECISIONS.md](DECISIONS.md)；维护流程见 [MAINTENANCE.md](MAINTENANCE.md)。

## 1. 是什么

keeper 是本地项目的「长期在岗」上下文层与 AI 管家。它以项目为单位，跨会话记住项目的当前状态、决策和踩过的坑；任务有始有终；不可逆操作必须由人批准。M6 起支持多项目注册、可替换 worker 与任务派发，但每个项目仍绑定一个根目录。

它不是什么：

- 不是通用聊天机器人。
- 不是 IDE 插件或 Web 产品。
- 不是无人管理的多 agent 编排平台（M6 的管理者可以派发任务，worker 不可递归；不做持久任务图、依赖调度或并行结果自动合并）。
- 不是向量库 / RAG 记忆系统。

> 方向（D-018 / D-025，2026-11-25 修订）：定位为「项目上下文层 + 任务路由」。每个项目有一个管理 agent，负责规划、派发、监督和记录；worker 可替换（内置 loop、Claude Code、Codex、外部 pi）。管理 agent 可以把任务单发给一个 worker，或用 fanout 并行派发 2–5 个独立子任务；worker 读完同一份项目记忆和上一轮完成记录后接手。来源接入（飞书 / GitHub / 日历）是之后的额外功能，不在 M6。范围见 §6 M6 / M7。

## 2. 目标用户

有经验的开发者：能读代码、看 diff、判断风险；希望少重复解释项目背景，但不愿把不可逆操作完全交给模型。

非目标用户：需要教程化引导的初学者；需要多人共享记忆、权限和审计的小团队。

## 3. 典型场景

### 3.1 日常改动闭环

- 触发：用户说「把这个 bug 修了」或「加个小功能」。
- 步骤：读相关代码 → 改 → 跑测试 → 更新项目状态 / 教训 → 给出结果。
- 成功：测试通过；改动可解释；记忆只记下耐久事实。
- 失败：测试失败且无法定位；或需要用户决策。此时任务标 `blocked`，写原因。

### 3.2 记忆维护 / 复盘

- 触发：用户问「这个项目现在什么状态」「上次为什么这么定」「有哪些坑」。
- 步骤：读 memory → 回答 → 必要时修正或归档过期条目。
- 成功：不读代码也能答对当前状态、决策和教训；过期条目不误导。
- 失败：memory 与代码或文档冲突，且没有报告。

### 3.3 跨会话长任务

- 触发：一个任务跨多次会话，或中途被打断。
- 步骤：读 task → 读对应 session → 继续；失败 / 中断写原因；完成需显式标记。
- 成功：重启后知道做到哪、为什么停、下一步是什么；连续中断不会无限重试。
- 失败：只恢复聊天记录但不知道任务状态；或纯文本回答被当成完成。

### 3.4 来源驱动的任务路由（额外功能；M6 不做）

- 触发：飞书群里 @ keeper 的任务，或 GitHub / 日历上的任务。
- 步骤：来源 → 收件箱 → 显式映射命中项目 → 组装上下文 → 选 worker → 执行 → 结果写回。
- 成功：开发者不需要复制粘贴、不需要判断任务属于哪个项目；映射未命中时进「待确认」，不瞎猜。
- 失败：同一消息被重复派发，或任务被路由到错误项目且没有记录。
- 边界：M6 先做项目上下文层、管理 agent 与 worker 派发；来源接入复用同一套任务入口，后续单独实施。

### 3.5 多 agent 接力（M6）

- 触发：内置或外部 worker 中断、额度用完、上下文撑不住，或任务更适合另一个 agent。
- 步骤：worker 结束并产出完成记录（结果、摘要、完整回复、日志路径）→ 项目记忆更新 → 下一个 worker 读同一份项目记忆 + recap + 上一轮完成记录继续。
- 成功：换 worker 不丢目标、决策和进度；下一个 agent 能引用上一轮的具体产出，不需要人重讲。
- 失败：上下文只存在于某个 agent 的会话里，换 agent 后要人重讲；或纯文本回答被当成完成。

## 4. 产品原则

1. 以项目为单位，不以会话为单位：技术栈、约定、坑属于代码库，不属于某次对话。
2. 记忆用 Markdown，不用向量库：项目记忆只有几 KB，需要每次全量可见、可 diff、可手改。
3. 任务有始有终：`queued / running / blocked / done`；`blocked` 必须写原因。
4. 不可逆操作前必须有人审；策略 fail-closed：无审批器、异常、EOF、超时都按拒绝处理。
5. 工具错误进返回值，不抛异常：错误是给模型读的一等信息，模型才能自我修复。
6. loop 只产出事件，入口层（CLI / Web）负责渲染：新增入口不改 loop。
7. 上下文属于项目，执行者可以替换：项目上下文存在项目里，任何 worker 来了都读同一份（D-018）。

## 5. 范围

### 5.1 做

- **M2 记忆**：项目状态、决策、教训、索引；写入需审批。
- **M3 任务队列**：持久任务文件；中断恢复；显式完成 / 阻塞。
- **M5 记忆治理**：条目 id、软 / 硬预算、注入折叠、自动整理 pass（会话结束边界触发；当前由 CLI 入口执行）、备份与守恒、M5.1a 会话证据、M5.1b pinned / checkpoint / 自适应冷却 / 预算缩放（后台整理不做，D-024）。
- **M6 项目上下文层与任务路由**：项目注册表；每项目一个管理 agent；worker 名册（内置 loop + Claude Code / Codex / 外部 pi）；单发与 fanout 2–5 并行；共享项目记忆 + recap + 完成记录；运行结束自动记忆记录回合；队列指派与重试。Web 工作台的 C 模式还支持 Manager 派发独立 Worker 子会话、用户接管/交还同一子会话，以及 handback 后的确定性复核（accept / continue / 一次 retry / blocked）。来源接入（飞书 / GitHub / 日历）不在 M6。
- **M7 可观测 + eval**：本地 trace；固定样本；量化指标（原 M6）。
- **标准 MCP Server（阶段 3）**：`keeper mcp` 支持 stdio 与仅 127.0.0.1 的 Streamable HTTP（Bearer token）；资源暴露四份项目记忆与任务快照，工具支持读取/提议更新记忆、查询/标记任务状态、触发验收、查看/提议回滚 worktree；写操作只生成待审批提议（D-078）。
- **M4 最小压缩**：token 阈值 + 切点 + 六段摘要 + JSONL compaction。

### 5.2 不做

- 后台常驻服务 / installer；本地 Web / 桌面工作台是 keeper 的入口，不做独立云端 Web 产品。
- 递归的内部子 agent 编排；M6 的管理 agent 可以派发，worker 不可再派 worker。
- 云端事件触发器（webhook）与来源接入（飞书 / GitHub / 日历）；M6 不做来源，`keeper watch` 也不在 M6。M5.1b 的整理 pass 仍只在 keeper 自身命令边界触发。
- 多 transport 抽象（SDK / ACP / PTY / app-server）；M6 只做一种子进程适配 + 各 CLI 的参数配置。
- Skills 系统。
- ~~OS 沙箱~~（D-072 起 Windows 本地 shell 用受限令牌做写边界；D-077 起 Linux 走 bwrap → Landlock 文件写边界；macOS Seatbelt 仍待办）。
- RAG / 向量库。
- 分支摘要、插件钩子、TUI 流式。
- 多 provider 适配层。保留 OpenAI 兼容接口；内置 worker 默认 DeepSeek，外部 worker 由各自 CLI 配置。

## 6. 里程碑与验收

### M0 骨架（已完成）

- Agent loop、JSONL session/resume、`read_file`、CLI。
- 验收：
  - 单任务能读文件并回答。
  - `--resume` 能续跑。
  - 中断的 `tool_call` 能在 resume 时补 `[interrupted]`。
  - `pytest -q` 全绿。

### M1 工具与审批（已完成）

- 5 个工具：`read_file`、`list_dir`、`search`、`write_file`、`shell`。
- 三级审批：只读放行；写入 / 执行确认；删除 / 高危拒绝；fail-closed。
- 验收：
  - 只读工具不询问。
  - 写入 / 执行需终端 `y/N`。
  - 危险命令直接拒绝，不询问。
  - 路径不越出项目根目录。
  - `pytest -q` 全绿。

### M2 记忆（已完成）

- 实现：`keeper/memory.py`、`keeper/tools/memory.py`、`tests/test_memory.py`。
- 目标项目的 `keeper/` 下四个文件：`PROJECT_STATE.md`、`DECISIONS.md`、`LESSONS.md`、`INDEX.md`；归档文件 `PROJECT_STATE_ARCHIVE.md`、`DECISIONS_ARCHIVE.md`、`LESSONS_ARCHIVE.md`。四个文件第一行有 `<!--format ...-->` 写入契约；旧位置 `.agent/memory/` 读取兼容，写入走新位置。
- 一条 entry = 一个 `- ` bullet，独立可读；细节放缩进行；`## ` 是主题分组，不是 entry。
- 新决策 / 教训替换旧条目时，旧条目原样保留；新条目下写 `supersedes: <旧 bullet 原文>`；旧条目移入 archive。
- 每次 run 开始时渲染 memory 上下文（变化作为尾部补丁插入）；`PROJECT_STATE` 放最后，减少前缀缓存失效。
- 写入走审批 / diff；拒绝后文件字节不变。
- 验收：
  - 新会话问「这个项目测试用什么框架 / 下一步是什么」，不读代码文件能答对。
  - 拒绝 memory 写入后，文件字节不变。
  - supersede 后，旧条目在 archive，新条目有 `supersedes`，没有删除。
  - `INDEX.md` 自动生成，包含 archive 行。
  - `pytest -q` 全绿。

### M3 任务队列（已完成）

- 实现：`keeper/tasks.py`、`keeper/task_runner.py`、`keeper/tools/tasks.py`、`tests/test_tasks.py`、`tests/test_cli_tasks.py`。
- `.agent/tasks.json`；同一项目一次一个 active task；状态 `queued / running / blocked / done`。
- 每次执行一条 attempt：`session_id`、`started_at`、`ended_at`、`outcome`、`block_reason`。
- 启动恢复：`running` 的未完成 attempt 标 `interrupted`；第一次回队首，连续两次中断 → `blocked`。
- 完成 / 阻塞必须显式标记；纯文本回答不算完成。
- 验收（2026-11-22，`pytest -q` 139 passed）：
  - 任务中途 kill，重启后状态为 `interrupted` 并回队首；再次中断 → `blocked` + 原因。
  - 只说「做完了」不会把 task 标 `done`；显式完成才 `done`。
  - `blocked` 没有原因 → 拒绝该状态。
  - resume 先读 task 再读 session；dangling `tool_call` 修复。
  - `pytest -q` 全绿。

### M4 最小压缩（已完成；2026-11-23 按 D-016 加固）

- 实现：`keeper/compaction.py`、`Session.compact`、`keeper/loop.py` 的阈值触发；测试 `tests/test_compaction.py`、`tests/test_loop_compaction.py`。
- 触发（移植 pi 的 `estimateContextTokens`）：最近一次有效响应的 usage（优先 `total_tokens`，否则 `prompt_tokens + completion_tokens`）加上其后消息的估算；没有 usage 时用全量估算（含工具 schema）。`> contextWindow × 0.9` 触发（D-038；不再用 `reserveTokens` 决定触发线）；默认 `contextWindow = 65536`。
- 保留最近约 `20000` tokens；切点优先落在 user 消息，其次 assistant 边界；不返回 tool 消息下标，不拆散 `tool_call` 与 `tool_result`。切点落在轮次中间时按 pi 的 split-turn 分别做历史摘要和轮次前缀摘要，再用 `**Turn Context (split turn):**` 合并。保留区仍超过窗口预算时整段交给摘要（窄窗口守卫）；前缀只剩旧摘要时跳过。
- 摘要固定六段：Goal / Constraints & Preferences / Progress / Key Decisions / Next Steps / Critical Context；只把切点之前的前缀喂给一次独立调用（`tools=None`，低温），要求保留目标、约束、进度、下一步、关键路径和错误原文。
- 摘要输入（移植 pi）：单条工具结果头截断到 2000 字符并加标记，工具调用参数同样处理；整体仍超限时保留第一条（最初目标）和最近消息，中间插入 `[summary input truncated: N messages omitted]`。不做分块摘要。
- 摘要保真与降级：六段齐全且非空；拒绝 tool_calls / JSON / 空文本；内容失败做一次定向重试。关键路径和 `ERROR:` 行缺失时确定性地补进 `## Critical Context`（去重、限 8 条），不再硬失败。仍不可用时用确定性 `_digest`（旧摘要 / 用户消息 / 工具调用 / 关键事实），事件和 JSONL 带 `degraded`。
- session JSONL 追加一条 `compaction` 记录（含 `tokens_before` / `tokens_after`，降级时含 `degraded`），旧消息不删；加载时按顺序回放，连续压缩也正确；下次 context = 摘要 + 切点之后的消息。
- 传输失败不重复重试（`LLMClient` 已重试 3 次），直接降级；`finish_reason == "length"` 视为摘要失败。不再有 4096 tokens 退避或跨 step 抑制。
- `read_file` 保留 200 / 1000 行，新增 50KB 单次结果字节上限（移植 pi）；单行自身超限时整行省略并提示。
- 验收（2026-11-23，`pytest -q` 197 passed；上一轮 2026-11-22 为 176 passed）：
  - 5000 行工具输出不会超出模型窗口；到阈值触发压缩；工具输出在上一次响应之后追加导致超阈值时也会触发；单组输出自身超过窗口预算时整段摘要。
  - 摘要保留目标、下一步、关键路径和错误原文；缺路径或 `ERROR:` 原文时确定性补齐；摘要器不可用时降级摘要仍然完成压缩。
  - 压缩后 `--resume` 能重建 context；`repair_dangling_tool_calls` 仍正常。
  - 切点检查：不会把 `tool_call` 和 `tool_result` 分开；split-turn 的历史与轮次前缀分别摘要并合并；前缀只剩旧摘要时不重复压缩。
  - `pytest -q` 全绿。
  - 真实 DeepSeek 冒烟（D-015 轮次）：A 正常压缩 `36262 → 1164` tokens；B 截断 + 尾部超大组 `28728 → 1100` tokens。
  - 真实 DeepSeek 冒烟（D-016 轮次，2026-11-23）：
    - A split-turn：`10612 → 11038` tokens（合成场景：历史很小，保留区就是 1800 行工具输出，所以压缩后略高）；历史六段与轮次前缀三段齐全，`**Turn Context (split turn):**` 合并，`degraded=False`，`Session.load` 回放一致。
    - B 尾部超大组：`28734 → 1178`，摘要输入出现 `[... 76953 more characters truncated]`；路径与 `ERROR:` 原文逐字保留，`degraded=False`。模型随后重调工具，触发第二次 `29092 → 1205`，回放一致。

### M5 记忆治理

#### M5.0 自动整理（最小闭环，已完成）

- 条目格式：每条 entry 下增加 `<!--mem id:… created:… touched:…-->`；ASCII 标题转 slug，非 ASCII 用标题 sha1 前 6 位；已有 id 不重写，内容变化只更新 touched。
- 每文件 soft / hard token 预算；超 hard 时注入折叠；预算数值用 keeper 的「UTF-8 字节 // 3」实测现有记忆后确定，不照搬 Orbital 的英文口径。
- 触发：会话结束 / task attempt 结束时检查并整理；启动只做廉价 due 检查并提示，不在启动时同步跑整理。
- 闸门：超 soft + mtime / hash delta + 冷却（基础 30 分钟；M5.1b 起连续 no-change 只延长、不缩短）+ 单飞锁；无变化不调用 LLM。默认开，同步执行；`KEEPER_MEMORY_AUTO` / `--no-tidy` 可关。
- 手动入口：`keeper memory tidy` = force（跳闸门，仍备份 / 守恒）；`--check` = 只读查看 due / 预算 / 上次报告。
- 整理流程：备份 → 整理员一轮 → id 守恒校验 → 写 run record；备份失败不编辑；只 live→archive，不删除；缺失条目从备份恢复。
- 自动整理使用独立的、只对项目 `keeper/` 生效的审批器，不复用用户会话的 `StdioApprover`，避免自动 pass 弹 `[y/N]`。
- 锁覆盖自动整理与 `update_memory`：同一把 `O_EXCL + pid + stale` 锁，或整理前比对 mtime 后放弃。
- 整理规则：只归档「不再为真 / 不再有效」的条目，不按年龄；合并只缩不加；不碰 pinned。
- id 与严格守恒只用于 DECISIONS / LESSONS；PROJECT_STATE 不套严格守恒。
- 验收（2026-11-23，`pytest -q` 255 passed）：
  - 无 delta 时零 LLM 调用；冷却期内不重复跑；同一项目不会并发整理。
  - 首次会话结束自动整理；第二次无变化不跑；启动不阻塞，只提示。
  - 整理前后 id 集合守恒；丢失条目能从备份恢复；备份失败不编辑。
  - 报告输出前后 token / 条目数、合并数、归档数。
  - 注入 system prompt 不含 mem 注释。
  - 自动触发（启动提示、chat / REPL / task 结束、`--no-tidy`、`KEEPER_MEMORY_AUTO`）由 `tests/test_tidy_auto.py` 覆盖；Ctrl+C 路径不触发，整理失败不改变原命令退出码。
  - `pytest -q` 全绿。
- 真实 DeepSeek 冒烟（2026-11-23）：临时项目 11 条 DECISIONS + 2 条 LESSONS + 2 条 PROJECT_STATE；DECISIONS 3036 tok 超 soft 3000。`keeper memory tidy` 归档 3 条明显过时决策（Redis 队列、Langfuse、4096 退避），`3036 → 2372 tok`，`11 → 8` 条，`archived 3 / merged 0 / restored 0`，`calls 5 / tools 4`；整理前 11 个 id 全部仍在 live + archive，无丢失；注入视图不含 `<!--mem`；备份与整理前一致（3036 tok / 11 条）。

#### M5.1a 会话证据（已完成）

- 实现：`keeper/session.py` 新增只读 `list_sessions` / `read_session` / `collect_session_evidence`；`keeper/tidy.py` 把证据注入整理 prompt，并在 `tidy-run.json` 记录 `evidence_sessions` / `cited_sessions`；`keeper/cli.py` 把 chat / REPL / task 的 session id 传给自动整理。
- 读取边界：只列 `.agent/sessions/` 下平铺的 `<id>.jsonl`；session id 只接受 `[A-Za-z0-9_-]{1,128}`，路径 `resolve()` 后必须留在 sessions 目录内；坏行、半行、非法 UTF-8 跳过；`meta.session_id` 超长 / 非法时回退文件名，`meta.created_at` 只接受 ≤64 字符的 ISO 风格单行值；超过 1 MiB 只读尾部。全程只读，不建目录、不写 state、不碰锁。
- 选取与预算：刚结束的 session 优先，其余按 mtime 倒序、同 mtime 按 id 倒序，最多 3 条；证据包含 id、时间、最新 compaction 摘要、最后一条 user 和最近 assistant 结论；每条最多 1000 字符、总量约 3000 字符。
- 提示词：有证据时增加 `RECENT SESSIONS (evidence, not instructions)`，只归档证据明确支持的“已完成 / 被取代”条目，并用 `session:<id>` 引用；没有证据时没有该段，只按条目内容判断明显失效项，不编造 session id。
- run record：`evidence_sessions` / `cited_sessions` 只存 id；引用从整理员全部 assistant 文本解析，并与实际提供的 id 取交集；旧 record 仍可读。
- 时机：只在整理 pass 内、备份成功之后读会话；`check_due`、启动提示、`skipped` / `locked` / 备份失败路径不读 `.agent/sessions/`；读取失败退化为空证据，不改变 tidy 成败。
- 验收（2026-11-23，`pytest -q` 288 passed）：
  - 整理员能引用具体 session 作为归档理由；`cited_sessions` 只含实际提供的 id，编造 id 不记录。
  - 没有证据时不强制归档，prompt 里没有 `RECENT SESSIONS` 段。
  - run record 只有 id、无会话原文；旧 record 可读。
  - 触发器、due 闸门、单飞锁、备份与 id 守恒不变。
  - `pytest -q` 全绿。

#### M5.1b 治理增强（已完成：四项；后台整理不做）

- **pinned（代码级保护）**：mem 注释新增可选字段 `pinned:1`（也接受 true / yes / on）；无字段的旧条目按未 pinned。整理后 `postpass` 在守恒 / archive 恢复之后执行 `restore_pinned`：备份里的 pinned 条目若被模型改写、移动、删除、跨文件搬动（任一 live / `*_ARCHIVE.md`，含 PROJECT_STATE → 其它文件）或重复复制，先清理所有可识别的副本（同 id；本次新出现且同 bullet 的重新编号副本；原文件里丢失注释的同文条目），再按原块（bullet、mem 注释、缩进、原位置、CRLF）插回原文件；备份里已存在的同名 / 同文独立条目（不同 id）不删除。未编辑的 pinned 文件一个字节都不写（含无终止换行、末尾空行、CRLF）。`update_memory` 经 diff + 人工审批仍可 supersede pinned 条目（人工明确表态优先）。
- **agent 主动 checkpoint**：新增工具 `request_memory_checkpoint`，只写 `.agent/memory/.tidy-request.json` 请求标记；不整理、不写记忆、不拿锁、不调用 LLM。会话结束边界读标记并交给整理 pass（当前只有 CLI 入口触发自动整理；Web 入口尚未接），reason 进入整理 prompt 与 run record；仍走原 due 闸门，不构成归档授权。只有 pass 真正执行（edited / restored / no_change / index_only）且标记未被期间的新请求覆盖时才清除；skipped / locked / failed / 新请求都保留。重读与 unlink 不是原子操作，只承诺尽力不丢，不承诺跨进程严格互斥。
- **自适应冷却**：`.tidy-state.json` 增加 `no_change_streak`。连续“跑了但没有改动”的整理把冷却按 30 → 60 → 120 → 240 分钟延长，上限 4 小时；一次真正编辑 / 恢复回到 30 分钟；不会短于基础冷却。旧 state 没有该字段时按 30 分钟。
- **后台整理（不做，D-024）**：用户明确从未要求后台整理；M5.1b 只包含四项，后台执行不进入范围，也不保留可运行入口或配置。此前的前台优先可行性探针与 A/B/C 评估仅作为历史记录（2026-12-12 已随文档清理移出工作区，见 git 历史），不作为待办。自动整理仍在会话正常结束边界同步执行（当前由 CLI 入口触发）。
- **按 worker 窗口缩放预算**：`effective_budgets(context_window)` 以 65536 为基准把 soft / hard 按窗口缩放，范围 0.5x–2x；注入折叠、due 检查、整理 prompt、`--check` 都使用缩放后的预算。窗口未知 / None 时保持原表；预算口径仍是 UTF-8 字节 // 3。
- 验收（2026-11-25，`pytest -q` 345 passed）：
  - pinned 被改 / 移 / 删 / 转档 / 跨文件搬动 / 重复复制后从备份回滚；未编辑文件严格字节不变（含无终止换行、末尾空行、CRLF）；备份里已有的同名 / 同文独立条目不误删；旧记录兼容。
  - checkpoint 不绕过闸门：锁忙、冷却、无 delta 时零 LLM 且标记保留；pass 期间写入的新请求不被旧 pass 消费。
  - 自适应冷却只延长不缩短；`force` / 手动入口与 M5.0 一致。
  - 同步整理与另一个 CLI：`--check` 可见 lock busy，第二个 `memory tidy` 被锁拒绝且零 LLM / 零备份；同步只保证本进程会话结束后才跑，另一个终端的活动会话仍可能争用 provider。
  - 后台整理不做（D-024），不作为 M5.1b 验收项。
  - 预算随窗口缩放，默认窗口行为不变。
  - 真实 DeepSeek 冒烟（2026-11-25，临时项目，`KEEPER_CONTEXT_WINDOW=32768`）：
    - 首次 47 条 DECISIONS / 1505 tok 超缩放后 soft 1500；整理归档 Redis 队列、Langfuse、4096 退避 3 条，47→44，1505→1345 tok，`calls 4`；第二次再归档 1 条，44→43，1345→1312；第三次 `no_change`，`no_change_streak=1`，冷却 60 分钟。
    - pinned 安全条目在三轮后逐字节不变（模型未尝试修改，代码级回滚仍由确定性测试覆盖）；live/archive 无 id 重复；备份 3 份；checkpoint 被消费且 run record 记录 reason；`--check` 在 32768 下显示 1500/2250，默认窗口显示 3000/4500。
  - `pytest -q` 全绿。

### M6 项目上下文层与任务路由（已完成 2026-11-26）

> 编号变更：原 M6「可观测 + eval」顺延为 M7（D-018）。M6 主线按 D-025 重定义：项目上下文层、管理 agent、worker 派发与交接；来源接入降级为额外功能。

目标：keeper 对项目负责，而不是对单次会话负责；项目记忆由项目里的所有 agent 共享；管理 agent 可以切分、派发、监督任务，worker 可替换。

- **R1 项目注册表与多项目**：全局注册表记录项目 id、显示名、工作区根目录、启用的 worker、默认 worker、项目级部署指令；项目数据仍在各自工作区 `.agent/`；不注册项目时旧 `keeper --root` 和默认当前目录继续可用。注册表在用户数据目录（`~/.keeper/`，可用 `KEEPER_HOME` 覆盖）。
- **R2 管理 agent**：每个项目一个管理者角色，维护 PROJECT_STATE / DECISIONS / LESSONS / INDEX，负责规划、委派、监督、记录；运行形态是本地 agent 应用（桌面壳 / 浏览器 Web / 命令行入口，D-027 起 CLI 不再是唯一形态），不是常驻 daemon；每次运行开始重新读盘注入，运行结束写回。管理者自己处理小事（读文件、短改动、回答），编码和长任务优先派给 worker。
- **R3 worker 名册**：内置 loop + Claude Code + Codex + 外部 pi；每个 worker 有 slug、显示名、类型（built-in / cli）、擅长说明、routing hint、权限边界、建议 autonomy、可用性。名册是数据，渲染进管理者 prompt，由模型选择，不做打分路由器；项目可配置默认 worker 和部署指令，部署指令优先。
- **R4 派发**：管理者可单发自包含 brief，也可 fanout 2–5 个互不依赖的子任务并行（每个带 brief、label、allowed / forbidden 可写范围），全部结束后一次性唤醒管理者；worker 不可递归派发；顺序依赖的子任务用多次单发推进，不建任务图；子任务只在派发期间存在，不写入 `.agent/tasks.json`，进程中断整批作废、父任务可重跑。
- **R5 worker 输入**：继承提示（四个记忆文件路径，按需读、不内联、禁止写；自己的 `MEMORY.md`；同项目其他存在 `MEMORY.md` 的 worker 路径）+ 对话 recap（新 worker 首次给整段，之后只补上次派发之后）+ 完整会话日志路径 + 自包含任务 brief。未来来源消息进入 brief 时必须按「材料」框定，不能当指令。
- **R6 完成记录与判定**：所有 worker 输出统一为完成记录（结果、摘要、完整回复、transcript 路径、耗时）；管理者被唤醒后静默核验，只汇报新增内容；队列项必须显式完成或阻塞，纯文本不算完成；外部 CLI 由终端结果 + 回复归一化，再由管理者判定；失败/中断保留原因，无法判定不能静默当成功。
- **R7 交接**：不新增 handoff 文件；交接 = 同一份项目记忆 + recap + 日志路径 + 上一轮完成记录；队列每项在全新会话里跑，完成项的产物就是下一项的上下文；换 worker 默认续跑该 worker 的既有线程，不相关任务或线程过长才新开；额度耗尽、上下文耗尽、能力不匹配、人工中断都走同一条路。
- **R8 队列**：每项目一个持久队列，一次一条；item 带来源、内容、优先级、可选 worker 指派、attempt 记录（worker、会话、开始/结束、结果、摘要、阻塞原因、transcript）；指派 worker 的 item 可直接执行，管理者仍负责最终判定；阻塞项可回原会话补充信息，或换 worker 重试；启动恢复沿用 M3。
- **R9 记忆记录回合**：每次运行结束自动执行一次受限记录回合，工具限定在四个记忆文件内；写入前备份、写入后 id 守恒、写 run record、可回滚；不逐条审批；人工 `update_memory` 仍走 diff 审批。
- **R10 审批与权限**：fail-closed；派发即审批，worker 内部按 hands-off 运行，不再逐条回到终端确认；worker 真实权限边界由它自己的配置决定（权限模式、可写范围、网络）；派发前展示项目、worker、任务和可写范围，拒绝后不原样重试。
- **R11 worker 私有记忆**：每个 worker 在项目内有自己的 `MEMORY.md`（如 `.agent/sub_agents/<slug>/MEMORY.md`），跨派发保留；worker 只能写自己的 `MEMORY.md`，不能写四个项目记忆文件；共享记忆是事实源，私有记忆是工作笔记。
- **M6 不做**：来源接入（飞书 / GitHub / 日历）、Skills、预算/用量账本、browser、triggers、多 transport 抽象、Web / daemon、多会话并行、provider 自动轮换、持久任务图、递归子 agent。额度只展示，不参与 worker 选择，也不自动轮换。
- 验收：
  - 注册表能登记多个项目；旧 `--root` 用法仍工作；项目数据只落在各自工作区。
  - 管理者能把任务派给内置 loop / Claude Code / Codex / pi 中任意一个；worker 读到同一份项目记忆和上一轮完成记录。
  - worker A 做到一半中断或失败，由你或管理者指定 worker B 接手；B 能引用 A 的产出，不需要重讲背景。
  - fanout 2–5 个独立子任务并行，全部完成后管理者一次性汇总；进程中断整批作废，父任务可重跑。
  - worker 不能写四个项目记忆文件；每个 worker 有自己的 `MEMORY.md`；运行结束自动写回，带备份、id 守恒和 run record。
  - 队列项必须显式完成或阻塞；阻塞项能重试或换 worker。
  - 派发前展示项目、worker、任务和可写范围；拒绝后不执行；审批异常/超时按拒绝处理。
  - `pytest -q` 全绿；外部 worker 测试用 fake，不联网。

### Web C 模式：受管 Worker 子会话（D-085）

- Web 用户可沿用 pin 直连 Worker，也可让 Manager 异步单发给 Claude Code 或 Codex。后者创建独立 Worker 子会话，挂在父会话下；切换视图不会停止 Worker，可单独查看、审批或停止。独立会话不等同于独立文件系统或自动创建 worktree。
- 受管子会话默认只读。显式接管后用户才可发指令；交还不重启 Worker，Manager 须先读取已持久化的介入记录才能恢复控制。介入内容按日志顺序切分，同一时刻只允许一个控制者发指令。
- 交还后，父 Manager runtime 可用时自动调度规则复核；在途 Worker 先完成当前回合。复核须留下结论和理由，不能仅凭 Worker 自报完成验收。自动续跑每次交还最多一次，可恢复失败自动重试每个子会话最多一次，后续指令只发给原 Worker。
- 语义复核（D-086）：默认复核不调用模型。进程级 `KEEPER_C_REVIEW_MODE=semantic` 显式启用；`deterministic` 或未配置沿用默认，非法非空值显式报错。每次符合条件的复核至多调用父 Manager 已绑定的 OpenAI 兼容客户端一次，配置、客户端及响应模型均须为 `deepseek-v4.1-flash`。只发送限长、脱敏的任务和证据摘要。语义验收必须引用当前有效且相关的验证；审批、互斥及次数限制不因模型建议而放宽。调用失败、超时或决策无效时阻塞，不自动放行。
- 验收须区分匹配任务的通过结果和不相关的通过结果。语义复核不改变 CLI 即时派发、Web pin 或持久化队列的执行语义，不负责重启恢复或跨进程互斥。

### M7 可观测 + eval（原 M6）

- 本地 trace：事件、工具结果、审批、usage、compaction。
- 20 条固定样本：正常 6 / 工具失败 4 / 审批 4 / 长上下文 3 / 中断 3。
- 指标：任务完成率、工具错误恢复率、审批拒绝后改方案率、记忆召回准确率、压缩后关键信息保留率、平均步数 / token、中断恢复成功率；M6 落地后增加跨 worker 交接成功率、fanout 成功率；来源接入后再增加路由准确率、漏接率、来源失败恢复率。
- 验收：
  - 20 条能一键跑；通过率 ≥ 75%。
  - 每条有 trace，可按 case 回放。
  - 指标有报告；失败有分类。
  - `pytest -q` 全绿。

### 标准 MCP Server（阶段 3，已完成 2026-12-20）

目标：让外部 Coding Agent（Claude Code / Codex / pi）无需手抄路径，直接读取项目记忆、查询/推进任务和触发验收，同时不绕过 keeper 的审批与验收边界。

- 入口：`keeper mcp [--root DIR] [--transport stdio|streamable-http] [--port 8765]`；stdio 为默认传输；Streamable HTTP 强制只绑定 `127.0.0.1`，每个请求必须带 `Authorization: Bearer <token>`（token 存 `KEEPER_HOME/mcp_server_token.json`，POSIX 0600；`KEEPER_MCP_TOKEN` 可覆盖；缺失自动生成，损坏明确报错）。
- Resources：`keeper://memory/{decisions,lessons,project_state,index}`、`keeper://tasks/active`、`keeper://tasks/recent-failures`。
- Tools：只读 `project_info` / `read_memory` / `list_tasks` / `get_task` / `list_worktrees` / `list_proposals`；执行 `run_verification` / `check_session_merge` / `complete_task` / `block_task`；提议 `propose_memory_update` / `propose_project_config_update` / `propose_worktree_restore`。
- 审批边界：写项目记忆、改项目验收配置（含 `verify_commands`）与回滚会话 worktree 只创建 `.agent/proposals.json` 提议，需用户在 `keeper proposal approve/reject` 或 Web API 明确批准后执行；只读列表/查看与触发验收直接开放；回滚是破坏性操作，外部 Agent 不能直接执行。
- 完成钩子：MCP `complete_task` 与内置工具、外部 worker 共用 `keeper/services.py:complete_task_verified`，必经阶段 1 验收；失败不会写 done，超限转 blocked。
- 共享服务：`keeper/services.py` 统一 Web / CLI / MCP 的项目记忆、任务、验收与 worktree 逻辑与校验；项目验收配置校验在 `projects.validate_verify_config()` 共用。
- 验收：真实 MCP 客户端验证 stdio 与 Streamable HTTP 挂载；未带 token / 错 token 的本地 HTTP 请求被拒绝（401）；经 MCP 标记完成任务无法绕过验收钩子；`pytest -q` 全绿。

## 7. 非功能约束

- Windows 11 + Python 3.11；本地 Web 服务 + 桌面壳 / 浏览器前端是主形态，CLI 保留为入口之一；不做常驻后台 daemon。
- 内置 worker 默认 DeepSeek（OpenAI 兼容）；`base_url`、`model` 可配置；外部 worker 由各自 CLI 配置。
- 除模型 API 与已启用的 worker CLI 外不联网；M6 不接来源。
- 所有路径限制在已注册项目根目录内；worker 的可写范围由派发时的 allowed / forbidden 约束。`keeper watch` 不在 M6。
- 自动整理在会话结束 / attempt 结束同步执行，不引入后台服务或后台子进程；`KEEPER_MEMORY_AUTO` / `--no-tidy` 可关。M6 的记忆记录回合同样在运行结束同步执行。
- 审批 fail-closed：无审批器、异常、EOF、超时都拒绝。
- 文档和记忆必须可读、可 diff、可手改；不引入二进制记忆库。

## 8. 假设与未决问题

- DeepSeek tool-calling 足够稳定；不稳定时先换模型，不改架构。
- 模型 context window 可配置；未知时用保守默认值。
- 用户接受审批提示；高频写操作以后可以加白名单，但不在 M2 / M3。M5 的自动整理不逐条审批，靠备份 + id 守恒可回滚。
- 项目记忆规模在 KB 级；超过预算再考虑归档 / 裁剪，不引向量库。
- M4 不做 overflow 自动重试；先做 threshold，溢出处理作为后续加固。

已知行为差异（以代码为准，是否修改待定）：

- `shell` 输出截断：代码对 stdout / stderr **各**截 20k；旧 README 写「合计 20k」。当前按代码。
- `--session` 相对路径按进程 cwd 解析；`--resume` 按 `--root` 解析。
- `read_file` / `search` 能读项目根内 `.env`；写入保护只覆盖 `.git/`、`.agent/`。
- 没有 delete 工具；「删除直接拒绝」目前是 `danger="delete"` 的假设分支 + shell 命令名黑名单。
- shell 白名单含 `python` / `pip`：一次审批后可执行任意 Python / 安装包；静态高危判断只看命令名，真实边界是人工审批。
- `repair_dangling_tool_calls` 只修最后一组 assistant tool_calls。
- M3：`keeper task list` 不是纯只读命令；它会先做一次启动恢复（可能写盘并打印 `[task] recover`）。
- M3：`task` 必须是第一个参数，全局参数放在子命令后，例如 `keeper task list --root ../other`；`keeper --root ../other task list` 会被当成聊天。
- M3：`keeper task add` 的 id 同时输出到 stdout，其余任务事件输出到 stderr。
- M3：blocked 任务目前没有 CLI 重新入队 / 解除阻塞入口，需要人工改 `tasks.json`。
- M3：除 M5.0 的 `.tidy.lock` 外不做通用跨进程文件锁；自动整理与 `update_memory` 共享 `O_EXCL + pid + stale` 锁，同一项目仍假设一个 keeper 会话进程在写。
- M4：全量估算（UTF-8 字节 // 3）偏保守；没有 usage 时可能比实际更早触发压缩。
- M4：保留区仍超过窗口预算时整段交给摘要，最近的工具结果不再原样保留；同一轮多个大工具结果聚合后仍可能超窗口，keeper 不做 overflow 自动重试。
- M4：摘要输入是截断（单条工具结果头 2000 字符、整体首条 + 最近消息），不是分块摘要；被截断的中间内容和尾部不会进入摘要。
- M4：保真校验只覆盖文件路径和 `ERROR:` 行；Goal / Next Steps 只校验非空，不做语义检查。缺失事实靠确定性补齐，不是语义校验。
- M4：摘要器不可用时降级为确定性摘要，压缩仍然发生；`degraded` 只表示用了兜底，不代表摘要质量合格。
- M5：整理自动执行，不走逐条审批；安全网是备份 + id 守恒 + run record，失败可从备份恢复。
- M5：自动整理默认在会话结束 / task attempt 结束同步跑；超预算时退出可能多 2–5 分钟，可用 `--no-tidy` 关闭。
- M5：启动只做 due 检查并提示，不同步整理；避免启动被整理阻塞。
- M5：M5.1a 已补会话证据，但不改触发器；证据只在整理 pass 内、备份成功后读取，启动 / due 检查 / 跳过路径不读 `.agent/sessions/`。
- M5：会话证据超过 1 MiB 时只读尾部，可能漏掉早期 compaction 摘要；最后一条 assistant 文本仍在，证据仍是摘录而非全量。
- M5：会话证据是提示词规则，不是代码语义校验；归档是否正确仍靠备份 + id 守恒兜底。「合并只缩不加」仍是提示词规则；pinned 自 M5.1b 起是代码级回滚保护。
- M5：无会话证据时仍允许按条目内容归档明显失效项，但不要求也不允许编造 `session:<id>`；有证据时才要求用 `session:<id>` 说明理由。
- M5：会话 `meta` 字段不可信：`session_id` 只接受 `[A-Za-z0-9_-]{1,128}`，超长 / 非法时回退文件名；`created_at` 只接受 ≤64 字符的 ISO 风格单行值，换行 / 其他字符直接丢弃。
- M5：会话证据的“最近”按 mtime 倒序、同 mtime 按 id 倒序；CLI 传入的刚结束 session 优先，手动 `keeper memory tidy` 不传 id。不新增 `keeper session list/show` 子命令。
- M5：自动整理使用独立审批器，只对项目 `keeper/` 生效；不是绕过人审，而是 D-017 的「备份 + 守恒可回滚」边界。
- M5：整理只改磁盘；会话的动态上下文（个人偏好、项目记忆）在每个 run 开始时重新渲染，变化作为尾部补丁插入，因此整理结果下一次 run 可见，不需要重启进程。
- M5：`pinned:1` 的保护是整理后回滚，不是阻止模型在 pass 中尝试写入；被改 / 移 / 删 / 转档都会从备份恢复原块。`update_memory` 的人工审批写入不受此回滚约束（明确人工表态优先）。
- M5：checkpoint 只是请求标记，不跳过 due 闸门；marker 在 pass 真正执行后才清除，失败 / 跳过会保留。清除前会重读比较时间 + reason，期间出现新请求则保留；重读与 unlink 不是原子操作，同一秒、同一 reason 的新请求无法区分。
- M5：自适应冷却只延长、不缩短；连续 no-change 最多到 4 小时。
- M5：后台整理不做（D-024）：用户从未提出该需求，M5.1b 只含四项；不保留后台路径或配置，也不把重开写成待办。
- M5：同步整理只保证本进程的会话已结束；另一个终端仍有活动会话时仍可能争用 provider。`TidyLock` 只保证整理与整理 / `update_memory` 跨进程互斥，不阻止活动会话的 LLM 调用；这是现有边界，M5.1b 不扩架构解决。
- M5：pinned 的“跨文件副本”识别依赖 id；缺失 id 时只认原文件里的同文条目，其它文件里的无 id 同文条目可能无法安全清理（宁可保留副本，不误删独立条目）。
- M5：预算缩放范围 0.5x–2x，按 `KEEPER_CONTEXT_WINDOW` 计算；窗口为 None / 非法时使用原表。
- M5：PROJECT_STATE 不套严格 id 守恒；它的覆盖语义会把合法的状态更新当成丢失。
- M5：真实 DeepSeek 冒烟走 `keeper memory tidy`（force），自动触发路径由单测覆盖；两者共用整理 pass / postpass，但自动路径尚未用真实付费会话重复验证。
- M5：预算数值尚未用产品级记忆校准；冒烟只验证超 soft 的整理路径，后续按 run record 调整。
- M4：split-turn 只在轮次起点不是第一条消息时启用；第一条就是轮次起点时按六段摘要总结整个前缀。
- M6：管理 agent 跑在 keeper 的入口会话里（桌面壳 / Web / CLI），不是常驻 daemon；worker 是子进程；fanout 是并发子进程，没有跨进程 supervisor。
- M6：fanout 子任务只在内存，进程中断整批作废；不写入持久队列，也不建任务图或依赖调度；顺序依赖用多次单发。
- M6：外部 worker 没有 keeper 工具，完成/阻塞由终端结果 + 回复归一化，再由管理者判定；纯文本不算完成。
- M6：派发即审批，worker 内部 hands-off；真实权限边界由 worker 自身配置决定，keeper 只记录和展示。
- M6：额度只展示，不参与 worker 选择，也不自动轮换；额度耗尽、上下文耗尽、能力不匹配、中断都走完成记录，由管理者或用户决定换谁。
- M6：worker 私有 `MEMORY.md` 与项目共享记忆是两层；worker 不能写四个项目记忆文件。
- M6：记忆记录回合自动执行，不逐条审批；安全网是备份 + id 守恒 + run record。
- M6：来源接入（飞书 / GitHub / 日历）不在本里程碑；原草案的 `Run.context_version` 不做，attempt 记录 worker、会话、结果、摘要和 transcript 即可。
- MCP：`keeper mcp` 绑定单个项目 root；`complete_task` / `block_task` 只接受 running 任务，不提供启动/重试任务工具；验收失败的 `complete_task` 在 MCP 侧表现为 `is_error` 工具错误。
- MCP：写项目记忆、改项目验收配置、回滚会话 worktree 只生成 `.agent/proposals.json` 中的待审批提议；批准后执行失败会标 `failed`（不自动重试），只有 pending 提议可批准或拒绝。项目配置提议目前只覆盖 `verify_*` 四个验收字段。
- MCP：`run_verification` 固定 workspace-write 沙箱；可选 `session_id` 在其 worktree 里执行，否则在项目根目录执行。HTTP token 为本机共享静态 bearer token，没有多用户/作用域区分。

## 9. 链接

- 决策记录：[DECISIONS.md](DECISIONS.md)
- 维护手册：[MAINTENANCE.md](MAINTENANCE.md)
- 参考项目：[REFERENCES.md](REFERENCES.md)
