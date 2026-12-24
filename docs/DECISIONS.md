# keeper 决策记录

> 状态：生效中
> 最后更新：2026-12-20
> 规则：只追加；不改旧条目；被取代的条目保留，状态写 `superseded by D-xxx`。
> 新条目格式：日期 / 背景 / 选项 / 结论 / 理由 / 影响 / 取代关系 / 链接。
>
> 说明：文中提到的 `*.local.md`、`HANDOFF`、`docs/UI_*`、`docs/local/license-audit/` 等是开发期内部记录，位于 `docs/local/` 且不随仓库发布；这些引用用于追溯当时的实现过程，对应代码与测试均在本仓库中。

## 索引

| ID | 日期 | 决策 | 状态 |
|---|---|---|---|
| D-001 | 2026-11-22 | 定位与叙事：项目管家 | superseded in part by D-018（定位细化） |
| D-002 | 2026-11-22 | 目标用户、场景、成功标准 | accepted |
| D-003 | 2026-11-22 | CLI + DeepSeek | accepted |
| D-004 | 2026-11-22 | 范围：M2+M3+M5，M4 最小压缩 | superseded in part by D-018（多 agent / 触发器取舍） |
| D-005 | 2026-11-22 | 记忆模型：Orbital 四角色 | accepted |
| D-006 | 2026-11-22 | 任务模型：Orbital 队列 + pi-agent 原则 | accepted |
| D-007 | 2026-11-22 | 压缩：pi-agent 阈值 + 六段摘要 | accepted |
| D-008 | 2026-11-22 | 可观测 / eval：本地优先 | superseded in part by D-017 |
| D-009 | 2026-11-22 | 维护规则：docs 事实源，memory 指针 | accepted |
| D-010 | 2026-11-22 | Claude memory 迁移：8 → 5 | accepted |
| D-011 | 2026-11-22 | 参考项目与许可证边界 | accepted |
| D-012 | 2026-11-22 | M2 实现：section 消歧、INDEX 格式、写入顺序与换行 | accepted |
| D-013 | 2026-11-22 | M3 实现：恢复入口、启动前失败、显式完成与队列位置 | accepted |
| D-014 | 2026-11-22 | M4 实现：阈值口径、切点、摘要消息与 JSONL 回放 | accepted |
| D-015 | 2026-11-22 | M4 加固：超大尾部输出、摘要输入截断、重试抑制与保真校验 | superseded in part by D-016 |
| D-016 | 2026-11-23 | M4.1 加固：pi 口径、split-turn、摘要降级与窗口守卫 | accepted |
| D-017 | 2026-11-23 | M5 记忆治理；M6 承接可观测 / eval；取消 Langfuse | superseded in part by D-018（M6 编号与顺延）、D-019（M5.0 / M5.1b 顺序） |
| D-018 | 2026-11-23 | 定位扩展：项目上下文层 + 任务路由；M5 后实施 | accepted |
| D-019 | 2026-11-23 | M5.0 改为自动整理；手动入口降级为强制 / 调试 | accepted; superseded in part by D-022（M5.1b 增强） |
| D-020 | 2026-11-23 | M5.0 实现：id / 预算 / 闸门 / 锁 / 整理 pass / 自动触发 | accepted; superseded in part by D-022（pinned / 冷却 / 后台 / 预算缩放） |
| D-021 | 2026-11-23 | M5.1a 实现：只读会话证据、引用与 run record 加法字段 | accepted |
| D-022 | 2026-11-25 | M5.1b 实现：pinned 回滚、checkpoint、自适应冷却、预算缩放（后台不做） | accepted; background dropped by D-024 |
| D-023 | 2026-11-25 | M5.1b 按四项结项；后台执行延期，保留同步整理 | superseded in part by D-024（后台整理改为不做） |
| D-024 | 2026-11-25 | 后台整理不做；M5.1b 只含四项 | accepted |
| D-025 | 2026-11-25 | M6 重定义：项目管理 agent + worker 派发 + 共享上下文 | accepted; Web / daemon 边界由 D-027 取代；多会话并行由 D-046 放回 |
| D-026 | 2026-11-27 | 增加 Anthropic Messages 协议支持（`KEEPER_PROVIDER`） | accepted |
| D-027 | 2026-12-02 | 定位重定：keeper 是用户个人版的 Orbital | accepted；多会话并行由 D-046 放回范围 |
| D-028 | 2026-12-04 | Layer-1 记忆对齐 Orbital：keeper/ 目录、format 头、按 run 刷新 | accepted；注入形态 / 折叠策略待定 |
| D-029 | 2026-12-04 | 删除设置页「用户记忆」 | accepted |
| D-030 | 2026-12-04 | 模型服务：凭据卡存储、4 个提供方与运行时接线 | accepted |
| D-031 | 2026-12-05 | 删除安全模式；输入区权限选择器改接全局 permission_mode；清空项目设置「限制」组 | accepted |
| D-032 | 2026-12-05 | workspace-write 越界写改为一次性审批；放宽可写范围到临时目录与额外根 | accepted |
| D-033 | 2026-12-05 | 删除全局设置页的 Agent 权限项；只保留输入区选择器 | accepted |
| D-034 | 2026-12-05 | 权限档位显示名由「工作区内写」改为「项目内写」 | accepted |
| D-035 | 2026-12-05 | 自定义提供商补齐服务商 ID、显示名称与协议 | accepted |
| D-036 | 2026-12-05 | 四种协议全部接通：OpenAI Chat Completions / Responses / Anthropic / Gemini | accepted |
| D-037 | 2026-12-05 | 模型上下文窗口挂到凭据卡，卡片优先于 env / 默认值 | accepted |
| D-038 | 2026-12-05 | 压缩在窗口 90% 触发；70% 弹提醒（/new、/compact、忽略） | accepted |
| D-039 | 2026-12-05 | 子 agent「未安装」卡片接真实检测与 locate | accepted |
| D-040 | 2026-12-05 | 全局设置 Skills 接真：全局目录 + home CLI 技能只读列出 + 开关注入管理者上下文 | accepted |
| D-041 | 2026-12-05 | 手机访问走 Tailscale，不做局域网直连与自建中继 | accepted |
| D-042 | 2026-12-05 | 子 agent 模型列表改实时探测，失败降级静态表 | accepted |
| D-043 | 2026-12-06 | 工具层补齐忽略规则、文件名查找与局部编辑 | accepted |
| D-044 | 2026-12-06 | read_file 大文件流式分段，write_file 改原子写 | accepted |
| D-045 | 2026-12-06 | MCP 连接器接真：远程 MCP 服务器、按项目启用、工具反射进管理者会话 | accepted |
| D-046 | 2026-12-06 | 多会话并行放回范围：每会话一个 runtime | accepted |
| D-047 | 2026-12-06 | 会话 pin 语义：pinned_target 是路由状态 | accepted |
| D-048 | 2026-12-06 | user_pinned 直连回合的记忆记录照 Orbital 路径 | accepted |
| D-049 | 2026-12-06 | 执行中审批与中断：permission_request 事件 + interrupt | accepted |
| D-050 | 2026-12-06 | 任务队列照 Orbital：任务只带 agent / priority / review，模型与权限跟 agent 设置 | accepted |
| D-051 | 2026-12-07 | 子 agent 可用性/额度探测与 pin 路由换执行体 | accepted；执行体模型由 D-052 取代 |
| D-052 | 2026-12-07 | 会话模型照 Orbital：管理者与 worker 同会话并存，pin 只路由 | accepted |
| D-053 | 2026-12-07 | 删除项目目标/项目规则；项目路由规则落盘并注入管理者上下文 | accepted |
| D-054 | 2026-12-07 | 项目级 Skills：项目 keeper/skills、目录/上传/删除、/ 目录与注入 | accepted |
| D-055 | 2026-12-07 | 项目删除/排序、文件 reveal/open-in-browser/upload 接真；删除项目只清 `.agent/` | accepted |
| D-056 | 2026-12-07 | MCP 连接器补齐 stdio / SSE / 静态请求头 / OAuth 2.1；agent-held 接真 | accepted |
| D-057 | 2026-12-07 | 会话内 `/tree`：message / compaction 带 id + parent_id，leaf 指针与分支回放照 pi | accepted |
| D-058 | 2026-12-08 | 消息级回滚菜单：fork / rewind code / 两者；文件历史接真（U8） | accepted |
| D-059 | 2026-12-08 | pin 切换交接：按 agent 水位线的 recap + 原生线程按 agent 隔离 | accepted |
| D-060 | 2026-12-09 | 跨会话检索：list_sessions / read_session | accepted |
| D-061 | 2026-12-09 | 会话级 git worktree：每条会话独立工作目录 | accepted |
| D-062 | 2026-12-10 | 项目级记忆目录（memory_root）：记忆与项目技能可落仓库外 | accepted |
| D-063 | 2026-12-10 | 概览改为项目用量页；任务卡打开执行会话 + 实时进度 | accepted |
| D-064 | 2026-12-12 | 文档梳理：删除过期实现记录与开发期一次性产物 | accepted |
| D-065 | 2026-12-14 | workspace-write 下 shell 改为逐次审批 | accepted |
| D-066 | 2026-12-14 | 直接拒绝 git 的持久化入口（config / -c / exec-path / hook 安装） | accepted |
| D-067 | 2026-12-14 | Web 审批加超时：超时按拒绝，迟到批准 no-op | accepted |
| D-068 | 2026-12-14 | 拒绝 git 的跨仓库重定向（-C / --git-dir / --work-tree 指向项目外） | accepted |
| D-069 | 2026-12-14 | 校验 git clone / init / worktree 的写目标路径 | accepted |
| D-070 | 2026-12-14 | 校验 git submodule add 的子模块路径 | accepted |
| D-071 | 2026-12-14 | 校验 .gitmodules 里的 path（含递归嵌套） | accepted |
| D-072 | 2026-12-14 | Windows 本地 shell 接入受限令牌写边界 | accepted |
| D-073 | 2026-12-14 | Windows 作业对象补内存 / 进程数 / CPU 限额 | accepted |
| D-074 | 2026-12-14 | worktree 状态还原：显式丢弃会话 worktree | accepted |
| D-075 | 2026-12-14 | 云端任务容器加固与资源上限 | accepted |
| D-076 | 2026-12-16 | 模型窗口自动推断；分支树扁平化与去工具噪声 | accepted |
| D-077 | 2026-12-20 | 拆出 confine 适配层；Linux 接入 bwrap → Landlock 执行链 | accepted |
| D-078 | 2026-12-20 | 暴露 keeper 标准 MCP Server（stdio / Streamable HTTP、提议审批与验收钩子） | accepted |
| D-079 | 2026-12-23 | 拦截 git 的环境变量 / env 包装重定向（GIT_DIR、GIT_WORK_TREE、env -C） | accepted |
| D-080 | 2026-12-23 | 受管 worktree 创建即加 git worktree lock，删除前 unlock | accepted |
| D-081 | 2026-12-23 | 隔离会话（worktree）写越界直接拒绝；`KEEPER_WORKTREE_STRICT` 可关 | accepted |
| D-082 | 2026-12-23 | 受管 worktree 定时清扫；子模块状态纳入删除前脏检查 | accepted |
| D-083 | 2026-12-23 | 合并前集成检查：临时 worktree 合入目标分支并跑验收，证据进会话 meta | accepted |
| D-084 | 2026-12-23 | 合并检查接入 Web 前端菜单/结果对话框与 MCP `check_session_merge` 工具 | accepted |
| D-085 | 2026-12-24 | Web C 模式：Worker 子会话的接管、交还与规则复核 | accepted |
| D-086 | 2026-12-24 | Web C 模式：Manager 语义复核（默认关闭） | accepted |

## D-001 定位与叙事：项目管家

- 日期：2026-11-22
- 状态：superseded in part by D-018（定位细化为项目上下文层 + 任务路由）
- 背景：简历项目需要和通用 coding agent、聊天记忆工具区分。
- 选项：
  - 通用 coding agent。
  - 项目记忆库。
  - 项目管家：跨会话记忆 + 任务闭环 + 人审边界。
- 结论：采用「项目管家」。
- 理由：三个差异点都能演示，也都能被面试追问；比「又一个 agent loop」更有辨识度。
- 影响：README、REQUIREMENTS、面试叙事统一用这个词；功能取舍优先服务这三个点。
- 取代：无。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md)

## D-002 目标用户、场景、成功标准

- 日期：2026-11-22
- 状态：accepted
- 背景：需要决定为谁优化默认体验。
- 选项：
  - 有经验的开发者。
  - 同类学生 / 初学者。
  - 小团队。
- 结论：
  - 目标用户：有经验的开发者。
  - 三个场景：日常改动闭环、记忆维护 / 复盘、跨会话长任务。
  - 成功标准：可演示闭环 + 20 条 eval + 架构质量。
- 理由：有经验的开发者能读 diff、判断风险，不需要教程化引导；三个场景覆盖「记忆、任务、人审」。
- 影响：放弃「接手陌生项目」作为前三场景；不做新手引导；记忆必须可检查，任务必须可续。
- 取代：无。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md)

## D-003 CLI + DeepSeek

- 日期：2026-11-22
- 状态：accepted
- 背景：形态和模型决定工期与演示方式。
- 选项：
  - CLI + DeepSeek。
  - CLI + 多 provider。
  - CLI + 本地模型。
  - Web + CLI。
- 结论：CLI + DeepSeek（OpenAI 兼容接口）。
- 理由：最快做出完整闭环；OpenAI 兼容层保留换模型能力；Web 会挤压 M2–M5 的核心功能。
- 影响：所有入口和渲染围绕 CLI；不写前端；模型只通过 `KEEPER_BASE_URL` / `KEEPER_MODEL` 配置。
- 取代：无。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md)

## D-004 范围：M2+M3+M5，M4 最小压缩

- 日期：2026-11-22
- 状态：superseded in part by D-018（多 agent / 触发器取舍）
- 背景：M0 / M1 已完成，需要决定后续投入。
- 选项：
  - 全做 M2–M5。
  - 只做 M2+M3。
  - 只做 M2。
  - M2+M3+M5，M4 最小压缩。
- 结论：M2+M3+M5；M4 只做最小压缩。
- 理由：记忆、任务、可观测 / eval 是简历差异点；压缩只需要保证长任务不炸上下文。
- 影响：
  - 做：M2 记忆、M3 任务队列、M5 本地 trace + eval。
  - 砍：Web、多 agent、触发器、Skills、OS 沙箱、RAG。
  - M4 不做：分支摘要、插件钩子、overflow 自动重试、TUI 流式。
- 取代：无。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md)

## D-005 记忆模型：Orbital 四角色

- 日期：2026-11-22
- 状态：accepted
- 背景：需要决定项目记忆的结构、写入方式和过期处理。
- 选项：
  - 3 个 Markdown。
  - 4 个 Markdown（状态 / 决策 / 教训 / 索引）。
  - 1 个 `PROJECT.md` 分节。
  - 事件日志 + 派生摘要。
- 结论：借鉴 Orbital 的四角色：
  - `PROJECT_STATE.md`：现在为真；覆盖旧行，不写 dated history。
  - `DECISIONS.md`：选了什么 + 为什么；被取代的旧条目移 archive。
  - `LESSONS.md`：可复用规则、踩过的坑；不适用时移 archive。
  - `INDEX.md`：只做导航；自动生成，不手维护。
- 格式：一条 entry = 一个 `- ` bullet；细节缩进；`## ` 分组；替换时写 `supersedes: <旧 bullet 原文>`，旧条目移 `*_ARCHIVE.md`，不删除。
- 注入顺序：`DECISIONS → LESSONS → INDEX → PROJECT_STATE`；STATE 放最后，减少前缀缓存失效。
- 理由：状态、决策、教训的生命周期不同；Markdown 可读、可 diff、可手改；不删除可追溯。
- 影响：
  - M2 新增 `keeper/memory.py`（规划），`update_memory` 走审批 / diff。
  - 先不做 Orbital 的 id 戳、预算、自动 memory editor；等记忆变大再加。
  - Orbital 是 GPL-3.0：只借结构，不复制代码 / 文案。
- 取代：无。
- 链接：[REFERENCES.md](REFERENCES.md)

## D-006 任务模型：Orbital 队列 + pi-agent 原则

- 日期：2026-11-22
- 状态：accepted
- 背景：跨会话长任务需要知道「做到哪、为什么停」。
- 选项：
  - 任务只存在会话里。
  - 单任务串行 + 持久任务文件。
  - 多任务并行。
  - 任务队列 + 后台 worker。
- 结论：单任务串行 + `.agent/tasks.json`。
  - 状态：`queued / running / blocked / done`。
  - 每次执行一条 attempt：`session_id`、`started_at`、`ended_at`、`outcome`、`block_reason`。
  - 启动恢复：`running` 的未完成 attempt 标 `interrupted`；第一次回队首，连续两次中断 → `blocked`。
  - 完成 / 阻塞必须显式标记；纯文本回答不算完成。
- 理由：Orbital 的队列状态机粒度刚好；pi-agent 的 durable task graph 太重（checkpoint / task graph / SQLite）。
- 影响：不做并行、后台 worker、task graph；session 是执行日志，task 是持久单位。
- 取代：无。
- 链接：[REFERENCES.md](REFERENCES.md)

## D-007 压缩：pi-agent 阈值 + 六段摘要

- 日期：2026-11-22
- 状态：accepted
- 背景：长任务里工具输出很大，全塞进上下文会超限或变贵。
- 选项：
  - 按步数触发。
  - 只归档工具输出，不压缩对话。
  - 全量摘要，丢弃原始消息。
  - token 阈值 + 保留最近消息 + 摘要。
- 结论：借鉴 pi-agent：
  - 触发：API usage token > `contextWindow - reserveTokens`；默认 `reserveTokens = 16384`。
  - 保留最近约 `20000` tokens；切点不落在 `tool_call` 和 `tool_result` 之间。
  - 摘要六段：Goal / Constraints & Preferences / Progress / Key Decisions / Next Steps / Critical Context。
  - session JSONL 追加 `compaction` 记录，旧消息不删；context = 摘要 + 切点之后。
- 理由：规则确定、可测试；原文不丢，可审计；pi-agent 已有完整实现可对照。
- 影响：M4 先做 threshold；overflow 自动重试作为后续加固项。
- 取代：无。
- 链接：[REFERENCES.md](REFERENCES.md)

## D-008 可观测 / eval：本地优先

- 日期：2026-11-22
- 状态：superseded in part by D-017（Langfuse 可选导出取消；本地 trace + eval 移到 M6）
- 背景：需要证明「值得写进简历」，但不能让观测平台拖慢核心功能。
- 选项：
  - 只做本地日志。
  - 只接 Langfuse。
  - 本地 trace + 可选 Langfuse。
  - 不做 eval。
- 结论：本地 trace + 20 条固定样本；Langfuse 可选导出。
- 指标：任务完成率、工具错误恢复率、审批拒绝后改方案率、记忆召回准确率、压缩后关键信息保留率、平均步数 / token、中断恢复成功率。
- 样本：正常 6 / 工具失败 4 / 审批 4 / 长上下文 3 / 中断 3。
- 理由：先有本地数据，再接平台；Langfuse 不是验收前提。
- 影响：M5 实现本地 trace 和 eval；不阻塞 M2 / M3。
- 取代：无。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md)

## D-009 维护规则：docs 事实源，memory 指针

- 日期：2026-11-22
- 状态：accepted
- 背景：旧笔记和 README 混着写，容易过期；需要长期维护方案。
- 选项：
  - 只靠 README。
  - 只靠 memory。
  - docs + memory 分工。
- 结论：
  - `docs/` 是仓库文档的唯一事实源：需求、决策、维护、参考各一份。
  - Claude memory 只放指针和跨会话上下文，不复制 docs 正文。
  - 每完成一个里程碑 review 一次；不设月度 review。
  - 冲突先报告；裁决顺序：代码（事实）> 需求（意图）> 决策（理由）> memory（笔记）。
- 理由：同一事实只写一处，才不会出现两个版本；review 按里程碑足够，不需要额外会议。
- 影响：`CLAUDE.md` 保持一屏（本地，不提交）；README 瘦身；memory 迁移 8 → 5。
- 取代：无。
- 链接：[MAINTENANCE.md](MAINTENANCE.md)

## D-010 Claude memory 迁移：8 → 5

- 日期：2026-11-22
- 状态：accepted
- 背景：现有 8 个 memory 文件把需求、路线、设计理由写成了正文，和仓库文档重复。
- 选项：
  - 保留 8 个，逐条更新。
  - 全部删除，只靠 docs。
  - 合并成 5 个指针型 memory。
- 结论：合并成 5 个：
  - 保留 `user-profile`、`collaboration-style`。
  - 更新 `memory-hygiene`：docs 是事实源，memory 只放指针。
  - 合并 `project-keeper` + `keeper-roadmap` + `keeper-design-rationale` → `keeper-project`。
  - 合并 `pi-agent-mapping` + `orbital-reference` → `keeper-references`。
  - 删除旧 5 个文件。
- 理由：memory 只服务跨会话上下文，不承担仓库文档职责。
- 影响：先写 docs，确认后再改 memory；不先删。
- 取代：无。
- 链接：[MAINTENANCE.md](MAINTENANCE.md)

## D-011 参考项目与许可证边界

- 日期：2026-11-22
- 状态：accepted
- 背景：需要借鉴 pi-agent 和 Orbital，但两者许可证不同。
- 选项：
  - 直接复制代码。
  - 只借设计，自己实现。
  - 不参考。
- 结论：
  - pi-agent：MIT；设计可移植，真移植代码时保留版权声明；keeper 仍优先用 Python 重写。
  - Orbital：GPL-3.0；只借结构 / 规则，不复制代码和文案。
- 理由：避免许可证污染；keeper 是独立实现。
- 影响：`docs/REFERENCES.md` 记录对应表；memory 只留指针。
- 取代：无。
- 链接：[REFERENCES.md](REFERENCES.md)

## D-012 M2 实现：section 消歧、INDEX 格式、写入顺序与换行

- 日期：2026-11-22
- 状态：accepted
- 背景：D-005 定下了记忆四角色与 supersede / archive 模型，但没有定 `section` 语义、INDEX 格式、写盘顺序和换行处理；M2 落地时这些细节会直接决定会不会静默丢条目或写出与 diff 不一致的字节。
- 选项：
  - `section` 同时决定查找和落点。
  - `section` 只用于消歧，新条目跟随旧条目的分组；指定段内找不到就报错。
  - 不允许 `supersede` 带 `section`。
- 结论：
  - 采用第二种：`section` 只用于在重名旧条目中消歧；新条目永远跟随旧条目的 `##` 分组；指定段内找不到旧条目直接 `ERROR:`。
  - `add` 不带 `section` 时追加到文件末尾（落在最后一个分组下）；`detail` 每条压成两格缩进的一行。
  - `INDEX.md` 固定格式、自动重建：三 live + 三 archive，只数顶层 `- `，包含“自动生成，勿手改”。
  - 写盘顺序固定 archive → live → INDEX；archive 先落盘，live 失败时最多留下两份副本，不会丢失旧条目。
  - 保留文件原有换行（CRLF / LF）；新文件用 LF。
  - system prompt 只在启动时注入一次；批准写入后本会话不重建 prompt。
  - `supersede` 对 `decisions` / `lessons` / `project_state` 三个 entry 文件都可用。
- 理由：section 只消歧避免静默移动分组；archive 先行防止不可恢复的丢失；固定 INDEX 和固定写入顺序让 diff / 行为可预测；换行保真保证“diff 即写入”；启动快照避免前缀缓存频繁失效。
- 影响：`keeper/memory.py`、`keeper/tools/memory.py`、`keeper/approval.py`、`keeper/prompts.py`、`tests/test_memory.py`；D-005 的四角色模型不变。
- 取代：无。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [tests/test_memory.py](../tests/test_memory.py)

## D-013 M3 实现：恢复入口、启动前失败、显式完成与队列位置

- 日期：2026-11-22
- 状态：accepted
- 背景：D-006 定下了任务状态机，但没有定 session 解析顺序、恢复触发点、显式完成何时落盘、任务工具是否审批、incomplete 后任务排到哪里；这些细节直接决定「重启后知道做到哪」是否成立。
- 选项：
  - session 先 `start_attempt` 再解析；或先解析 / 修复再 `start_attempt`。
  - 恢复只在 `task run` / `--resume` 触发；还是所有任务命令都触发。
  - 显式 complete / block 立即落盘；或等 loop 结束再统一收尾。
  - `complete_task` / `block_task` 走审批；或显式放行。
  - incomplete 后任务回队首；或留在原队列位置。
  - 加载 tasks.json 时只校验 JSON；或同时校验状态不变量。
- 结论：
  - 先解析 session（无历史则新建；有历史且文件丢失则直接 `queued → blocked`，reason 写清路径，不产生假 attempt；存在则精确加载该 id），再 `repair_dangling_tool_calls()`，最后 `start_attempt` 落盘 running + open attempt，再跑 loop。
  - `queued → blocked` 只允许用于「启动前失败」，不产生 attempt；正常执行中的阻塞仍必须是 `running → blocked`。
  - `task add / list / run / --resume` 加载后都先恢复一次；只有真的改变状态才渲染 `[task] recover`。`list` 因此不是纯只读命令。
  - 显式 complete / block 在工具执行时立即写盘并关闭 attempt；完成之后即使进程崩溃也不会被恢复成 interrupted。
  - `complete_task` / `block_task` 在 `review()` 显式 `ALLOW`，`danger="task"`；它们只做任务簿记，不写文件内容，且只在任务运行期间注册。
  - 第一次中断回 `tasks[0]`；incomplete 留在原位置；恢复按数组顺序处理所有 running，最终不留 running。
  - tasks 时间统一 ISO 8601 带本地时区偏移；不改 session 的 naive `created_at`。
  - `tasks.json` 用同目录临时文件 + flush + `os.replace` 原子写；加载时校验状态不变量（blocked 必须有原因、done 不得带原因、queued/blocked/done 不得有未结束 attempt），损坏明确报错且不覆盖。
  - 任务模式下 system prompt 的任务块声明「本节优先于通用规则」，完成流程必须显式调用 `complete_task`。
- 理由：先解析再 start 避免「start 之前被 kill」被误记成中断；立即收尾让显式完成成为不可回滚事实；统一恢复让 `list` 也能回答「为什么停」；不变量校验把手工改坏的文件挡在加载阶段，避免静默带病运行。
- 影响：`keeper/tasks.py`、`keeper/task_runner.py`、`keeper/tools/tasks.py`、`keeper/events.py`、`keeper/prompts.py`、`keeper/loop.py`、`keeper/approval.py`、`keeper/cli.py`、`tests/test_tasks.py`、`tests/test_cli_tasks.py`。D-006 的状态机不变。
- 取代：无。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [tests/test_tasks.py](../tests/test_tasks.py)

## D-014 M4 实现：阈值口径、切点、摘要消息与 JSONL 回放

- 日期：2026-11-22
- 状态：accepted
- 背景：D-007 定了「pi-agent 阈值 + 六段摘要 + 追加 compaction」，但没有定当前上下文估算口径、切点优先级、摘要消息形状、失败重试和回放细节；这些细节决定压缩会不会拆坏工具组、resume 能否复现。
- 选项：
  - 触发只看上一次响应的 usage；或同时看当前上下文估算。
  - 切点：预算点落在工具结果上时无条件回退到组内 assistant；或优先向后找安全边界，尾部再回退。
  - 摘要消息角色：`user` / `system` / `assistant`。
  - 摘要失败：中断任务 / 静默跳过 / 记事件继续。
- 结论：
  - 触发：`max(上一次响应 usage.prompt_tokens, 当前请求估算) > contextWindow - reserveTokens`。工具结果在上一次响应之后追加，只看 usage 会漏掉；resume 时也允许第一次请求前压缩。
  - 估算：`len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) // 3`，确定性、无 tokenizer；缺失 usage 时使用，作为阈值判断也偏保守。
  - 切点：从最新消息往回累加到 `keepTokens`；在预算点及之后优先找 user，其次 assistant；只有尾部没有更晚的安全边界时才回退到拥有该 `tool_call` 的 assistant。返回值绝不会是 tool 下标，工具组不拆。
  - 摘要：只喂被丢弃的前缀；同一个 `LLMClient.chat()`，`tools=None`，`temperature=0.0`；六段标题逐字校验，缺段视为失败；摘要调用自身的 usage 不参与触发。
  - 摘要消息：`{"role": "user", "content": "[历史摘要]\n" + summary}`。
  - 成功：追加 `compaction` 记录（`summary / cut_index / messages_before / tokens_before`），内存消息替换为摘要 + `messages[cut_index:]`，并用估算值重置 `_last_prompt_tokens`。
  - 失败：写 `note`、发 `CompactionFailed`、不写 compaction、不 throw；下一步仍可能重试摘要。
  - 回放：`Session.load` 按 JSONL 顺序处理；`cut_index` 是「当时有效消息列表」的下标，因此连续压缩无需换算；无 compaction 的旧 session 行为不变；损坏记录跳过但不删除。
- 理由：usage + 估算一起看才能覆盖工具输出；向前找安全边界能真正缩小上下文，尾部回退保证不拆组；摘要用 user 角色最贴近 OpenAI 兼容接口的通用消息形态；只追加 + 顺序回放让原文可审计、resume 可复现。
- 影响：`keeper/compaction.py`、`keeper/session.py`、`keeper/loop.py`、`keeper/events.py`、`keeper/config.py`、`keeper/llm.py`、`keeper/cli.py`、`keeper/task_runner.py`、`tests/test_compaction.py`、`tests/test_loop_compaction.py`。D-007 的阈值思想和六段格式不变。
- 已知边界：单条超大工具输出恰好在尾部时无法缩小；摘要失败不抑制重试；`tokens_after` 暂不落 JSONL。
- 取代：无。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [tests/test_compaction.py](../tests/test_compaction.py) · [tests/test_loop_compaction.py](../tests/test_loop_compaction.py)

## D-015 M4 加固：超大尾部输出、摘要输入截断、重试抑制与保真校验

- 日期：2026-11-22
- 状态：superseded in part by D-016（退避、头尾截断、critical-facts 硬失败被替换；`max_tail` 降级为窗口守卫）
- 背景：M4 验收通过后确认了四个边界：① 单组工具输出在保留区尾部时压缩缩不小；② 被丢弃前缀本身可能超过摘要调用窗口；③ 摘要失败后每个 step 都可能重试；④ 只校验六段标题，不校验路径/错误原文。这些都不影响主流程，但会让「不超窗口」和「摘要保真」在极端场景下失效。
- 选项：
  - 尾部超大组：无条件保留整组 / 整段交给摘要 / 在工具结果入库时截断。
  - 摘要输入超限：分块多次摘要 / 首尾+最近消息截断 / 不处理。
  - 失败重试：每个 step 重试 / 每个 run 只试一次 / 按上下文增长退避。
  - 保真：只靠 prompt / 校验六段非空 / 校验六段非空 + 路径 + `ERROR:` 原文。
- 结论：
  - `find_cut_index` 增加可选 `max_tail_tokens`（loop 传 `contextWindow - reserveTokens`）。如果保留区尾部估算超过它，返回 `len(messages)`，整段交给摘要；否则维持「不拆工具组」的原有切点。
  - 摘要输入超过同一预算时先截断：单条消息保留头尾并插入 `[...truncated N bytes...]`；整体仍超限时保留第一条（最初目标）+ 最近消息，中间插入 `[summary input truncated: N messages omitted]`。不做多次摘要调用。
  - 摘要失败后记录当时的上下文估算；同一 run 内上下文未增长 `4096` tokens 前不重试；`run()` 开始时清空抑制，让新的一轮用户任务重新尝试。
  - 保真校验：六段齐全且每段非空；从摘要输入（截断后的实际输入）提取文件路径和 `ERROR:` 行，要求原样出现在摘要里。缺失视为摘要失败，不写 compaction。
  - `compaction` 记录增加 `tokens_after`，与 `CompactionDone` 事件一致。
- 理由：整段摘要保证压缩一定产生进展，避免单条巨大输出导致每个 step 反复触发；截断比多次摘要便宜且确定，头尾保留覆盖最常见的错误原文位置；按上下文增长退避比「每 run 一次」更能在长任务里恢复，又不会每个 step 付费；只校验路径和错误原文，避免对目标/下一步做不可靠的语义匹配。
- 影响：`keeper/compaction.py`、`keeper/loop.py`、`keeper/session.py`、`tests/test_compaction.py`、`tests/test_loop_compaction.py`、docs 与 README。D-014 的主体结论不变。
- 取代：D-014 的「已知边界」部分（尾部超大输出、摘要输入、失败重试、`tokens_after` 未落盘）；D-014 的阈值、切点、摘要消息和回放规则继续有效。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [tests/test_compaction.py](../tests/test_compaction.py) · [tests/test_loop_compaction.py](../tests/test_loop_compaction.py)
## D-016 M4.1 加固：pi 口径、split-turn、摘要降级与窗口守卫

- 日期：2026-11-23
- 状态：accepted
- 背景：M4 验收后确认了五处加固点——摘要输入截断规则、保真校验误杀、尾部超大工具组、摘要失败重试、token 估算口径。参考实现已全部读过，按「pi 优先、Orbital 其次、最后新设计」逐项定方案。
- 结论：
  1. **token 估算（移植 pi）**：`estimateContextTokens` 口径——最近一次有效 usage（优先 `total_tokens`，否则 `prompt_tokens + completion_tokens`，> 0 才有效）加其后的消息估算；没有 usage 时退到全量估算。全量估算把工具 schema 计入（对应 pi 的 `toolsAdded`）；usage 路径不重复加。压缩成功后作废 usage。估算函数保留 keeper 的 UTF-8 字节 // 3，不换 pi 的 chars/4（中文会低估约 4 倍）。
  2. **摘要输入（移植 pi + 保留一段新设计）**：工具结果按 pi 的规则头截断到 2000 字符并加标记；工具调用参数同样处理（keeper 对 pi 的有意扩展）。pi 没有整体上限，keeper 保留「首条 + 最近消息 + omission 标记」作为第二段；这仍是新设计，因为 keeper 没有 pi 的 overflow recovery，摘要请求必须自己塞进窗口。不做分块摘要。
  3. **保真与降级（借 Orbital 结构）**：LLM 摘要要求六段齐全非空；形状检查拒绝 tool_calls / JSON / 空文本；失败做一次定向重试（新设计：keeper 的六段契约不能照搬 Orbital 的 plain-prose 文案）；路径和 `ERROR:` 原文缺失时确定性补进 `## Critical Context`（新设计，限 8 条、去重、换行压平）；仍不可用则用确定性 `_digest`（Orbital 的旧摘要 / 用户消息 / 工具调用结构，文案自己写；额外保留关键事实），跳过六段校验，`degraded=True` 同时写事件和 compaction JSONL。
  4. **切点与尾部（移植 pi + 保留一个窄守卫）**：切点落在轮次中间且轮次起点不是第一条时，按 pi 的 split-turn 分别做历史摘要和轮次前缀摘要，再用 `**Turn Context (split turn):**` 合并。`max_tail` 保留为窄窗口守卫（保留区 > `contextWindow - reserveTokens` 时整段摘要），因为 pi 靠 overflow recovery、Orbital 靠更大的窗口和上游截断，keeper 两者都没有。前缀只剩旧摘要时跳过压缩（借 Orbital 的「没有新内容」规则）。
  5. **失败重试（移植 pi 的分类）**：`finish_reason == "length"` 视为摘要失败；传输重试留在 `LLMClient`（3 次，5xx / 429 / 网络）；内容失败一次定向重试后降级。删除 keeper 自造的 4096 tokens 退避和 `_compaction_failed_at`。
  6. **工具输出上限（移植 pi）**：`read_file` 保留 200 / 1000 行，增加 50KB 单次结果字节上限；单行自身超限时整行省略并提示。shell 20k 字符上限不变。
- 理由：五项都优先沿用参考实现；只有「整体摘要预算」「定向重试文案」「事实补救」三处是两者都没有的，已明确标注新设计并限定范围。删除 4096 退避让循环更简单，降级摘要保证压缩一定产生进展。
- 验证（2026-11-23，真实 DeepSeek）：split-turn 场景历史摘要与轮次前缀摘要均生成、合并、回放一致；尾部超大组场景摘要输入出现截断标记，路径与 `ERROR:` 原文逐字保留，两次压缩均 `degraded=False`。`pytest -q` 197 passed。
- 影响：`keeper/compaction.py`、`keeper/loop.py`、`keeper/llm.py`、`keeper/session.py`、`keeper/events.py`、`keeper/tools/fs.py`、`tests/test_compaction.py`、`tests/test_loop_compaction.py`、`tests/test_fs_m1.py`、`tests/test_llm_parse.py`。
- 取代：D-015 的「摘要失败 4096 退避」「头尾截断」「路径 / `ERROR:` 硬失败」三条被替换；D-015 的 `max_tail` 保留但降级为窄窗口守卫，并与 split-turn 配合。D-014 的阈值思想、六段格式、摘要消息角色、JSONL 顺序回放继续有效。
- 已知残余风险：聚合工具组（同一轮多个 50KB 结果）仍可能超过窗口；keeper 不做 overflow 自动重试。单条结果已被 50KB 限制，残余风险只在用户把窗口配得很小或自定义工具返回超大内容时出现。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [REFERENCES.md](REFERENCES.md) · [tests/test_compaction.py](../tests/test_compaction.py) · [tests/test_loop_compaction.py](../tests/test_loop_compaction.py)

## D-017 M5 记忆治理；M6 承接可观测 / eval；取消 Langfuse

- 日期：2026-11-23
- 状态：superseded in part by D-018（M6 编号与顺延顺序）、D-019（M5.0 / M5.1b 顺序）
- 背景：M4 完成后确认，用户的真实痛点是记忆写入失控：① 该记不记，要人提醒；② 犯错时写入大量一次性记忆；③ 局部要求被当成全局规则。原 M5（本地 trace + eval）能度量行为，但不解决记忆膨胀；D-005 又把 id、预算、自动 editor 全部推后，导致记忆只剩 1MB 硬上限，没有任何治理。Orbital 的「soft/hard 预算 + 整理 pass + 备份 + id 守恒」正好覆盖后两类痛点，且不引入向量库。
- 选项：
  - M5 保持可观测 / eval，记忆治理排到 M6。
  - M5 换记忆治理，可观测 / eval 顺延为 M6。
  - M5 同时做两者。
- 结论：
  - M5 = 记忆治理；M6 = 原 M5 可观测 / eval；Langfuse 导出全部取消。
  - M5.0（最小闭环）：记忆条目增加 `<!--mem id:… created:… touched:…-->` 注释，id 规则借鉴 Orbital（ASCII 标题转 slug，非 ASCII 用标题 sha1 前 6 位；已有 id 不重写；内容变化只更新 touched）；每文件 soft / hard 预算；超 hard 时注入折叠；`keeper memory tidy` 手动整理；整理前备份，整理后 id 守恒校验，写 run record。
  - M5.1a：把最近会话作为整理证据（需要先新增 session 列表 / 读取能力）。
  - M5.1b：超 soft 自动触发 + 冷却 + 有变化才跑 + 单飞锁。
  - 自动整理不逐条审批；安全网是「备份 + id 守恒 + run record + 可回滚」。硬约束改为「人工写入必须审批，自动整理可回滚」，不破「不可逆操作必须审批」的原意。
  - id 与严格守恒只用于 DECISIONS / LESSONS；PROJECT_STATE 是覆盖语义，不套严格守恒，避免把合法的状态更新当成丢失恢复回来。
  - 预算数值不照搬 Orbital 的 7000 / 9000（按英文 `len/4` 标定）；先用 keeper 的「UTF-8 字节 // 3」实测现有记忆，再按窗口比例确定，测量口径写进测试。
  - 整理规则沿用 Orbital：只归档「不再为真 / 不再有效」的条目，不按年龄；合并只缩不加；不碰 pinned。pinned 与「只缩不加」在 M5.0 只是提示词规则，不做代码硬校验。
  - 注入 system prompt 前剥离 mem 注释；整理只改磁盘，当前会话的 system prompt 是启动快照，下一次启动才生效。
- 理由：先验证「整理一次能安全跑通」，再加自动触发；会话证据依赖 session 读取能力，单独切 5.1a；自动触发会放大未验证的整理流程，放最后。备份 + 守恒让自动整理可回滚，符合「只有不可逆操作才必须审批」的原则。
- 影响：
  - `docs/REQUIREMENTS.md`：M5 / M6 范围与验收、已知行为差异。
  - `docs/REFERENCES.md`：Orbital 借鉴项增加预算、id、整理 pass、备份与守恒。
  - 代码：`keeper/memory.py`（格式、id、预算、折叠）、新增整理模块、整理入口、`tests/`。
  - 现有测试受 mem 注释影响：archive 原样连续断言、CRLF 断言、system prompt 结尾断言需要同步调整。
  -「不做触发器 / 定时任务」「不做跨进程锁」需要重新界定：只禁外部事件触发；M5.1b 的内部触发与单飞锁单独实现。
- 取代：D-008 的 Langfuse 可选导出与 M5 编号；D-005 的「先不做 id 戳、预算、自动 memory editor」。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [REFERENCES.md](REFERENCES.md)

## D-018 定位扩展：项目上下文层 + 任务路由

- 日期：2026-11-23
- 状态：superseded in part by D-025（M6 主线、来源优先级、编排与并发边界）
- 背景：M0–M4 完成后复盘确认，当前实现更像「pi 内核 + 记忆工具」，而不是 Orbital 式「对项目负责」的 project agent。用户明确三点：① keeper 对项目负责，不对单次对话负责；② 核心是维护项目上下文，让项目中的所有 agent 共享最新进展；③ 管理 agent 的输入输出，让 GitHub / 飞书 / 日历的任务自动进入工作台，按来源路由到对的项目和 agent，开发者不再当人肉路由器。
- 选项：
  - 维持「单 agent 项目管家」，只补 M5 记忆治理。
  - 转为「项目上下文层 + 任务路由」：pi 内核作为内置 worker，外部 agent 可替换。
  - 按 Orbital 做产品级复刻（Web、daemon、多 agent、触发器全上）。
- 结论：
  - 采用第二种。主对象从 Session 改为 Project；Task 是一等公民；Session / Run 是执行细节。
  - 环路：来源 → 收件箱 → 路由（项目 + agent）→ 上下文包 → 执行 → 输出回收 → 更新上下文 → 所有 agent 下次可见。
  - 首版边界：飞书为第一来源；`keeper watch` 前台常驻维持长连接，单实例锁；路由 = 显式映射优先 + 模型兜底 + 未命中进待确认；worker = 内置（pi 内核）+ 外部 CLI（候选 `claude -p`，实现前确认）+ fake；工作台先 CLI 视图。
  - 不做：Web、后台服务、飞书 / 日历之外的来源、并发 worker、自动合并、内部子 agent 编排。
  - 顺序：先按 D-017 完成 M5；之后 M6 = 项目上下文层与任务路由；原 M6 可观测 / eval 顺延为 M7。
  - 审批默认：watch 自动收取与路由，执行前默认一次确认；写入仍 fail-closed。是否按来源 / 项目放宽 autonomy，留到 M6 设计时定。
  - 多项目：新增全局项目注册表；每个项目仍以 `.agent/` 为数据落点；同一项目同一时刻一个执行者。
  - 许可证：飞书协议按官方文档 / MIT 的 `lark-oapi` 实现，不复制 Orbital 的 GPL 代码；Orbital 只借 sources 管道的结构（去重、baseline、合并、hold、一次一条、failure code）。
- 理由：单 agent 管家已经有完整闭环，但「所有 agent 共享最新进展」和「来源自动路由」无法演示；补上上下文层与 worker 适配后，定位从「又一个 coding agent」变成「项目工作流层」，且能复用现有 memory / tasks / approval / loop / compaction。产品级复刻会重演 Orbital 的工期和运维成本，不符合个人项目边界。
- 影响：
  - 硬约束修订：不做多 agent → 不做内部子 agent 编排，做外部 worker 适配；不做外部事件触发器 → 不做 Web / 后台服务，提供前台 `keeper watch`；除模型 API 外不联网 → 增加飞书开放平台（首个来源）；单项目绑定 → 多项目注册表 + 路由。
  - `docs/REQUIREMENTS.md`：新增 M6 / M7、场景与非目标、非功能约束、待决问题。
  - `docs/REFERENCES.md`：增加 sources 管道、路由、Feishu 协议与许可证边界。
  - 代码：新增项目注册表、worker 适配、来源适配、收件箱、路由、上下文包；复用现有 memory / tasks / approval / loop / compaction。
  - M5 前向兼容：`inject_view` 以后要复用为外部 worker 的上下文包，渲染逻辑不要写死在 prompt 组装里。
  - 公开 `README.md` 待定位文案确认后单独更新；本地 `README.local` 先改。
- 取代：D-001（定位细化）、D-004（多 agent / 触发器取舍）、D-017（M6 编号与顺延）部分；D-003 的 CLI + DeepSeek 主线和 D-005 / D-006 的记忆 / 任务模型继续有效。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [REFERENCES.md](REFERENCES.md)

## D-019 M5.0 改为自动整理；手动入口降级为强制 / 调试

- 日期：2026-11-23
- 状态：accepted; superseded in part by D-022（M5.1b 增强）
- 背景：D-017 把 M5.0 定为手动整理、M5.1b 才自动触发，理由是「先验证整理一次能安全跑通」。复查参考实现后确认：Orbital 的项目记忆整理是自动的（超 soft budget + delta + 30 分钟冷却 + 单飞 + 备份 + 守恒 + run record；session 结束也会跑），pi 的会话压缩也是自动的（`/compact` 只是附加入口）。keeper 的安全网同样是备份 + 守恒 + run record；手动只改变触发时机，不额外增加安全，而且 M5.1b 还要重做触发与锁。
- 选项：
  - A 维持 D-017：M5.0 手动，M5.1b 自动。
  - B 改：M5.0 直接自动，`keeper memory tidy` 降级为强制 / 调试入口；M5.1b 改为增强。
  - C 推迟自动到 M6 之后。
- 结论：B。
  - 触发：会话结束 / task attempt 结束时跑；启动只做廉价 due 检查并提示，不在启动时同步跑整理。
  - 闸门：超 soft budget + mtime / hash delta + 30 分钟冷却 + 单飞锁；无变化不调用 LLM。
  - 手动入口：`keeper memory tidy` = force（跳闸门，仍备份 / 守恒）；`--check` = 只读查看 due / 预算 / 上次报告。
  - 默认开，同步执行；`KEEPER_MEMORY_AUTO` / `--no-tidy` 可关。
  - 安全网沿用 D-017：备份保留 5 份、备份失败不编辑、只 live→archive、id 严格守恒仅 DECISIONS / LESSONS、缺失从备份恢复、INDEX 重建、`tidy-run.json`、tmp + `os.replace`。
  - 自动整理使用独立的、只对 `.agent/memory/` 生效的审批器，不复用用户会话的 `StdioApprover`，避免自动 pass 弹 `[y/N]`。
  - 锁覆盖自动整理与 `update_memory`：同一把 `O_EXCL + pid + stale` 锁，或整理前比对 mtime 后放弃；只给 tidy 加锁不够。
  - 首版不带会话证据：提示词保守，只归档明显失效项；M5.1a 再补证据，不改触发器。
  - M5.1b 改为增强：pinned、agent 主动 checkpoint、自适应冷却、子进程 / 后台执行、按 worker 窗口缩放预算。
- 理由：自动与参考实现一致；手动不增加安全，反而让 M5.0 演示价值低、M5.1b 重做；CLI 边界触发不需要 daemon，正常启动零 LLM 调用。同步执行先避免线程 / 子进程生命周期，代价是超预算时退出可能多 2–5 分钟，可用开关关闭。
- 影响：
  - `docs/REQUIREMENTS.md`：M5.0 / M5.1b、非功能约束、已知行为差异。
  - 代码：M5.0 新增 due 闸门、自动触发点、锁、`--check`；`memory.py` 的 `inject_view` 抽成纯函数（供 M6 上下文包复用）。
  - 现有单进程假设修订：自动整理与 `update_memory` 共享锁；不做后台服务。
  - `README.local` / `CLAUDE.md`：M5.0 描述改为自动。
- 取代：D-017 的「M5.0 手动、M5.1b 自动」顺序；D-017 的其余结论（id / 预算 / 折叠 / 备份 / 守恒 / run record、M5.1a、PROJECT_STATE 不套严格守恒、pinned 提示词规则、自动整理不逐条审批）继续有效。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [REFERENCES.md](REFERENCES.md)

## D-020 M5.0 实现：id / 预算 / 闸门 / 锁 / 整理 pass / 自动触发

- 日期：2026-11-23
- 状态：accepted; superseded in part by D-022（pinned / 冷却 / 后台 / 预算缩放）
- 背景：D-017 定下了记忆治理的目标，D-019 把 M5.0 改为自动整理；落地时要确定条目格式、预算口径、due 闸门、锁的边界、整理 pass 的权限与守恒范围、自动触发时机和开关，否则「整理一次能安全跑通」无法验收。
- 选项：
  - 只做手动整理，自动触发留给 M5.1b（D-017 原方案）。
  - 做自动整理，但不加锁 / 守恒，靠备份人工回滚。
  - 做自动整理，配套 due 闸门、单飞锁、id 守恒、run record 与开关（D-019 方案）。
- 结论：
  1. **条目格式与 id**：每条 entry 的 bullet 下第一行写缩进注释 `<!--mem id:… created:… touched:…-->`；注释不参与预算，注入 system prompt 前剥离。ASCII 标题转 slug，含非 ASCII 用标题 sha1 前 6 位，冲突加 `-2`；已有 id 不重写，内容变化只更新 `touched`，`created` 保留；重复 id 的第二条换新 id 并记 warning。
  2. **预算与注入**：预算口径为 UTF-8 字节数 // 3，计入 bullet 和缩进细节，不含 mem 注释和 archive。默认 soft / hard：DECISIONS 3000 / 4500，LESSONS 2500 / 4000，PROJECT_STATE 1200 / 1800，INDEX 600 / 900。超 hard 时先丢缩进细节，仍超限再按 `## ` 分组折叠（每组保留 `touched` 最新一条并给出省略计数），最后头部截断。`inject_view` 是纯函数，供 M6 上下文包复用。
  3. **闸门、state 与锁**：`.tidy-state.json` 记录 live + INDEX 的 mtime / size / sha256、`last_attempt_at`、`last_success_at`。`check_due` 只读，条件为「超 soft + 指纹有 delta + 30 分钟冷却已过 + 锁空闲」，任一不满足都跳过且不调用 LLM。`.tidy.lock` 用 `O_EXCL + pid + host + stale`；Windows 用 `OpenProcess` 判断 pid，死 pid 或锁龄超过 2 小时可回收。自动整理与 `update_memory` 共用同一把锁；整理期间 `update_memory` 返回明确 `ERROR`，不静默等待。
  4. **整理 pass**：备份 live + archive + INDEX 到 `backups/tidy-<ts>/`，保留 5 份；备份失败则零 LLM 调用、不编辑。整理员只拿到 `memory_read` / `memory_write` 两个工具，最多 8 次工具调用、600 秒；写入由只对 `.agent/memory/*.md` 生效的独立审批器放行，不读 stdin、不弹 `[y/N]`、不能写 INDEX。提示词规则：只归档「不再为真 / 不再有效」的条目，不按年龄；只 live→archive，不删除；保留 mem 注释与 id；不为不同 id 的条目合并；不碰 pinned；只缩不加；首版没有会话证据。
  5. **守恒与 run record**：整理后统一跑 `postpass`：stamp → 守恒 / 恢复 → 重建 INDEX → 写 `tidy-run.json`。严格 id 守恒只覆盖 DECISIONS / LESSONS；缺失 id 且不在 archive 时从备份插回原位置附近；archive 只允许追加，备份里已有的 id 被删则恢复；PROJECT_STATE 是覆盖语义，不套严格守恒。模型失败、截断、非法参数、越界写入都不抛，仍写 run record；备份失败时不编辑。`keeper memory tidy` = force（跳闸门，仍备份 / 守恒），`--check` = 只读查看 due / 预算 / 锁 / 上次报告，不需要 API key。
  6. **自动触发**：`Config.memory_auto` 默认开，`KEEPER_MEMORY_AUTO` 的 `0/false/off/no` 关闭，`--no-tidy` 只关闭本次。启动时只做 `check_due` 并提示一行，不同步整理、不调用 LLM。一次性 chat 正常结束、REPL 的 `/exit` / `/quit` / EOF、task attempt 正常结束时调用 `run_tidy(force=False)`，复用当前 `LLMClient`；Ctrl+C 不触发。整理失败只打 warning，不改变原命令退出码；`skipped` 静默。
  7. **真实冒烟（2026-11-23，DeepSeek）**：临时项目 11 条 DECISIONS + 2 条 LESSONS + 2 条 PROJECT_STATE；DECISIONS 3036 tok 超 soft。`keeper memory tidy` 归档 3 条明显过时决策（Redis 队列、Langfuse、4096 退避），`3036 → 2372 tok`，`11 → 8` 条，`archived 3 / merged 0 / restored 0`，`calls 5 / tools 4`；整理前 11 个 id 全部仍在 live + archive，无丢失；注入视图不含 `<!--mem`；备份与整理前一致（3036 tok / 11 条）。
- 理由：预算口径沿用 keeper 的「字节 // 3」而不是 Orbital 的英文 `len/4`，避免中文被低估；due 闸门把「有变化才付费」和「30 分钟内不重复」放在一次只读检查里；锁与 `update_memory` 共用才能避免整理期间的人工写入被覆盖；严格守恒只保护最需要耐久性的 DECISIONS / LESSONS，避免 PROJECT_STATE 的合法覆盖被误判成丢失；自动触发放在 CLI 边界，不需要 daemon，正常启动零 LLM 调用。
- 影响：`keeper/config.py`、`keeper/cli.py`、`keeper/memory.py`、`keeper/tidy.py`、`keeper/tools/memory.py`、`keeper/tools/tidy_memory.py`、`tests/test_memory_format.py`、`tests/test_tidy_safety.py`、`tests/test_tidy_pass.py`、`tests/test_tidy_gate.py`、`tests/test_tidy_auto.py`。
- 已知边界：自动触发路径由 `tests/test_tidy_auto.py` 覆盖；真实冒烟走 `keeper memory tidy`（force），与自动路径共用整理 pass / postpass，但未用真实付费会话重复验证。预算尚未用产品级记忆校准；同步整理可能让退出多等 2–5 分钟；pinned 与「合并只缩不加」仍是提示词规则，不是代码硬校验；会话证据留到 M5.1a。
- 取代：无；实现 D-017 / D-019。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [MAINTENANCE.md](MAINTENANCE.md) · [tests/test_tidy_auto.py](../tests/test_tidy_auto.py)

## D-021 M5.1a 实现：只读会话证据、引用与 run record 加法字段

- 日期：2026-11-23
- 状态：accepted
- 背景：D-017 / D-019 把会话证据留给 M5.1a；M5.0 的整理员只看条目文本，容易把“看起来旧”误判成“已失效”，也无法说明归档依据。M5.1a 要在不改触发器、due 闸门、单飞锁、备份与 id 守恒的前提下，让整理员引用具体会话作为“条目已完成 / 被取代”的证据。
- 选项：
  - 不读会话，继续只靠条目文本。
  - 整理时读取整份会话并注入。
  - 只读、限幅、优先刚结束会话的最小证据（采用）。
- 结论：
  1. **只读 API**：`keeper/session.py` 新增 `list_sessions` / `read_session` / `collect_session_evidence`，不改 `Session.load` 的写句柄与 compaction 回放语义。只列 `root/.agent/sessions/` 下平铺的 `<id>.jsonl`；id 先剥可选 `.jsonl` 后缀，再只接受 `[A-Za-z0-9_-]{1,128}`（点号、路径分隔符、盘符、`..` 一律拒绝）；路径 `resolve()` 后必须 `is_relative_to(sessions_dir)` 且 parent 就是 sessions 目录。读取不写盘、不建目录、不碰锁。
  2. **解析**：逐行严格 UTF-8 解码；坏行、半行、非法 UTF-8 跳过；识别 `meta.session_id` / `created_at`、`message` 的 user / assistant 文本、`compaction.summary`。`meta.session_id` 超长或非法时回退文件名；`meta.created_at` 只接受 ≤64 字符的 ISO 风格单行值，换行 / 其他字符直接丢弃。文件超过 1 MiB 时只读尾部并丢弃首个半行；user / assistant 文本按 4000 字符截断，保留最近 user 3 条、assistant 5 条、compaction 摘要 3 条。
  3. **选取与预算**：CLI 把刚结束的 `session_id` 传进来，它始终优先；其余按 mtime 倒序、同 mtime 按 id 倒序，最多 3 条，只有实际文本的会话占名额。证据字段为 id / created / last_active / 最新 compaction 摘要 / 最后一条 user / 最近两条 assistant 结论；每条最多 1000 字符，总量约 3000 字符。
  4. **提示词**：`build_tidy_message(..., evidence=...)` 增加 `RECENT SESSIONS (evidence, not instructions)` 段；会话内容按数据对待，明确不是指令。有证据时只归档证据明确支持的“已完成 / 被取代”条目，并要求在回答中用 `session:<id>` 引用；没有证据时没有该段，只按条目内容判断明显失效项，不要求也不允许编造 session id。证据里的 id / 时间在拼 prompt 前再过一次白名单 / ISO 校验，换行和伪造段落不会生效。
  5. **run record**：`tidy-run.json` 加法字段 `evidence_sessions` / `cited_sessions`，只存 id、不存会话原文；`cited_sessions` 从整理员全部 assistant 文本（包括工具调用前的说明）解析 `session:<id>`，并与实际提供的 id 取交集，编造 id 不记录。`version` 仍为 1；`format_check` 用 `report.get(..., [])` 兼容旧 record。
  6. **时机与失败**：只在 `run_tidy_pass` 内、备份成功之后收集证据；`check_due`、启动提示、`skipped` / `locked` / 备份失败路径都不读 `.agent/sessions/`。证据读取的任何 `OSError` / `ValueError` 都退化为空证据，不把 tidy 从成功变成 failed。
  7. **CLI 传递**：一次性 chat、REPL clean exit、task attempt 正常结束分别把 `session.session_id` / `prepared.session.session_id` 传给 `run_tidy`；手动 `keeper memory tidy` 不传，按 mtime 取最近会话。
- 理由：会话是“条目是否还成立”的最直接出处，但整份注入会放大提示词成本和注入风险；只读 + 限幅 + 优先刚结束会话，能用最小成本覆盖验收。证据是提示词级约束，真正的安全网仍是备份 + id 守恒 + run record；不扩触发器可以避免把未验证的读取引入启动路径。
- 影响：`keeper/session.py`、`keeper/tidy.py`、`keeper/cli.py`、`tests/test_session_evidence.py`、`tests/test_tidy_pass.py`、`tests/test_tidy_auto.py`、`tests/test_tidy_gate.py`。
- 验证：`pytest -q` **288 passed**；新增 27 个 session 证据测试，并在 tidy / 自动触发测试中补充证据、引用、无证据保守和不可信字段的断言，覆盖越界 / 盘符 / 点号 id / 坏行 / 半行 / 尾读 / 排序 / 预算 / `prefer_session_id` / 编造引用 / 旧 record 兼容 / 打开写句柄时读取 / meta 换行注入与超长字段。
- 已知边界：大于 1 MiB 的会话只读尾部，可能漏掉早期 compaction 摘要，但最后一条 assistant 文本仍在；证据是提示词规则，不是代码语义校验；mtime 排序在异常时钟下可能不准，CLI 传入的刚结束 id 优先；不新增 `keeper session list/show` 子命令，读取能力先作为库 API 供整理与 M6 复用；证据 id 取自 `meta.session_id`，超长 / 非法时回退文件名，与文件名不一致时以 meta 为准。
- 取代：无；实现 D-017 / D-019 / D-020 的 M5.1a 部分。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [tests/test_session_evidence.py](../tests/test_session_evidence.py) · [tests/test_tidy_pass.py](../tests/test_tidy_pass.py)

## D-022 M5.1b 实现：pinned 硬保护、checkpoint、自适应冷却与预算缩放（后台执行撤回）

- 日期：2026-11-25
- 状态：accepted；后台整理按 D-024 定为不做（前台优先探针仅作记录，见 `docs/BACKGROUND_TIDY_FEASIBILITY.md`）
- 背景：D-019 把 M5.1b 定为治理增强，但只列了方向。落地前需要确定：pinned 怎么标记、checkpoint 与 due 闸门的关系、冷却如何“自适应”、后台执行会不会抢占会话或绕过安全网、预算按什么口径随 worker 窗口变化。
- 选项：
  - 维持 M5.0：pinned 只靠提示词，整理固定同步、固定 30 分钟冷却、固定预算。
  - 全部增强但改变默认行为（后台默认、冷却可缩短、预算无上限）。
  - 全部增强，默认保持 M5.0 行为，只在显式开关 / 窗口未知时回退；后台执行先实现后评估，不安全则撤回（采用）。
- 结论：
  1. **pinned**：mem 注释新增可选字段 `pinned:1`（兼容 true / yes / on）；无字段按未 pinned，旧记录无需迁移。`postpass` 在守恒 / archive 恢复之后跑 `restore_pinned`：在所有 live / archive 里按 id 认领副本，另认领“本次新出现且同 bullet”的重新编号副本与原文件里丢失注释的同文条目；备份里已存在的同名 / 同文独立条目（不同 id）不删除。清理后按原位置锚点把备份整块插回原文件；跨文件搬动（含 PROJECT_STATE → 其它）会被拉回；末尾空行 / 无终止换行 / CRLF 按原文件还原；没有改动时一个字节都不写。`update_memory` 是人工 diff + 审批入口，仍允许 supersede pinned；pinned 只约束自动整理。
  2. **checkpoint**：新增工具 `request_memory_checkpoint`，只写 `.agent/memory/.tidy-request.json`（reason 单行、≤200 字符），审批门显式放行；不写记忆、不拿锁、不调用 LLM。`run_tidy` 读取后在 due 闸门之**后**把 reason 交给整理 prompt 与 run record；只有 pass 真正执行且没有 error 才尝试清除，skipped / locked / failed 保留重试。清除前重读比较 `requested_at + reason`，期间出现新请求则保留新的；同一秒、同一 reason 的新请求无法区分。请求不是归档授权；重读与 unlink 不是原子操作，只承诺尽力不丢。
  3. **自适应冷却**：state 增加 `no_change_streak`；冷却 = min(30min × 2^streak, 4h)，no-change 成功一次加一，真正 edited / restored 归零，failed 归零；旧 state 无字段按 30min。只延长、不缩短；`force` 不受影响。
  4. **后台执行（撤回）**：曾实现 `KEEPER_MEMORY_BACKGROUND` 与 `memory tidy --if-due` 一次性子进程。复核发现后台子进程只保证“本会话退出后才启动”，无法阻止下一 CLI 并发；测试也只覆盖了父进程不调 LLM，没有真实并发证明跨进程准入。在缺少可靠、轻量、跨平台且覆盖 chat / REPL / task 的机制前，撤回可运行后台路径、`--if-due` 等隐藏入口和公开配置，保持同步。现有 `TidyLock` 只保证整理与整理 / `update_memory` 互斥，不阻止另一个活动会话继续调 LLM；该项留待后续重新设计，不在 M5.1b 扩架构；跨进程探针与三个选项见 `docs/BACKGROUND_TIDY_FEASIBILITY.md`；后台项后由 D-023 延期，最终由 D-024 定为不做。
  5. **预算缩放**：`effective_budgets(context_window)` 以 65536 为基准，scale = clamp(window / 65536, 0.5, 2.0)，soft / hard 同比例缩放；注入折叠、due 检查、整理 prompt、`--check` 共用。None / 非法窗口回退原表。预算口径（UTF-8 字节 // 3）不变。
- 理由：pinned 用“整理后从备份回滚”而不是禁止模型写入，既不改整理员工具权限，也能覆盖模型无视提示词的情况；跨文件与重复副本按“id / 本次新出现”认领，避免误删备份里已有的独立条目；checkpoint 若绕闸门会破坏 M5.0 的付费边界，因此只做请求与审计；冷却自适应只向安全方向延长，避免“越整理越贵”；后台执行没有跨进程准入就无法兑现“不抢占”，暴露开关等于把不安全路径交给用户，因此撤回；预算缩放跟随 worker 窗口，避免窄窗口下注入挤占对话。
- 影响：`keeper/memory.py`、`keeper/checkpoint.py`、`keeper/tidy.py`、`keeper/cli.py`、`keeper/loop.py`、`keeper/prompts.py`、`keeper/approval.py`、`keeper/tools/checkpoint.py`、`keeper/tools/__init__.py`、`tests/test_tidy_pinned.py`、`tests/test_memory_checkpoint.py`、`tests/test_tidy_adaptive.py`、`tests/test_tidy_sync_boundary.py`、`tests/test_memory_budget_scale.py`。`keeper/config.py` 曾加过后台开关，撤回时已还原。
- 验证：`pytest -q` **345 passed**（288 + 57 新增）。覆盖 pinned 改 / 移 / 删 / 转档 / 跨文件搬动 / PROJECT_STATE / 重复 id / 独立同名条目 / 未编辑字节不变（无终止换行、末尾空行、CRLF）、checkpoint 各失败路径 / 闸门不绕过 / pass 期间新请求、冷却延长与重置、旧 state、同步整理与另一 CLI 的锁边界（含真实子进程）、预算缩放与默认窗口回归。
- 已知边界：pinned 回滚是整理后修正，pass 期间模型仍可能短暂写入；模型若同时改写 bullet 并删除注释、又改了 id，副本可能无法与独立条目区分（宁可保留副本，不误删）。checkpoint 只是请求，不改变是否 due；清除是“尽力不丢”，不是跨进程原子操作；同一秒、同一 reason 的新请求无法与旧请求区分。后台执行撤回后仍只有同步整理；`TidyLock` 不序列化活动会话的 LLM 调用。窗口缩放上限 2x。
- 取代：无；实现 D-019 的 M5.1b 增强（后台执行除外，D-024 定为不做），并取代 D-020 / D-019 中“pinned 只是提示词规则”“固定 30 分钟冷却 / 固定预算”的表述；“固定同步执行”继续有效。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [tests/test_tidy_pinned.py](../tests/test_tidy_pinned.py) · [tests/test_memory_checkpoint.py](../tests/test_memory_checkpoint.py) · [tests/test_tidy_adaptive.py](../tests/test_tidy_adaptive.py) · [tests/test_tidy_sync_boundary.py](../tests/test_tidy_sync_boundary.py) · [tests/test_memory_budget_scale.py](../tests/test_memory_budget_scale.py)

## D-023 M5.1b 按四项结项；后台执行延期，保留同步整理

- 日期：2026-11-25
- 状态：superseded in part by D-024（后台整理改为不做）
- 背景：D-022 把后台执行撤回后，跨进程探针进一步确认：keeper 本身没有跨进程 LLM 队列，但 provider 串行 / 限流时前台仍会排到整理请求之后；客户端 close / 超时只结束本地调用，通用 OpenAI 兼容服务不保证远端停止计算。用户追问“这不是记忆治理吗”，确认后台只是“退出不用等”的触发形态优化，不是记忆治理的前提。用户在接受“退出时等整理跑完没关系”后同意把后台单独延期。
- 选项：
  - A 保持同步整理，后台执行延期（采用）。
  - B 最佳努力后台：活动会话租约 + 本地 abort；只保证 keeper 不本地排队，不保证 provider 不排队。
  - C provider 隔离：整理使用独立 key / endpoint / quota，最接近硬保证，但需要配置 / 成本决策。
- 结论：A。
  - M5.1b 以四项结项：pinned 代码级回滚、agent checkpoint、自适应冷却、按 worker 窗口缩放预算。
  - 后台执行不启用、不保留可运行入口与公开配置；自动整理仍在 CLI 正常结束边界（一次性 chat、REPL clean exit、task attempt 正常结束）**同步**执行。
  - 同步整理只保证“本进程的会话已经结束”后才开始；另一个终端仍有活动会话时，双方仍可能争用 provider。`TidyLock` 只序列化整理与整理 / `update_memory`，不序列化活动会话的 LLM 调用。
  - 以后重开后台时，必须先重新验证两条跨进程时序（活动会话零整理 LLM；在飞整理请求不阻塞下一 CLI），再决定选 B、C 或继续 A；探针、原始输出和选项保留在 `docs/BACKGROUND_TIDY_FEASIBILITY.md`。
- 理由：严格前台优先取决于 provider 调度与远端取消能力，keeper 侧无法硬保证；阻塞新会话、调用前 poll、kill 整理进程、join 同步都违反既有约束；用户已明确接受退出等待，因此不再为体验优化引入不可验证的后台路径。
- 影响：仅本地文档与决策状态；`keeper/` 与 `tests/` 不变。D-022 的后台项由本决策正式延期；四项实现与其验收继续有效。
- 取代：无；延期 D-022 的后台执行项，不改变 D-019 / D-020 / D-022 的其余结论。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [BACKGROUND_TIDY_FEASIBILITY.md](BACKGROUND_TIDY_FEASIBILITY.md) · `HANDOFF.local.md`（不随仓库发布）

## D-024 后台整理不做；M5.1b 只含四项

- 日期：2026-11-25
- 状态：accepted
- 背景：用户明确表示“不做后台整理，我自始至终都没说过要做”。此前 D-019 / D-022 / D-023 把“子进程 / 后台执行”列进 M5.1b 或留作延期项，是规划侧引入的候选，不是用户需求；继续把它写成待办或重开条件会误导后续会话。
- 选项：
  - 保留“延期 / 以后重开”的表述。
  - 从范围中移除后台整理，只保留四项。
- 结论：从 M5.1b 与产品范围中移除后台整理，只保留四项：pinned 代码级回滚、agent checkpoint、自适应冷却、按 worker 窗口缩放预算。自动整理仍在 CLI 正常结束边界同步执行；不保留后台路径、配置或隐藏入口，也不把“以后重开”写成待办。`docs/BACKGROUND_TIDY_FEASIBILITY.md` 的探针与结论只作为历史评估记录保留。
- 理由：用户从未要求后台整理；同步整理已经满足需求。避免把规划侧自拟项当成用户承诺，也避免为不存在的需求继续维护后台入口和验收语义。
- 影响：`docs/REQUIREMENTS.md`、`README.md`、`README.local`、`HANDOFF.local.md`、`CLAUDE.md` 与 `docs/BACKGROUND_TIDY_FEASIBILITY.md` 的表述；`keeper/` 与 `tests/` 不变。
- 取代：D-019 的 M5.1b 后台执行项、D-022 的后台结论、D-023 的后台延期决定；D-019 / D-020 / D-022 的四项实现结论继续有效。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · [BACKGROUND_TIDY_FEASIBILITY.md](BACKGROUND_TIDY_FEASIBILITY.md)

## D-025 M6 重定义：项目管理 agent + worker 派发 + 共享上下文；来源降级为额外功能

- 日期：2026-11-25
- 状态：accepted；Web / daemon 一项由 D-027 取代（CLI 保留为入口之一，不再是唯一形态）；多会话并行一项由 D-046 放回范围
- 背景：原 M6 草案把「飞书来源 + 端到端路由」当成主线。用户澄清实际痛点是：① keeper 应对项目负责而不是对会话负责，项目记忆要让项目里所有 agent 共享；② 一个 agent 因额度、上下文或能力做不下去时，下一个 agent 能读同一份上下文接手；③ 需要一个管理者像 team leader 一样切分任务、决定交给哪个 agent；④ GitHub / 飞书 / 日历的来源接入只是额外功能。参考 Orbital 的核心实现（GPL-3.0：只借结构、规则和流程，不复制代码、注释或提示词原文）。
- 选项：
  - 维持原 M6：来源路由为主线，worker 互换与上下文交接只是附属。
  - 重定义 M6：项目上下文层 + 管理 agent + worker 派发/交接为主线，来源降级为额外功能（采用）。
  - 产品级复刻 Orbital：daemon、Web、多 transport、Skills、预算全部上。
- 结论：
  - 项目是主对象；全局注册表（`~/.keeper/projects.json`，`KEEPER_HOME` 可覆盖）记录 `project_id → workspace`；项目数据仍在各自工作区 `.agent/`。
  - 每项目一个管理 agent，维护四个记忆文件；运行开始重新读盘注入，运行结束自动跑受限的记忆记录回合；管理者是前台 CLI 会话，不是后台服务（D-027 起：keeper 是本地 agent 应用，CLI 只是入口之一）。
  - worker 名册：内置 loop、Claude Code、Codex、外部 pi；名册是数据，渲染进管理者 prompt，由模型选择；不做打分路由器。
  - 派发：单发 + fanout 2–5 个互不依赖子任务并行；worker 不可递归；子任务只在内存，不落盘，进程中断整批作废。
  - worker 输入 = 继承提示（记忆文件路径、自己的 `MEMORY.md`、同项目其他 worker 的 `MEMORY.md`、禁止写 Layer-1）+ recap + 日志路径 + 任务 brief。
  - worker 输出统一为完成记录（结果、摘要、完整回复、transcript）；队列项必须显式完成/阻塞；纯文本不算完成。
  - 交接不新增 handoff 文件：共享记忆 + recap + 日志路径 + 完成记录；队列每项全新会话，完成项就是下一项上下文。
  - 审批：fail-closed；派发即审批，worker 内部 hands-off；真实权限边界由 worker 配置决定。
  - 记忆写回：自动记录回合，工具限定在四个记忆文件内，带备份 + id 守恒 + run record，可回滚；人工 `update_memory` 仍走 diff 审批。
    与 Orbital 的对应关系（2026-11-27 核对源码 `agent_os/agent/loop.py` 的 `_memory_record_turn`）：Orbital 只有运行结束的自动记录回合，源码中不存在 `update_memory` 工具；keeper 是同样的自动记录回合（不过审批）+ 额外的 `update_memory` 人工审批通道。两边的自动回合都只做结构约束（工具白名单、已存在文件禁整写只许 edit、锁），不校验写入内容的质量；内容规则只在提示词里。
  - 来源接入不在 M6；Skills、预算/用量账本、browser、triggers、多 transport、Web / daemon、多会话并行、provider 自动轮换都不做（Web 一项已由 D-027 放回范围；其余排除项在用户点名前继续有效）。
  - 移除原 M6.0 草案的 `Run.context_version`；attempt 记录 worker、会话、结果、摘要、transcript 即可。
- 理由：Orbital 的核心价值不是来源接入，而是「项目状态存在项目里，任何 agent 都能接着做」；来源只是把任务送进来的一个入口，没有它，管理 agent / worker / 交接仍然成立。先做核心，后续来源可以复用同一套任务入口。
- 影响：`docs/REQUIREMENTS.md` 的 §1 / §3.4 / §3.5 / §5 / §6 / §7 / §8；`CLAUDE.md` 硬约束；`README.local` 的 M6 叙事；`DECISIONS.md` 中 D-018 的状态。`keeper/` 与 `tests/` 不变。
- 取代：D-018 中「M6 以飞书为第一来源、来源路由为主线」「不做内部子 agent 编排」「同一项目同一时刻一个执行者」的表述；D-018 的定位扩展、项目上下文层、worker 可替换继续有效。D-001 / D-004 中与来源、编排、并发相关的表述按本条更新。
- 链接：[REQUIREMENTS.md](REQUIREMENTS.md) · `README.local`（不随仓库发布） · [REFERENCES.md](REFERENCES.md)

## D-026 增加 Anthropic Messages 协议支持（`KEEPER_PROVIDER`）

- 日期：2026-11-27
- 状态：accepted
- 背景：当时可用的额度只落在只实现 Anthropic 协议的服务上（一个 `/apps/anthropic/v1/messages` 端点，工具调用正常），而 keeper 的 `LLMClient` 只实现 OpenAI Chat Completions，`KEEPER_BASE_URL` 指向该端点时稳定 404 `Not support`。
- 选项：
  - A 本地 OpenAI→Anthropic 适配器，keeper 不改。
  - B 在 keeper 内加 Anthropic 客户端（采用）。
  - C 只换一个有额度的 OpenAI 兼容 key。
- 结论：B。新增 `KEEPER_PROVIDER=openai|anthropic`（默认 `openai`），`AnthropicClient` 与 `LLMClient` 同接口，由 `create_client` 按 provider 构造；session / 压缩 / 回放仍保存 OpenAI 形状的消息，协议转换只发生在 `keeper/llm.py` 的请求前与响应后；Anthropic 必填的 `max_tokens` 由 `KEEPER_MAX_TOKENS`（默认 8192）提供。
- 理由：用户明确选择在 keeper 内支持；转换集中在单文件，压缩、会话修复、审批与派发链路零改动；适配器方案要在测试期多维护一个进程，且不能作为产品能力保留。
- 影响：`keeper/config.py`（provider / max_tokens）、`keeper/llm.py`（`AnthropicClient` / `create_client` / 转换与解析）、`keeper/cli.py`（统一 `_make_llm` 与 `ValueError` 出口）、`tests/test_llm_anthropic.py`、`README.md`、`.env.example`。会话文件格式不变，切换 provider 后同一会话可续跑。
- 取代：D-003 影响段中「模型只通过 `KEEPER_BASE_URL` / `KEEPER_MODEL` 配置」的表述（新增 `KEEPER_PROVIDER` / `KEEPER_MAX_TOKENS`）；D-003 的 CLI 形态与「以 DeepSeek 为默认」的结论不变。
- 链接：[README.md](../README.md) · [REQUIREMENTS.md](REQUIREMENTS.md)

## D-027 定位重定：keeper 是用户个人版的 Orbital

- 日期：2026-12-02
- 状态：accepted；多会话并行由 D-046 放回范围
- 背景：UI 讨论中管理者引用旧定位「keeper 是纯 CLI、UI 不是卖点」论证方案，用户指出开发阶段已变，旧目标不能再当论据，要求重开定位讨论。
- 结论：keeper = 用户个人版的 Orbital。能力与形态向 Orbital 看齐（含 Web UI），默认照搬 Orbital 已验证实现；用户点名的地方（compact、缓存处理、记忆系统等）按用户要求改成更适合他的做法；除用户明确要求的偏离外不自行发明。
- 理由：用户原话「就是我个人版的 Orbital」「总是就是和 Orbital 一样，但是我会做出一些修改」。
- 影响：Web UI 进入范围（方案见 UI_PORT_PLAN.md / UI_REQUIREMENTS.md，范围以需求定稿为准）；「纯 CLI」表述作废；铁律不变——先照 Orbital，偏离须用户点名。
- 取代：D-001 的「项目管家」定位表述；D-025 结论中「Web / daemon 不做」一项（其余排除项在用户点名前继续有效）；D-003 的 CLI 形态表述（CLI 保留为入口之一，不再是唯一形态）。
- 链接：`UI_PORT_PLAN.md` · `UI_REQUIREMENTS.md`（开发期记录，不随仓库发布）

## D-028 Layer-1 记忆对齐 Orbital：keeper/ 目录、format 头、按 run 刷新

- 日期：2026-12-04
- 状态：accepted
- 背景：用户对照 Orbital 的 DeepWiki「Layer-1 Memory Files」页检查 keeper 实现，确认三处偏离：记忆文件在 `.agent/memory/` 而不是 Orbital 的 `orbital/`；没有 `<!--format-->` 格式头；Web 会话的 prompt 只在 runtime 创建时算一次，run 结束写回的记忆下一条消息看不到。
- 结论：
  1. Layer-1 四文件（PROJECT_STATE / DECISIONS / LESSONS / INDEX）和三个 archive 移到项目根的 `keeper/`（Orbital 用 `orbital/`，keeper 用自己的名字）。锁、run record、checkpoint 标记仍留在 `.agent/memory/`；tidy 备份放在 `keeper/backups/`。旧位置读取兼容，写入一律走新位置。
  2. 四个文件第一行写 `<!--format ...-->` 契约：代码所有、每次写盘重新断言（缺失补、过期换），不计入预算，不进入注入视图。文本为 keeper 自己的措辞（Orbital 为 GPL，只借机制不抄文案）。
  3. 每次 run 开始时重新取动态上下文（个人偏好、项目记忆、任务），作为 context sections 的尾部补丁插入；静态 system 头不变，避免缓存前缀整体失效。该实现已由并行的 loop/prompts 改动落地。
  4. 注入视图的折叠照 Orbital `memory_entries._inject`：所有 bullet 行永远保留；缩进细节只给最近 `touched` 且预算塞得下的条目，`pinned:1` 的无条件保留；bullet 本身都放不下时才按 `## ` 分段折叠，每段保留尽量多的最新条目（至少一条），其余用计数提示指向文件。预算数值仍用 D-020，不照搬 Orbital 的 soft/hard。
- 理由：与 Orbital 当前源码一致（其提交 `a915a7f5` 明确 PROJECT_STATE 放最后；DeepWiki 页面发布于 2026-09-03，顺序已过时）；format 头让 agent 打开原始文件时能看到写入契约；按 run 刷新解决 Web runtime 长驻导致的记忆陈旧。
- 注入形态（2026-12-04 用户拍板）：维持现状，所有动态段合成一条 `[keeper-context]` user 消息，不拆成逐文件 system 行，也不加 “snapshot taken when this run started” 标签。理由：Anthropic 只允许一个顶层 system，keeper 同时支持两种协议；运行期变化已由 `[keeper-context-update]` 负责，改形态的收益不足以抵消协议分叉。
- 影响：`keeper/memory.py`、`keeper/prompts.py`、`keeper/loop.py`、`keeper/tidy.py`、`keeper/tools/{memory,tidy_memory,fs}.py`、`keeper/dispatch.py`、`keeper/web/context.py` 及对应测试。
- 取代：D-020 中「记忆文件在 `.agent/memory/`」的路径前提（预算数值与整理规则不变）；D-012 的文件位置表述。
- 链接：[DeepWiki: Layer-1 Memory Files](https://deepwiki.com/zqiren/Orbital/3.1-layer-1-memory-files) · `UI_EXECUTION_PLAN.md`

## D-029 删除设置页「用户记忆」

- 日期：2026-12-04
- 状态：accepted
- 背景：设置页「用户记忆」原定只做持久化；实现后确认 keeper 运行时不消费该字段（prompt、派发、路由均不读取），页面上却写「供所有项目共享、注入每个项目」，会误导用户。用户拍板「用户记忆相关的直接删了」。
- 结论：从设置页与后端一并移除。前端删除 `GlobalSettings.tsx` 的入口、状态与编辑区，以及 Workbench agent 选择器底部指向该栏的快捷入口；后端删除 `user_memory_content` / `user_memory_enabled` 的读写与校验；相关测试与 i18n 文案同步删除。旧 `ui_settings.json` 里残留的字段按未知字段忽略，不迁移、不报错。
- 理由：keeper 没有实现字段消费，保留一个只存不用且承诺了错误行为的栏目，比删除更容易造成误解；用户明确点名删除。
- 影响：`web/src/components/GlobalSettings.tsx`、`web/src/components/workbench/WorkbenchComposer.tsx`、`web/src/i18n/strings.ts`、`keeper/web/settings_store.py`、`keeper/web/app.py`、`web/src/components/GlobalSettings.test.tsx`、`web/src/components/WorkbenchPage.test.tsx`、`tests/test_web_settings.py`、`docs/local/UI_EXECUTION_PLAN.md`。
- 取代：UI_EXECUTION_PLAN「设置页范围」中的「用户记忆」一项（11 项减为 10 项）。
- 链接：`UI_EXECUTION_PLAN.md`

## D-030 模型服务：凭据卡存储、4 个提供方与运行时接线

- 日期：2026-12-04
- 状态：accepted
- 背景：设置页「模型服务」在 UI 移植中一直只有空桩（`/providers` 回空表，卡片增删改测全部 501）。前端已按 Orbital 的凭据卡设计写好，缺的是 keeper 的后端存储与运行时接线；备用模型编辑器的可选卡片也因此一直为空。
- 结论：
  1. 提供方目录只放 4 项：DeepSeek、OpenAI、Anthropic、自定义。前三项是预填 endpoint / 协议 / 建议模型的快捷方式；任何 OpenAI 兼容服务通过「自定义」接入。运行协议仍只有 `openai` 与 `anthropic` 两种（D-026）。
  2. 卡片落 `~/.keeper/credential_cards.json`，key 明文存储、写入后 chmod 0600；所有 GET 响应只返回 `key_masked`，原始 key 不出进程。用户明确选择本地 JSON 而非 DPAPI / 只存环境变量引用。
  3. 新建或换 key 保存时，后端再真实测一次连接；失败不落盘。只改模型不重测（前端在编辑时已测过 endpoint）。
  4. 优先级照 Orbital：`KEEPER_API_KEY` / `DEEPSEEK_API_KEY` 存在时，合成只读 `env` 卡片且永远生效；没有环境 key 时，存储的默认卡片生效。`load_config(card_id=...)` 在无 env key 时先看项目卡片、再回落到默认卡片，叠加 provider / base_url / key / model。
  5. 项目注册表新增 `card_id`（`null` 表示跟随全局默认）。聊天输入区的项目模型选择器、项目设置保存都写这个字段；删除被项目引用的卡片时，该项目自动清回 `null`，删除响应在 `reassigned_projects` 里列出项目名。
  6. 切换默认卡或项目卡后，空闲的 `SessionRuntime` 立即重建 LLM 客户端；正在跑的一轮保持原客户端，下一条消息前切换。队列执行器在下次启动前排空重读配置。
  7. 备用模型维持只存储 / 展示，不做 provider 路由或自动轮换（D-026 不变）。
- 理由：前端与 Orbital 的卡片契约已经固定，后端照形状接线即可；4 个基础提供方把静态维护面压到最小；保存前重测与「env 优先」都是 Orbital 已有语义，用户已确认。key 明文落本地是个人版桌面应用的取舍，磁盘权限与 masked 输出限制了暴露面。
- 影响：新增 `keeper/provider_catalog.py`、`keeper/credentials.py`、`keeper/web/cards.py`、`keeper/web/provider_routes.py`；修改 `keeper/config.py`（`provider_id` / `api_key_source` / `card_id` 与卡片叠加）、`keeper/projects.py`（`Project.card_id` 与 `UNSET` 哨兵）、`keeper/web/app.py`（settings 字段、项目 `card_id`、路由注册）、`keeper/web/runtime.py`（`reload_model` / `reload_llm` / 按项目卡片）、`keeper/web/queue_runner.py`（按项目卡片、`reload_configs`）、`keeper/web/stubs_settings.py`（移除卡片与 providers 空桩）、`docs/local/UI_EXECUTION_PLAN.md`。
- 不做：OAuth / 一键登录（ChatGPT、TokenDance 不出现在目录里）、OpenAI Responses 协议（自定义面板选了会被 400 拒绝）、provider 自动路由。
- 已知限制：卡片创建时间与验证时间用 UTC ISO；`last_used_at` 暂不更新，列表顺序为 env → 默认 → 创建顺序。`dist/keeper/keeper.exe` 已于 2026-12-04 19:10 重打包，并在 8123 验证 `/providers` 与卡片路由。
- 链接：`UI_EXECUTION_PLAN.md` · [provider_catalog.py](../keeper/provider_catalog.py) · [credentials.py](../keeper/credentials.py)

## D-031 删除安全模式；输入区权限选择器改接全局 permission_mode

- 日期：2026-12-05
- 状态：accepted
- 背景：keeper 的硬约束本就不做 OS 沙箱；项目设置里的「安全模式」后端只接受并忽略（`PUT /projects/{id}` 的注释写明了 `safe_mode` 等 Orbital 字段被丢弃），项目载荷也不返回该字段，前端 `?? true` 使得开关恒为开、点了也不生效。真正生效的是全局 `permission_mode`（只读 / 工作区内写 / 完全访问），由 `keeper/permissions.py` 执行、`PUT /settings` 热切换。用户认为两者功能重叠，拍板删除安全模式；同时要求清空项目设置里同样不生效的 Orbital 遗留「限制」组。
- 结论：
  1. 从前端删除安全模式概念：项目设置段、新建项目开关、侧栏升级提示、审批卡的「关闭安全模式」选项，以及 `SafeModeSwitch` 组件、`safe_mode` 字段 / i18n 文案 / 相关测试。
  2. 输入区原来的「安全模式 / 完全访问」下拉改为全局 Agent 权限选择器（只读 / 工作区内写 / 完全访问），写入 `PUT /api/v2/settings {permission_mode}`，并通过新增的 `usePermissionMode` 模块级 store 与全局设置页保持同步。
  3. 项目设置「限制」组整组移除：Agent权限级别（autonomy）、安全模式、预算、文件夹访问、网络访问、沙箱外运行。这些字段 keeper 后端均不保存；`_project_payload` 里 `autonomy` 一直是硬编码的 `hands_off`。随之删除不再被引用的 `BudgetSection`、`NetworkAccessSection`、`FolderAccessSection`、`UnsandboxedRunsSection`、`AutonomyScopeHint` 组件与测试；`allowlistExecutable` 移到 `web/src/utils/executable.ts` 供审批卡继续使用。
- 理由：安全模式在 keeper 里是空转的 Orbital 遗留，保留只会让用户以为自己在改权限；全局 permission_mode 是唯一真实边界。项目设置只保留真正会保存的字段，避免「改了不生效」的误导。
- 影响：`web/src/components/{SettingsView,CreateProject,ChatView,ApprovalCard,Sidebar,GlobalSettings,AccessLevelSelect}.tsx`、`web/src/hooks/usePermissionMode.ts`（新增）、`web/src/utils/executable.ts`（新增）、`web/src/types.ts`、`web/src/i18n/strings.ts`、相关测试。后端无需改动：`PUT /settings` 的 `permission_mode` 接线与项目 PUT 的忽略逻辑保持原样。
- 验证：`npx tsc -b` 与 `npm run build` 通过。`vitest` 在本机因既存的 runner 环境问题无法启动（未改动的测试同样报 `Cannot read properties of undefined (reading 'config')`），未能跑前端用例；构建产物已更新到 `web/dist`。
- 已知限制：项目设置里的通知（仅 relay 模式）与工作台开关未动；`dist/keeper/web` 桌面打包副本与 `dist/keeper/keeper.exe` 未重新打包。
- 链接：`UI_EXECUTION_PLAN.md` · [permissions.py](../keeper/permissions.py) · [SettingsView.tsx](../web/src/components/SettingsView.tsx)

## D-032 workspace-write 越界写改为一次性审批；放宽可写范围

- 日期：2026-12-05
- 状态：accepted
- 背景：keeper 的三级权限（只读 / 工作区内写 / 完全访问）此前与 dsh 的 `workspace-write` 预设不一致：dsh 的预设是 `sandbox: workspace-write + approval: ask`，越界写问一次即可放行；keeper 则直接 `DENY`，且可写范围只有项目根。用户要求按 dsh 对齐越界审批与可写范围。
- 结论：
  1. `workspace-write` 下根外写由 `DENY` 改为 `ASK`；审批通过后用 `granted_outside_write()`（`OUTSIDE_WRITE_GRANTED` contextvar）只放行当前这次工具调用，下一次重新问。拒绝则本次不执行。
  2. `workspace-write` 的可写范围扩大为「项目根 + 平台临时目录 + `KEEPER_EXTRA_WRITABLE_ROOTS`」；额外根与工具层、`review()` 共用同一份边界，避免出现「审批说可以、工具说越界」。
  3. 机器值仍保留 `full-access`（`danger-full-access` 继续作为别名），本轮不改对外枚举值。
- 理由：越界不是永久拒绝而是问一次，与 dsh 的沙箱语义一致；一次性授权把「问」和「执行」绑定在同一次调用上，不会留下会话级越权口子。
- 影响：`keeper/permissions.py`（`extra_writable_roots`、env）、`keeper/tools/fs.py`（`extra_roots`、`granted_outside_write`）、`keeper/approval.py`（`Review.allow_outside_on_approve`、`ASK` 分支）、`keeper/loop.py`（审批后授权执行）、`keeper/cli.py`（registry 传入额外根）、`docs/PERMISSION_MODES.md`、`tests/test_permissions.py`、`tests/test_approval.py`、`tests/test_permission_flow.py`（新增）。
- 已知限制：授权只对单次调用生效，不做会话级或目录级持久授权；`read-only` 的读越界仍受工具层限制，本轮未改。
- 链接：[PERMISSION_MODES.md](PERMISSION_MODES.md) · [permissions.py](../keeper/permissions.py) · [fs.py](../keeper/tools/fs.py) · [approval.py](../keeper/approval.py)

## D-033 删除全局设置页的 Agent 权限项；只保留输入区选择器

- 日期：2026-12-05
- 状态：accepted
- 背景：D-031 把输入区改为 Agent 权限选择器，并让全局设置页保留同一个 `permission_mode` 字段、通过 `usePermissionMode` 同步。用户在实际使用中认为两处入口重复，权限只需要在发起任务的地方切换。
- 结论：删除全局设置页的「Agent 权限」区块（索引项、下拉、`GlobalSettingsPatch.permission_mode` 与加载时的同步发布）；输入区的 `AccessLevelSelect` 保留，仍是唯一入口。
- 理由：权限边界就在用户即将发起任务的输入区，一处入口足够；设置页保留只会让用户在两处看到同一开关。
- 影响：`web/src/components/GlobalSettings.tsx`、`web/src/components/GlobalSettings.test.tsx`；后端 `PUT /settings` 与 `usePermissionMode` 模块级 store 不变，`global.permissionMode.*` 文案仍由输入区使用。`web/dist` 已重新构建。
- 链接：[D-031](#d-031-删除安全模式输入区权限选择器改接全局-permission_mode) · [GlobalSettings.tsx](../web/src/components/GlobalSettings.tsx) · [AccessLevelSelect.tsx](../web/src/components/AccessLevelSelect.tsx)

## D-034 权限档位显示名由「工作区内写」改为「项目内写」

- 日期：2026-12-05
- 状态：accepted
- 背景：`workspace-write` 的边界就是项目根（加临时目录与额外根），中文名「工作区内写」容易被理解成比项目更大的概念。
- 结论：用户可见文案改为「项目内写」（英文 `Project write`）；机器值 `workspace-write` 与后端配置不变。
- 影响：`web/src/i18n/strings.ts`、`web/src/components/AccessLevelSelect.tsx`（注释）、`web/src/components/AccessLevelSelect.test.tsx`、`keeper/cli.py` 的帮助文案；`web/dist` 已重新构建。
- 链接：[PERMISSION_MODES.md](PERMISSION_MODES.md) · [strings.ts](../web/src/i18n/strings.ts)

## D-035 自定义提供商补齐服务商 ID、显示名称与协议

- 日期：2026-12-05
- 状态：accepted
- 背景：设置 → 模型服务里所有自定义配置都叫 `Custom / Self-Hosted · <model>`，接两个中转站后无法区分；对照 dsh 的「添加模型提供商」，自定义表单要求 Provider ID、显示名称与 API 协议。内置目录按用户要求不扩。
- 结论：
  1. 卡片的 `provider` 仍是目录键 `custom`；另存 `provider_id`（小写 slug，字母开头，`-`/`_` 分词，保留内置 id）与 `display_name`（留空回落到 id）。预设卡两者恒为 null。
  2. 卡片显示名改为 `<display_name> · <model>`；列表、编辑标题、项目选择器都走这个名字。
  3. `provider_id` 只是标签：不做跨卡唯一性、接口、协议或名称校验。多张卡可以共用同一个 id，也可以各自用不同的 id、名称、接口、协议和模型。
  4. 协议仍只开放 keeper 支持的 OpenAI Chat Completions 与 Anthropic Messages（D-026 不变）；表单与存储都走已有的 `protocol` 字段。
- 理由：服务商 ID 与显示名都只是给人看的标签，跨卡关系由用户自己决定；keeper 不替用户把标签当成约束。
- 影响：`keeper/provider_catalog.py`（slug 校验）、`keeper/credentials.py`（卡字段与 wire）、`keeper/web/cards.py`（创建 / 更新校验）、`web/src/{types.ts,i18n/strings.ts}`、`web/src/components/connect/{ConnectPanel.tsx,connectApi.ts}`、`web/src/components/CardList.tsx`、`tests/test_model_service.py`（新增 8 例）。`web/dist` 已重建并复制到 `dist/keeper/web`，`dist/keeper/keeper.exe` 已重打包（2026-12-05）。
- 已知限制：旧自定义卡没有 id/显示名，编辑时需补填（运行不受影响）；协议仍是两种。
- 链接：`UI_EXECUTION_PLAN.md` · [provider_catalog.py](../keeper/provider_catalog.py) · [cards.py](../keeper/web/cards.py)

## D-036 四种协议全部接通：OpenAI Chat Completions / Responses / Anthropic / Gemini

- 日期：2026-12-05
- 状态：accepted
- 背景：D-026 把内置协议层限定为 OpenAI Chat Completions 与 Anthropic Messages 两种。用户在自定义提供商表单里要求四种协议都能选、都能跑：OpenAI Chat Completions、OpenAI Responses、Anthropic Messages、Gemini API。内置提供方目录不扩，四种协议只通过自定义卡选择。
- 结论：
  1. 协议值：`openai` / `openai-responses` / `anthropic` / `gemini`；`provider_catalog.SUPPORTED_PROTOCOLS`、`credentials` 的卡校验、`create_client` 共用这一组。
  2. OpenAI Responses 走官方 `openai` SDK 的 `responses` 资源（`create` / `stream=True`）；Gemini 走官方 `google-genai`。不引入 LiteLLM 之类统一路由层。
  3. 内部会话仍是 OpenAI Chat Completions 形状；新增 `keeper/responses_adapter.py` 与 `keeper/gemini_adapter.py` 在请求前 / 响应后双向翻译，循环、压缩、统计不改。
  4. 两个新客户端都消费 SDK 流并拼回完整 `LLMResponse`，保留 `first_token_at`；非流式路径同样可用。
  5. 兼容处理：Responses 遇到推理模型 400（`temperature` 不被接受）时去掉该参数重试一次；Gemini 关闭 SDK 的自动函数调用，工具循环仍由 keeper 执行。
- 理由：官方 SDK 已经负责 wire protocol，keeper 只做形状映射；这样四种协议与现有 519 行 Anthropic adapter 同构，不引入第三方路由依赖。
- 取代：D-026 中「协议层只支持两种」的部分；D-026 其余内容保留。
- 影响：`keeper/llm.py`（`ResponsesClient` / `GeminiClient` / 工厂 / 错误分类）、`keeper/responses_adapter.py`（新增）、`keeper/gemini_adapter.py`（新增）、`keeper/provider_catalog.py`、`keeper/web/provider_routes.py`（模型探测分支与错误码）、`pyproject.toml`（`google-genai>=3.0`）、`keeper/desktop/keeper.spec`（collect_all google.genai）、`web/src/types.ts`、`web/src/i18n/strings.ts`、`web/src/components/connect/ConnectPanel.tsx`、`tests/test_{responses,gemini}_{adapter,client}.py`（新增）。`web/dist` 与 `dist/keeper` 已重建（exe 已重打包，含 google-genai）。
- 验证：新增 18 个 adapter/client 用例 + 自定义卡四协议参数化用例全部通过；本地假 HTTP 服务跑通 `/providers/check` 的 Responses 与 Gemini（模型探测 + 最小补全）与 Gemini 模型列表；`test_llm_stream` / `test_llm_parse`（2 个既存失败）/ `test_cache_warming` / `test_model_service` 一并回归。
- 已知限制：Gemini 图片仅支持 data URL / file URI；Responses 的 reasoning item 不回放（多轮推理模型可能丢思考上下文）；cache warming 仍只覆盖 Anthropic；`test_llm_anthropic.py` 的两个既存导入错误与本批无关。
- 链接：[provider_catalog.py](../keeper/provider_catalog.py) · [responses_adapter.py](../keeper/responses_adapter.py) · [gemini_adapter.py](../keeper/gemini_adapter.py) · [llm.py](../keeper/llm.py)

## D-037 模型上下文窗口挂到凭据卡，卡片优先于 env / 默认值

- 日期：2026-12-05
- 状态：accepted
- 背景：状态栏和压缩阈值一直按 65,536 token 算，但实际模型（deepseek-v4.1-flash）是 1M 窗口。根因是 `Config` 只有 `KEEPER_CONTEXT_WINDOW` 环境变量和写死的 65536 默认值，从不读模型真实窗口；用户在设置页配的凭据卡已经知道模型，却没有窗口字段。
- 结论：
  1. 凭据卡新增 `context_window`（tokens，可空）；创建 / 编辑卡片的接口接受该字段，非法值（非正整数）返回 `invalid_context_window`。
  2. `load_config()` 的优先级改为「卡片 `context_window` > `KEEPER_CONTEXT_WINDOW` > 默认 65536」。老卡片没有该字段时行为不变，仍走环境变量。
  3. 设置页模型服务卡片编辑器增加「上下文窗口（tokens）」输入；留空表示跟随环境变量 / 默认值。
  4. 上下文窗口只做展示与压缩阈值，不参与请求拦截或计费。
- 理由：D-030 已经把凭据卡定为配置面；窗口是模型属性，跟卡走比跟全局环境变量走更准确，也不会把某个模型的窗口硬编码进代码目录。
- 影响：`keeper/credentials.py`、`keeper/config.py`、`keeper/web/cards.py`、`web/src/types.ts`、`web/src/components/connect/ConnectPanel.tsx`、`web/src/components/connect/connectApi.ts`、`web/src/i18n/strings.ts`、`tests/test_model_service.py`。
- 验证：新增 4 个用例（卡片往返、非法值、卡片压过 env、无卡片字段时 env 生效）；`tests/test_model_service.py` + `tests/test_web_settings.py` 25/25；`npm run build` 通过。
- 已知限制：不会自动探测提供商侧的模型窗口；用户需在卡片里填一次，或设 `KEEPER_CONTEXT_WINDOW`。
- 链接：[config.py](../keeper/config.py) · [credentials.py](../keeper/credentials.py) · [cards.py](../keeper/web/cards.py)

## D-038 压缩在窗口 90% 触发；70% 弹提醒

- 日期：2026-12-05
- 状态：accepted
- 背景：上下文窗口按卡片配置到 1M 后，原来的触发线「窗口 − reserve_tokens」在不同窗口下比例不一致（小窗口偏早、大窗口偏晚）；用户要求统一改成模型窗口的 90%。同时希望在接近上限前给用户选择，而不是无声地自动压缩。
- 结论：
  1. 自动压缩触发线 = `context_window × 0.9`（`keeper/loop.py` 的 `COMPACT_AT_WINDOW_RATIO`）；手动 `/compact` 的摘要输入上限也用同一比例。`reserveTokens` 保留配置但不再决定触发线。
  2. 占用达到窗口 70% 时，状态栏弹一次提醒，提供「新建会话（/new）」「立即压缩（/compact）」「忽略」三个动作；忽略后同一会话不再打扰，压缩后降回 65% 以下可再次提醒。
  3. 手动压缩走 `POST /api/v2/agents/{project_id}/compact`（可带 `session_id`），与自动压缩共用 `AgentLoop.compact_now` / `_compact`；压缩期间发送的消息进 steering 队列，不并发启动新一轮。
  4. 提醒只做展示，不改变压缩时机；实际压缩仍由 loop 在请求前判断。
- 理由：90% 是用户明确指定的产品口径；把「新建 / 压缩 / 忽略」交给用户，避免在长会话里静默丢历史。
- 影响：`keeper/loop.py`、`keeper/web/app.py`、`keeper/web/runtime.py`、`web/src/components/ContextReminder.tsx`（新增）、`web/src/components/SessionStatsBar.tsx`、`web/src/components/ChatView.tsx`、`web/src/i18n/strings.ts`、`tests/test_loop_compaction.py`、`web/src/components/ContextReminder.test.tsx`（新增）。
- 验证：`tests/test_loop_compaction.py` 19/19，新增 90% 阈值与手动压缩两例；`ContextReminder` 4 例、`SessionStatsBar` 既有 8 例通过；`npm run build` 通过。
- 已知限制：手动压缩需要一次摘要 LLM 调用；压缩期间用户消息只入队，等下一次运行消费。
- 链接：[loop.py](../keeper/loop.py) · [runtime.py](../keeper/web/runtime.py) · [ContextReminder.tsx](../web/src/components/ContextReminder.tsx)

## D-039 子 agent「未安装」卡片接真实检测与 locate

- 日期：2026-12-05
- 状态：accepted
- 背景：设置页子 agent 此前只回静态名册：`installed` 恒为 `available`，安装命令与 locate 提示词为空，`locate/test` 回 501，因此「未安装」卡片永远不出现。用户要求先按 Orbital 的形态把未安装卡片做好：显示安装命令和可复制的 locate 提示词；程序由用户自己装，keeper 只负责检测、测试路径并记住位置。
- 结论：
  1. 外部 CLI（claude-code / codex / pi）真实检测：locate 覆盖优先，否则 `shutil.which`；找到后跑一次 `--version`。结果缓存 60 秒；`GET /settings/sub-agents?check=1` 与 `POST /refresh` 强制重探。
  2. 未安装卡片返回 `setup_actions` 的 `install_agent` 命令（三条 npm 命令），`install.supported=false`、`platforms=[]`。keeper 不执行 npm，只渲染命令与复制按钮。
  3. `locate-prompt` 返回 keeper 自己的中文提示词（要求 agent 用 YAML 报告 `command / target / version / env / path`）；`locate/test` 解析回答、确认可执行文件存在并真跑一次 `--version`；`PUT /locate` 接受前端 `{"answer": ...}`，Windows 上允许保存 npm 的 `.cmd` 垫片（keeper 派发本来就走垫片）。
  4. 已安装卡片不假装登录：`credential_state="unknown"`，显示「请在 <CLI> 中确认登录状态」。登录 / 登出 / 凭据仍回 501，留到下一批。
  5. 内置 loop 不再出现在子 agent 列表：它不是可安装 / 可登录的外部 CLI，设置页只管理外部 worker；`GET /settings/sub-agents` 只返回 claude-code / codex / pi。
  6. Windows 桌面壳是 `console=False` 的 GUI 进程；子进程（`claude --version` / `codex --version`、worker 派发、taskkill）统一带 `CREATE_NO_WINDOW` + `STARTUPINFO(SW_HIDE)`，避免每次探测弹出终端窗口。helper 在 `keeper/subprocess_flags.py`。
- 理由：先把机器状态如实显示出来；安装和升级属于 CLI 自己的事，keeper 不接管；登录态还没探测前不显示「已登录 / 未登录」的假结论。探测与派发都不该在 GUI 里闪黑窗。
- 影响：新增 `keeper/web/sub_agent_setup.py`、`keeper/subprocess_flags.py`；修改 `keeper/web/worker_settings.py`、`keeper/web/app.py`、`keeper/web/stubs_settings.py`、`keeper/dispatch.py`、`web/src/components/SubAgentSettings.tsx`、`keeper/desktop/keeper.spec`（过滤 google-genai 测试树并排除 transformers / sentence_transformers，修 PyInstaller 的 filelock 构建错误）。`web/dist` 已重建；`dist/keeper/keeper.exe` 已重打包（2026-12-05，旧包备份 `dist/keeper.bak-20261205-1915`）。
- 验证：`TestClient` 四接口（列表 / prompt / test / save）通过；本机 claude 2.1.331、codex 0.153.4 检出，pi 未安装；Playwright + Edge 在源码服务（8199）与打包版（8123）都走通「未检测到 → 测试 → 保存 → 变已安装」；`pytest tests/test_workers.py tests/test_sub_agent_config.py tests/test_web_settings.py` 47/47；`vitest SubAgentSettings --pool=vmForks` 85/85；`tsc -b`、`npm run build` 通过。
- 已知限制：检测只看 keeper 进程的 PATH（与派发一致），PATH 之外的副本要靠 locate；登录态未探测；打包时排除了 google-genai 的测试树，exe 由 106MB 降到 39MB，Gemini 的常规请求路径还需真机补验。
- 链接：[sub_agent_setup.py](../keeper/web/sub_agent_setup.py) · [worker_settings.py](../keeper/web/worker_settings.py) · [SubAgentSettings.tsx](../web/src/components/SubAgentSettings.tsx) · [keeper.spec](../keeper/desktop/keeper.spec)

## D-040 全局设置 Skills 接真：全局目录 + home CLI 技能只读列出 + 开关注入管理者上下文

- 日期：2026-12-05
- 状态：accepted
- 背景：设置页 Skills 此前是空桩（`GET /api/v2/skills` 回空表，上传 / 删除 / 开关 501），后端没有技能模块；前端 `GlobalSkillsSettings` / `SkillList` 已按 Orbital 契约写好。用户要求把「全局设置里的 Skills」做掉。实际消费方是管理者（内置 loop），不是另造一套分发机制。
- 结论：
  1. 新增 `keeper/skills.py` / `keeper/skill_catalog.py`，照搬 Orbital `agent/skills.py` / `agent/skill_catalog.py`：YAML frontmatter 或 `# H1` 解析、`.md` / `.zip` 安装、目录名清洗（Unicode 保留、Windows 保留名加后缀）、staging + 原子替换。
  2. keeper 自己的全局技能目录 = `keeper_home()/skills`（默认 `~/.keeper/skills`）；开关列表 = `keeper_home()/disabled-skills.json`。`~/.agents/skills`、`~/.claude/skills`、`~/.codex/skills` 三个 home 目录只读列出，删除只作用于 global；同一个真实目录被多个来源看到时记到第一行并写 `linked_from`。
  3. 四个真实接口：`GET /api/v2/skills`（四组 global/agents/claude/codex）、`POST /api/v2/skills`（multipart；上传 10 MiB，zip 解包 50 MiB / 2000 文件）、`DELETE /api/v2/skills/{dir_name}`、`PUT /api/v2/skills/enabled`。`from-project` 仍回 501，留给项目级 Skills 那批。
  4. 管理者上下文新增 `skills` 段（`prompts.context_sections`）：列出启用中且未被同名遮蔽的共享技能，路径为 SKILL.md 绝对路径；开关改完下一轮 run 生效。CLI 的 `manager_system_prompt` 同步注入。
  5. 测试隔离新增 `KEEPER_SKILLS_HOME`（对应 Orbital 的 `ORBITAL_SKILLS_HOME`），`tests/conftest.py` 指到空目录，避免开发机 home 技能污染提示词断言。
- 理由：用户要的是「全局设置页真能用」；共享的范围指来源（跨项目的全局目录 + 用户已有 CLI 目录），不是分发对象。home 目录属于其他 CLI，keeper 只读；开关只决定「还提供给不提供给管理者」。
- 影响：新增 `keeper/skills.py`、`keeper/skill_catalog.py`、`keeper/web/skills_routes.py`；修改 `keeper/prompts.py`、`keeper/web/app.py`、`keeper/web/stubs_misc.py`、`pyproject.toml`（`pyyaml>=6`）、`tests/conftest.py`。
- 验证：协议探针 `orbital/output/ui_skills_verify.py` 28/28（分组、软链 `linked_from`、md/zip 上传、409/400/413、开关落盘与 prompt 段变化、删除 / 穿越 / from-project 501）；源码 8199 与打包版 8123 的 `GET /api/v2/skills` 均返回真实 home 技能；受影响 pytest 46/46；`dist/keeper/keeper.exe` 已重打包（2026-12-05 21:08），归档中确认含 `keeper.skills` / `keeper.skill_catalog` / `keeper.web.skills_routes` 与 `yaml`。
- 已知限制：项目级 Skills（项目 `/skills` 路由、from-project、输入框 `/` 目录、worker 技能清单）仍是空桩；共享技能只注入管理者，不向派发的 worker 下发（worker 自己加载原生技能目录）；`~/.claude/skills/find-skills` 这类软链会记到 `~/.agents` 行并带 `linked_from`，claude 分组本身为空是预期。
- 链接：[skills.py](../keeper/skills.py) · [skill_catalog.py](../keeper/skill_catalog.py) · [skills_routes.py](../keeper/web/skills_routes.py) · [prompts.py](../keeper/prompts.py) · [GlobalSkillsSettings.tsx](../web/src/components/GlobalSkillsSettings.tsx)

## D-041 手机访问走 Tailscale，不做局域网直连与自建中继

- 日期：2026-12-06
- 状态：accepted
- 背景：设置页「手机配对」此前是空桩。用户明确不要局域网直连——家里 Wi-Fi 是多人共用，同网设备不应能操作 agent；需求是「配对一次，以后在外面用手机直接访问」。Orbital 的远程方案依赖云端中继，但仓库里只有 `agent_os/relay/client.py`，relay 服务端单独部署、不在检出中，keeper 也没有手机 App，照搬不可行。
- 结论：
  1. 远程访问用 Tailscale 私有网络，不自建中继，也不开放局域网。设备授权（同一 tailnet 账号）就是配对层，keeper 不额外发令牌。
  2. 桌面版 uvicorn 从监听 `0.0.0.0` 改为 `127.0.0.1`；手机通过 `tailscale serve` 把 `https://<machine>.<tailnet>.ts.net` 反代到本机 keeper 端口。请求到达 keeper 时来自回环地址，因此现有 `net_guard` 的写保护与文件接口照常可用。
  3. 新增 `keeper/web/remote_access.py`：`GET /api/v2/network/remote-access` 返回安装 / 登录 / 运行 / serve 状态与地址；`POST /api/v2/network/remote-access/serve` 执行 `tailscale serve --bg <port>`（仅回环可调用）。`GET /api/v2/network/lan-url` 固定返回 `{ip: null, error}`，避免旧客户端拿到 SPA 的 HTML。
  4. 设置页「手机配对」改名「手机访问」：未安装给下载与登录指引；已连接未发布显示一键启用；已发布显示二维码、地址与安全说明。关闭远程访问不在 Web 里做（`tailscale serve reset` 会清除用户全部 serve 配置），只在卡片里提示终端命令。
  5. Orbital 的云端中继端点（`/pairing/start`、`/pairing/devices`）保持空桩，不实现；以后若要做，按独立里程碑排。
- 理由：Tailscale 不需要公网服务器与域名，手机在外网（4G/5G）可用，且 keeper 无需对 LAN 暴露端口；相比自建 relay，这是最少代码、最少运维的可靠路径。用户已确认设备能稳定访问 Tailscale 控制面。
- 影响：新增 `keeper/web/remote_access.py`、`tests/test_remote_access.py`、`web/src/components/PairPhone.test.tsx`；修改 `keeper/web/app.py`、`keeper/web/stubs_misc.py`、`keeper/web/net_guard.py`、`keeper/desktop/main.py`、`web/src/components/PairPhone.tsx`、`web/src/i18n/strings.ts`；文档 `docs/local/UI_EXECUTION_PLAN.md`、`docs/local/UI_PORT_INVENTORY_HTTP.md`、`docs/local/UI_REQUIREMENTS.md`、`HANDOFF.local.md`。
- 验证：`tests/test_remote_access.py` 9/9（未安装、运行 + 已发布、端口不匹配、需要登录、启用动作、非回环 403、未安装 400、Serve 未启用时透传激活链接、CLI 失败透传）；`PairPhone.test.tsx` 3/3（未安装指引、启用后展示 Tailscale 地址、需要登录）；`tests/test_web_settings.py` + `tests/test_projects.py` + `test_import_order.py` 34/34；`npx tsc -b` 与 `npm run build` 通过；源码服务 8199 实测 `remote-access` 200（本机未装 Tailscale → installed=false）、`lan-url` 返回 `{ip:null,...}`、`serve` 在本机返回 400 `Tailscale is not installed`。PyInstaller 已产出 `dist-next/keeper` 并确认 PYZ 内含 `keeper.web.remote_access`；旧 `dist/keeper/keeper.exe` 正在运行，尚未换入。
- 已知限制：Tailscale 控制面在境外，国内网络可能不稳定；首次 `serve` 需要在 tailnet 后台开启 Serve（CLI 会打印 activation 链接并等待，keeper 现在把链接透传到错误里）及 HTTPS Certificates；电脑的系统代理会拦截 `*.ts.net`，需要把该域设为直连（本机已实测：走代理时 TLS 失败，`NO_PROXY` 后 200）；安卓上 Tailscale 与梯子争用唯一的 VPN 通道，只能二选一；电脑关机或 keeper 未运行时手机无法访问。真机（安卓手机外网打开）由用户完成验收。
- 链接：[remote_access.py](../keeper/web/remote_access.py) · [PairPhone.tsx](../web/src/components/PairPhone.tsx) · [net_guard.py](../keeper/web/net_guard.py) · [desktop/main.py](../keeper/desktop/main.py)

## D-042 子 agent 模型列表改实时探测，失败降级静态表

- 日期：2026-12-06
- 状态：accepted
- 背景：设置页的模型下拉此前只读 `SCHEMA` 的静态白名单。Claude Code 的兜底表每次模型代际更新就过期；Codex 则完全自由文本，填一个账号门禁不接受的 ID 保存成功、每次派发却 400，而且失败是静默的。用户问「Orbital 怎么做」，确认要按它的实时探测形态补齐，并接受 150ms 预算 + 后台 WS 刷新。
- 结论：
  1. Claude Code：启动 `claude --output-format stream-json --verbose --input-format stream-json`（临时目录），发 `control_request initialize`，取 `models[].value` 作值、`displayName`（缺版本时用 `description` 头部）作标签；跳过 `default`、按值去重；显示名重复时追加 ` · value` 区分。
  2. Codex：启动 `codex app-server`，走 `initialize → initialized → model/list {"includeHidden": false}`，取 `result.data[].id`。
  3. 两个探测都遵循「协议层 / spawn 层永不抛 / TTL 缓存」：成功 600s，失败 60s，按 binary 路径做 key；超时和异常统一杀整棵进程树（Windows `taskkill /T /F`，POSIX killpg）。
  4. 设置页 `GET /settings/sub-agents` 最多等 150ms：完成的结果直接合并；未完成的继续后台跑，结果改变 schema 时广播 `sub_agents.updated`，页面重取。探测期间返回上一次的 live schema；已保存但不在新列表里的值仍追加到 `allowed`，避免下拉空白。
  5. 保存校验：Codex 在 probe 可用时严格校验，非法值 400 并列出可用 ID；probe 不可用时退回自由文本。Claude 用 live 列表扩展静态白名单（`extra_allowed`），新代际无需改代码即可保存。
  6. 顺手修掉保存路由的字段名缺陷：前端发 `permission_mode` / `approval_mode`，SCHEMA 用 kebab-case；路由先归一化再落盘，权限模式现在真的能保存。
  7. 刷新按钮清空模型缓存；静态 `SCHEMA` 仍是最终兜底，本改动不改派发链路、不改各 CLI 自己的配置文件、不改前端生产代码。
- 理由：模型目录在账号/服务端，不在 CLI 的配置文件里；解析配置文件既拿不到可选集合，也不等于实际生效值。让 agent 用自己的协议回答，才是「跟直接用一样」。
- 影响：新增 `keeper/model_probes.py`、`keeper/process_kill.py`、`keeper/web/live_models.py`、`tests/test_model_probes.py`、`tests/test_web_live_models.py`；修改 `keeper/web/sub_agent_setup.py`（`launch_env` / `detected_binary`）、`keeper/web/worker_settings.py`、`keeper/web/app.py`、`docs/local/LIVE_MODEL_PROBES_PLAN.md`、`docs/local/UI_EXECUTION_PLAN.md`、`HANDOFF.local.md`。前端无生产代码改动。
- 验证：新增用例 28 passed / 1 skipped（Windows 跳过 POSIX 假脚本）；受影响 pytest 77 passed / 1 skipped（`test_sub_agent_config` / `test_web_settings` / `test_workers` / `test_import_order` + 两个新文件）；`vitest SubAgentSettings` 85/85；`npm run build` 通过。本机实测 claude 2.1.331 返回 4 个别名（都指向 deepseek-v4.1-flash），codex 0.153.4 返回 `gpt-5.6-sol` / `openai/gpt-6.2-sol`；设置页首次回复 0.16s（2 个后台探测），约 1.44s 后合并并广播 2 次；保存路由实测 Codex 合法 200、非法 400、Claude `permission_mode=plan` 200 且落盘为 `permission-mode`。
- 已知限制：每个 binary 冷探测一次，缓存 10 分钟；Codex app-server 协议按本机 0.153.4 验证，升级后若漂移会降级为自由文本；dsh / pi / Cursor / Kimi 仍未接实时列表；`test_dispatch.py::test_builtin_registry_and_manager_only_dispatch_tools` 仍有既存失败（工作区里别的改动给 worker 注册了 `GlobTool`，与本批无关）。
- 链接：[model_probes.py](../keeper/model_probes.py) · [live_models.py](../keeper/web/live_models.py) · [worker_settings.py](../keeper/web/worker_settings.py) · [process_kill.py](../keeper/process_kill.py)

## D-043 工具层补齐忽略规则、文件名查找与局部编辑

- 日期：2026-12-06
- 状态：accepted
- 背景：工具层的路径限制、输出截断、错误不抛异常、danger→审批都扎实，但 agent 最高频的三个动作是短板：`search` 只跳过 `.git` / `.agent` / `__pycache__`，在真实项目里会扫 `node_modules` / `dist` / `.venv`；没有按文件名找文件的工具，`list_dir` 只列一层；没有 `edit`，改一个字符也要整文件重写，而 `read_file` 默认只给 200 行 / 50KB，长文件读不全时写回会丢内容。
- 结论：
  1. 新增 `keeper/tools/ignore.py`：默认忽略目录集合 + 项目根 `.gitignore` 的简化解析（空行、`#`、`!`、尾部 `/`、前导 `/`、`* ? [...] **`），`search` / `list_dir` / `glob` 共用；显式指定的起点不过滤，因为那是用户明确要求。
  2. 新增 `GlobTool`（`glob`，只读）：pattern 相对起点，`*` 不跨 `/`、`**` 跨目录，只返回文件，遵守同一套忽略规则；注册给管理者、任务 runner 和内置 worker。
  3. 新增 `EditTool`（`edit`，write）：`old_string` 必须唯一，支持 `replace_all`；严格 UTF-8；写保护复用 `fs.ensure_writable`；原子写并保持原文件换行（CRLF 不会被改成 LF）；审批预览按替换结果生成与 `write_file` 相同的 diff。
  4. `atomic_write.atomic_write_text` 增加 `newline` 参数（默认 `None` 保持旧行为），供 `edit` 保持换行风格。
  5. worker 只加 `glob`，不加 `edit`：worker 仍用 `ScopedWriteTool` 强制 allowed/forbidden 范围；给 worker 的 `edit` 需要单独的 scoped 版本，留后续。
- 理由：搜索和查找决定 agent 能不能快速定位，局部编辑决定改代码的 token 成本与正确率。这三项不改会持续放大长任务的开销和出错率；忽略规则集中在 `ignore.py` 也避免三处各写一份。
- 影响：新增 `keeper/tools/ignore.py`、`keeper/tools/glob.py`、`keeper/tools/edit.py`；修改 `keeper/tools/fs.py`（`IGNORED_DIRS` 指向默认集合、抽出 `ensure_writable`、`search` / `list_dir` 接入忽略规则）、`keeper/tools/__init__.py`、`keeper/cli.py`、`keeper/dispatch.py`、`keeper/approval.py`、`keeper/atomic_write.py`、`README.md`；测试新增于 `tests/test_tools.py`、`tests/test_fs_m1.py`、`tests/test_permissions.py`、`tests/test_approval.py`，并更新 `tests/test_dispatch.py` 的 worker 工具集断言。
- 验证：全量 `pytest -q` = 704 passed, 2 skipped；新增用例覆盖 glob 递归/单层/忽略/截断/越界、edit 唯一性/`replace_all`/保护目录/二进制/非 UTF-8/CRLF、search 与 list 的忽略规则、edit 的根外审批预览与歧义提示。
- 已知限制：`.gitignore` 只读项目根一份，不支持嵌套和全局 ignore，取反不能恢复已被跳过目录内部的文件；`edit` 仍受 1MB 上限（`read_file` 已由 D-044 放开）；内置 worker 没有 `edit`。
- 链接：[ignore.py](../keeper/tools/ignore.py) · [glob.py](../keeper/tools/glob.py) · [edit.py](../keeper/tools/edit.py) · [fs.py](../keeper/tools/fs.py) · [approval.py](../keeper/approval.py)

## D-044 read_file 大文件流式分段，write_file 改原子写

- 日期：2026-12-06
- 状态：accepted
- 背景：D-043 收尾时确认的两处正确性问题。`read_file` 的描述写「大文件用 start_line / max_lines 分段读」，但代码在 `size > MAX_BYTES`（1MB）时直接报错，分段参数对超大文件根本用不上；`write_file` 用 `path.write_text` 直接截断写入，进程在写一半时崩溃会留下半个文件，而项目里已有 `atomic_write` 且其余存储都在用。
- 结论：
  1. `read_file` 移除 1MB 硬拒绝。先读文件头部 4096 字节判断二进制，避免把超大二进制整个载入内存。
  2. 文件 ≤ `STREAM_READ_THRESHOLD`（4MB）仍走原来的整文件读取，保留 `lines X-Y of N` 的总行数与现有行为。
  3. 文件 > 阈值走 `_stream_window`：逐行跳到 `start_line`，只收集 `max_lines` 行，内存占用与文件大小脱钩。大文件 header 不显示总行数，读到 EOF 显示 `end of file`，后面还有行时给 `continue with start_line=...`；`start_line` 超出文件末尾返回行数提示。
  4. `write_file` 改用 `atomic_write.atomic_write_text(..., newline="\n")`：同目录临时文件 + `os.replace`，失败时清理临时文件并保留原文件；换行仍固定 LF，与旧行为一致。
- 理由：分段读的意义就是不让调用方被文件大小挡住；流式窗口是唯一能同时满足「能读任意大文件」和「不把文件整个读进内存」的做法。原子写是正确性问题，不是优化——半写文件比写失败更难排查。
- 影响：修改 `keeper/tools/fs.py`（新增 `STREAM_READ_THRESHOLD`、`_stream_window`，重写 `ReadFileTool.execute` 的读取段，`WriteFileTool.execute` 改用 `atomic_write_text`）；`tests/test_fs_m1.py` 新增 4 个用例。
- 验证：全量 `pytest -q` = 708 passed, 2 skipped。新增用例覆盖大文件分段续读、读到 EOF、起始行越界，以及写入后不残留临时文件。
- 已知限制：大文件分支不显示总行数（避免为计数再扫一遍全文）；`edit` 仍受 1MB 上限，因为整文件替换需要完整读入；`search` 仍跳过 >1MB 的文件。
- 链接：[fs.py](../keeper/tools/fs.py) · [atomic_write.py](../keeper/atomic_write.py)

## D-045 MCP 连接器接真：远程 MCP 服务器、按项目启用、工具反射进管理者会话

- 日期：2026-12-06
- 状态：accepted
- 背景：设置页 11 项里只剩 MCP 连接器还是空桩。前端从 Orbital 原样复制，`ConnectorSettings`（自定义服务器表单、连接/断开、可见性）和 `ProjectConnectorToggles`（项目级启用）都已存在；后端此前只有 `GET /connectors` 空列表、`POST /connectors/custom` 等动作 501。用户要求「把 MCP client 功能做了」「尽量参照现有实现」，因此按 Orbital connectors 的结构（`manager.py` 的连接/探测/缓存 + `reflection.py` 的工具反射/风险分类，GPL 只借设计）落到 keeper 自己的同步工具层与审批层。
- 结论：
  1. 只做远程 Streamable HTTP 自定义服务器，`auth_type` 为 `none`；表单里的 `oauth2` 仍可保存，但连接时明确报「keeper 目前只支持未认证的自定义 MCP 服务器」，不假装成功。stdio 本地服务器留后续（现有表单没有命令输入口）。
  2. 存储 `~/.keeper/mcp_connectors.json`（`atomic_write_text`，损坏/坏条目读为空或跳过，下一次保存自愈）：`id=custom-<slug>`、name、url、auth_type、connected、last_error、tools 缓存、tool_overrides、access。id 冲突直接 400。
  3. Web 路由新增 `keeper/web/connector_routes.py`：`GET /connectors` 返回真实卡片；`POST /connectors/custom` 添加；`DELETE /connectors/custom/{cid}` 删除；`POST /{cid}/connect` 真连 + `tools/list` 并缓存工具；`POST /{cid}/disconnect` 清缓存；`PUT /{cid}/access` 存 `all|selected`；`GET /connectors/agents` 只返回内置管理者 `keeper`。`agent-held` 仍是空数组（keeper 不探测 CLI 自己持有的 MCP）。
  4. 按项目启用：`Project` 新增 `enabled_connectors`（`projects.json` 持久化、旧文件缺字段读为空、`set_project` 支持置空），沿用前端已有的项目设置连接器开关；只有「已连接 + 本项目启用 + access 允许」的服务器才进入该项目的工具表。连接/断开/删除/改 access/改项目开关都会重建已打开会话的工具注册表。
  5. 工具反射：每个缓存工具生成 `mcp__<connector-id>__<tool>`（非法字符替换、超过 64 字符加 8 位哈希）；风险分类优先级 `tool_overrides` → MCP `readOnlyHint` → 默认 `external`（fail-closed）。`external` 是新增的 danger 级别：远端写入边界 keeper 看不到，因此工作区写模式下每次都弹审批（即使参数里恰好有 `path` 也不当成根内写），完全访问放行，只读模式拒绝。工具执行失败一律转成 `ToolResult` 错误文本，不向上抛。
  6. 同步/异步桥：`keeper/mcp_connectors.py` 起一个懒启动的守护事件循环线程，`Tool.execute` 在工作线程里阻塞等待该循环上的 MCP 会话；每次探测/调用各自打开并关闭 session（MCP transport 与任务绑定，不做跨任务缓存），探测上限 30s、调用 60s。MCP SDK 在 opener 内延迟导入，缺包时只有连接器功能不可用，keeper 其余功能照常启动。
  7. `_build_registry` 按 root 查项目并追加 MCP 工具，所以 Web 聊天、队列执行、CLI chat / manager / task 都自动生效；`pyproject.toml` 增加 `mcp>=2.3,<3`，`keeper.spec` 用 `collect_all('mcp')` 保证冻结版带齐传输模块。
- 理由：连接器不是「设置页展示」，而是要真的把外部工具交给管理者；如果只做配置和探测、不接运行时，就是假功能。沿用 Orbital 的「全局连接、项目启用、工具反射、失败关闭」四件事，能让 keeper 的安全边界与已有审批语义一致，也避免新造一套权限模型。
- 影响：新增 `keeper/mcp_connectors.py`、`keeper/web/connector_routes.py`、`tests/test_mcp_connectors.py`、`tests/test_web_connectors.py`；修改 `keeper/projects.py`（`enabled_connectors`）、`keeper/web/app.py`（项目载荷/保存、路由注册、运行时重建）、`keeper/web/runtime.py`（`rebuild_registry`）、`keeper/web/scratch.py`（保留字段）、`keeper/web/stubs_settings.py`（删除连接器空桩，保留 `agent-held`）、`keeper/cli.py`（`_build_registry` 与 CLI manager）、`pyproject.toml`、`keeper/desktop/keeper.spec`。
- 验证：新增 24 个用例（存储/损坏自愈/URL 与重复校验/探测成功与失败/OAuth 明确拒绝/命名/风险分类/结果渲染/项目启用/路由 CRUD/access/项目 `enabled_connectors` 往返）；全量 `pytest -q` = 738 passed, 2 skipped。另起本机 `MCPServer(streamable-http)` 实测：探测出 `echo`（read）与 `write_note`（write），`mcp__custom-live-demo__echo` 调用返回 `echo: hi`；TestClient 走通 add → connect → list → agents。前端无生产代码改动。
- 已知限制：只支持 Streamable HTTP，不支持 stdio / SSE / 认证（OAuth token、header）；工具列表在 Connect 时缓存，服务器换工具后需断开重连；`agent-held` 仍为空桩；令牌/密钥类服务器暂不可用。`dist/keeper/keeper.exe` 未重打包（spec 已更新，下次构建带上 `mcp`）。
- 链接：[mcp_connectors.py](../keeper/mcp_connectors.py) · [connector_routes.py](../keeper/web/connector_routes.py) · [projects.py](../keeper/projects.py) · [runtime.py](../keeper/web/runtime.py) · [keeper.spec](../keeper/desktop/keeper.spec)

## D-046 多会话并行放回范围：每会话一个 runtime

- 日期：2026-12-06
- 状态：accepted
- 背景：keeper 的 Web 聊天目前是「一个项目一个 `SessionRuntime`，只跑管理者 `AgentLoop`」；用户要求照 Orbital 在聊天里 pin 子 agent 直接对话、子 agent 是持久会话可续跑、同一项目可以多会话并存。D-025 结论把「多会话并行」列为不做，D-027 说其余排除项在用户点名前继续有效；用户在 2026-12-06 的会话交接里已明确把多会话并行放回范围（`docs/local/AGENT_SESSION_PORT_HANDOFF.local.md`「已定」第 1 条）。
- 选项：
  - A 维持 D-025：同一项目同一时刻只允许一个会话。
  - B 放回多会话并行：每个会话一个 runtime，按 `agent` 选择管理者 loop 或 worker transport（采用）。
- 结论：
  1. `RuntimeRegistry` 从「每项目一个 `SessionRuntime`」改为按 `(project_id, session_id)` 管理多个 runtime；同一项目可同时存在一个管理者会话和一个/多个 worker 会话，互不串状态。
  2. 每个会话的 runtime 按会话元数据的 `agent` 选择执行体：`manager` 走现有 `AgentLoop`；worker slug 走对应的 `AgentTransport`（Claude Code / Codex，Batch 1/3）。
  3. 项目级任务队列仍保持「同一项目同时一条」的既有约束；多会话并行指聊天会话并行，不是队列并发。
  4. 会话创建、切换、关闭：关闭时停止对应 transport 并清理进程树。管理者会话与 worker 会话统一落在 `.agent/sessions/<id>.jsonl`，靠 `agent` 字段区分归属，历史可回看。
  5. 会话元数据的 `agent` 只做追加：旧文件没有该字段时，`model=="worker"` 读作内置 worker（`built-in`），其余读作 `manager`，不做文件迁移。
- 理由：Orbital 已验证同一项目多会话、按 pin 路由的形态；用户明确要求；不改变项目记忆、worker 不可递归、派发即审批和队列语义。
- 影响：后续 Batch 4/5 修改 `keeper/web/runtime.py`、`keeper/web/app.py`；本批已修改 `keeper/session.py`（`agent` / `pinned_target`）与 `keeper/dispatch.py`（内置 worker 会话记 `agent=worker.slug`）。新增 `keeper/transports/base.py` 作为 transport 契约。
- 验证：`pytest -q` = 767 passed, 2 skipped。新增 `tests/test_transports.py`（事件集合、抽象面、默认 `resume` / 审批 no-op）与 `tests/test_session_agent.py`（agent / pin 往返、`meta_update`、旧会话推断）。
- 取代：D-025 结论中「多会话并行不做」一项；D-027 中「其余排除项在用户点名前继续有效」对多会话并行的适用。D-025 的其余约束与 D-027 的整体定位不变。
- 链接：`AGENT_SESSION_PORT_HANDOFF.local.md` · [transports/base.py](../keeper/transports/base.py) · [session.py](../keeper/session.py)

## D-047 会话 pin 语义：`pinned_target` 是路由状态

- 日期：2026-12-06
- 状态：accepted
- 背景：前端 `ChatView` / `PinTargetSelect` 已按 Orbital 的 wire shape 从上游复制到位；后端 `/api/v2/agents/available` 还返回空数组、`/inject` 忽略 `target`、没有会话 PATCH 路由，pin 无处保存。用户目标是在聊天里 pin 任一已安装子 agent 并直接对话。
- 选项：
  - A 每个项目一个固定 worker，不做会话级选择。
  - B 会话级 `pinned_target`，照 Orbital spec 074 的三态语义（采用）。
- 结论：
  1. `pinned_target` 是会话级的「正在和谁说话」选择，存会话元数据：`None` = 管理者，slug = 该 worker。一个会话同一时刻只有一个 pin。
  2. 三态 PATCH：字段缺省 = 不动；显式 `null` = 取消 pin；slug = pin。slug 必须已安装且不能是管理者自身。
  3. 项目级 `default_pinned_target` 是新建会话的默认 pin；`effective_pinned_target` 是考虑 worker 可用性后的实际值，新建会话继承它。
  4. 直发（`/inject` 带 `target`）时 `initiator="user_pinned"`：消息只进 worker，管理者在该回合不参与、不被唤醒。
  5. pin 只是路由，不改变会话历史归属：会话的 `agent` 字段不因 pin 改写，切换 pin 只影响后续消息，不重写已有历史。
- 理由：照 Orbital 的字段名与三态语义，前端已按此实现；pin 是显示/路由状态，不是身份或存储分区，放会话元数据可以随 append-only JSONL 持久化。
- 影响：Batch 5 的 `PATCH /agents/{project_id}/sessions/{session_id}`、`/agents/available`、`/inject` 与会话列表；Batch 6 的前端接线。`Session.set_pinned_target` 已在本批实现，用追加的 `meta_update` 记录持久化，显式 `null` 表示取消。
- 取代：无。
- 链接：`AGENT_SESSION_PORT_HANDOFF.local.md` · [session.py](../keeper/session.py) · Orbital `agent_os/agent/session.py`（`set_pinned_target`）

## D-048 `user_pinned` 直连回合的记忆记录照 Orbital 路径

- 日期：2026-12-06
- 状态：accepted
- 背景：keeper 现在只有管理者聊天和任务运行结束后的记忆记录回合；如果给直连 worker 会话另写一套写记忆逻辑，会绕开 D-020/D-022 已有的工具白名单、备份、id 守恒与 run record。Orbital 对 `user_pinned` 回合用 lifecycle observer，在 worker 回合结束后触发同一个记忆记录回合，不另造规则。
- 选项：
  - A 直连回合不写记忆，只把对话留在会话 JSONL。
  - B 直连回合结束后走 keeper 现有记录回合的同一套约束（采用）。
- 结论：
  1. `user_pinned` 回合结束后触发记忆记录，复用 keeper 现有运行结束记录回合（`keeper/tidy.py` / record round）的同一套工具白名单、备份、id 守恒与 run record，不新增写入通道。
  2. 记录回合以 `initiator="user_pinned"` 标记；该回合结束时管理者不参与、不被唤醒，与直连语义一致。
  3. worker 私有 `MEMORY.md` 与项目共享记忆的边界、禁写 Layer-1 的约束不变。
  4. 记忆记录失败只告警，不影响已完成的对话；有 run record 可回滚。
- 理由：用户明确要求照 Orbital 的 `user_pinned` 路径走、不另造规则；复用现有记录回合才能让审计、回滚与管理者回合保持一致。
- 影响：Batch 5 的路由层与记忆记录接线；不新增存储格式，不改 `tidy` 的写入约束。
- 取代：无。
- 链接：`AGENT_SESSION_PORT_HANDOFF.local.md` · [tidy.py](../keeper/tidy.py) · Orbital `agent_os/daemon_v2/lifecycle_observer.py`

## D-049 执行中审批与中断：`permission_request` 事件 + interrupt

- 日期：2026-12-06
- 状态：accepted
- 背景：keeper 现有审批只覆盖管理者 loop 的工具调用（`WebApprover` + `/approve` `/deny`）；一次性 CLI 派发收最终文本，没有事件流，也无法在执行中审批或取消。用户要求执行过程（文字、工具、审批、进度）可见，执行中可以审批、插话、取消。
- 选项：
  - A 派发即审批、执行中完全 hands-off（现状）。
  - B 把 transport 的逐工具审批桥成事件，支持执行中审批与中断（采用）。
- 结论：
  1. transport 的审批统一走 `TransportEvent(event_type="permission_request")`；路由层转成 WS `approval.request`，`/approve` `/deny` 解析后经 `respond_to_permission(permission_id, approved)` 回传。
  2. 审批超时默认拒绝（fail-closed），与 keeper 现有审批一致；拒绝后不得原样重试。
  3. 审批期间用户插话按 keeper 现有 interruption 规则处理：视为对该工具调用的拒绝，并把文本作为 steering 送入当前回合。
  4. `interrupt` 停止当前回合、杀掉 transport 的进程树（复用 `keeper/process_kill.py`），保留已输出的文字与工具卡片历史。
  5. 中断回合的记忆记录与用量按实际已发生部分处理，不把半截回合当成完成。
- 理由：执行中审批与取消是「执行过程可见、可控」的核心；照 Orbital 的 `permission_request` 形状，前端 `ApprovalCard` 已存在，只需后端接线。
- 影响：Batch 2/3 的 transport 实现与 Batch 5 的路由；复用 `keeper/process_kill.py`、`keeper/claude_sdk.native_claude_cli`。`AgentTransport.respond_to_permission` 已在本批的接口中定义，默认 no-op 表示该 transport 不逐工具审批。
- 取代：无。
- 链接：`AGENT_SESSION_PORT_HANDOFF.local.md` · [transports/base.py](../keeper/transports/base.py) · [process_kill.py](../keeper/process_kill.py) · Orbital `agent_os/agent/transports/sdk_transport.py`

## D-050 任务队列照 Orbital：任务只带 agent / priority / review，模型与权限跟 agent 设置

- 日期：2026-12-06
- 状态：accepted
- 背景：用户发现任务页无法指定执行者、模型、权限，且「置顶」勾选无效。核对 Orbital 的 `agent_os/queue/models.py` 与 `queue/store.py` 后确认：Orbital 的队列项只有 `agent`、`priority`、`review_before_advance` 三个任务级字段，模型/effort/权限都在每个 agent 的全局配置里，不是每条任务一份。
- 选项：
  - A 给 keeper 新增任务级 model / effort / permission 字段。
  - B 照 Orbital：任务只选执行者，模型与权限来自 agent 设置（采用）。
- 结论：
  1. `Task` 增加 `priority` 与 `review_before_advance`，`priority == 1` 时插到 running 之后、所有 queued 之前；其余追加。与 Orbital `queue/store.py` `add_item` 一致。
  2. `/api/v2/agents/available` 返回真实安装状态，任务页与聊天页的选人控件恢复；选中项存入 `Task.worker`。
  3. 不新增任务级模型/权限字段。管理者的模型来自项目凭据卡、权限来自 `permission_mode`；外部 worker 的模型/effort/permission 来自设置页的 per-agent 配置。
  4. `review_before_advance` 按 Orbital 实现：用户指派的外部 worker 跑完后不直接结案，管理者在新会话里复核并调用 `complete_task` / `block_task`；复核失败 fail-closed 成 blocked。内置 loop 不受影响。
  5. 队列照 Orbital dispatcher 自动推进（一次一条、跑完取下一条），支持 paused / resume / 定时恢复；派发审批改走 `SyncApproverAdapter`，任务页新增队列审批卡。
- 理由：用户明确要求照 Orbital 做；在 agent 设置已经能表达模型/权限的地方重复造任务级字段，会让两处配置互相冲突。
- 影响：`keeper/tasks.py`、`keeper/web/queue.py`、`keeper/web/app.py`、`keeper/web/sub_agent_setup.py`、`tests/test_tasks.py`、`docs/local/TASK_QUEUE_GAP.md`。
- 取代：无。
- 链接：`TASK_QUEUE_GAP.md`（开发期记录，不随仓库发布） · Orbital `agent_os/queue/models.py` · `agent_os/queue/store.py`

## D-051 子 agent 可用性/额度探测与 pin 路由换执行体

- 日期：2026-12-07
- 状态：accepted
- 背景：Batch 5 要让 `/api/v2/agents/available` 返回真实数据、会话 PATCH 保存 pin、`/inject` 带 `target` 直发 worker，并让聊天收到的 wire shape 与前端复制的 Orbital 组件一致。Batch 4 的 runtime 只按会话的 `agent` 选择执行体；而 D-047 规定 pin 不改写 `agent`，所以「管理者会话 pin 到 worker」需要额外的路由规则。
- 选项：
  - A 每个会话同时常驻管理者和 worker 两个执行体（Orbital 的形态）。
  - B 一个会话一个执行体，按 `agent` / `pinned_target` 选择，pin 改变时换执行体（采用）。
- 结论：
  1. ~~会话执行体由 `agent` 与 `pinned_target` 共同决定，pin 改变时换执行体~~（由 D-052 取代：管理者与 worker 在同一会话并存，pin 只路由）。
  2. ~~PATCH 保存 pin 后立即换执行体，正在跑回合时 409 busy~~（由 D-052 取代：不换执行体，不拒绝发送）。
  3. `/agents/available` 的登录状态是真实探测：`claude auth status --json` 读 `loggedIn`（兼容多行 JSON），`codex login status` 用退出码；探测超时 / 无法判断记为 `unknown`，仍视为可运行，只有明确的未登录才给 `not_ready.signed_out`。
  4. 订阅额度只返回能拿到的读数：claude 来自 SDK `RateLimitEvent`，codex 来自 `account/rateLimits/read` 的读穿请求与 `account/rateLimits/updated` 的稀疏推送；快照只存进程内，重启后没有读数（前端显示「无读数」）。API key 登录的 codex 账号没有额度读数，读穿请求返回空。
  5. worker 回合的 wire shape 照 Orbital spec 100 / 195：思考与工具走 `chat.stream_delta`（`worker: true`）/ `agent.activity`（`category: "agent_output"` + `worker_event`），可见文字在回合结束发一条 `chat.sub_agent_message`，生命周期走 `sub_agent.dispatched/completed/error/failed/stopped/turn_interrupted` 与 `sub_agent.status`。
- 理由：一个会话一个执行体与 Batch 4 的 runtime 模型、进程树管理、审批解析一致；同时常驻两套执行体会让同一 JSONL 出现两个 append 句柄和两套审批，复杂度不成比例。登录/额度策略与 Orbital 一致，只有在能确定时才下结论。
- 影响：`keeper/web/runtime.py`（`ensure_executor` / `create_chat_session`）、`keeper/web/worker_runtime.py`、`keeper/web/agent_quota.py`、`keeper/web/sub_agent_setup.py`、`keeper/web/pinned_memory.py`、`keeper/web/app.py`、`keeper/web/history.py`、`keeper/session.py`、`keeper/projects.py`、两个 transport 的 rate-limit sink。
- 验证：`pytest -q` = 851 passed, 2 skipped。真机冒烟：pin → 直发 Claude Code（`B5-OK`）→ 会话列表 `agent=manager` / `pinned_target=claude-code` → transcript 2 条 → 审批 Write（通过、文件落地）→ 取消（文件未落地）；假 transport 的 WebSocket 探针收到全部事件类型。
- 取代：无。
- 链接：`AGENT_SESSION_PORT_HANDOFF.local.md` · [agent_quota.py](../keeper/web/agent_quota.py) · [pinned_memory.py](../keeper/web/pinned_memory.py) · Orbital `agent_os/daemon_v2/quota_store.py`

## D-052 会话模型照 Orbital：管理者与 worker 同会话并存，pin 只路由

- 日期：2026-12-07
- 状态：accepted；取代 D-051 的结论 1 / 2
- 背景：D-051 曾把「一个会话一个执行体」当作 keeper 的实现约束，pin 改变时关闭旧 runtime、正在跑回合时返回 409。用户指出 Orbital 不是这样：同一个聊天会话里管理者与 worker 并存，`pinned_target` 只决定下一条消息发给谁；管理者在 pin 期间不参与该回合，但会话、历史和 runtime 都不换。
- 选项：
  - A 一个会话一个执行体，pin 改变时换执行体（D-051，已否定）。
  - B 一个会话一个 `SessionRuntime`，它同时持有管理者的 `AgentLoop` 和按 slug 惰性创建的 worker transport，pin 只路由（采用，照 Orbital）。
- 结论：
  1. 聊天会话永远是管理者会话（`agent="manager"`）。`SessionRuntime` 拥有这条会话的 JSONL、管理循环和统计；worker 是它按 `pinned_target` 惰性创建的 actor（`WorkerSessionRuntime(owns_session=False)`），共享同一个 `Session` 对象与 append 句柄。
  2. 发送带 `target` → 直接交给该 worker actor（`initiator="user_pinned"`，管理者不跑该回合）；不带 `target` → 管理者循环。**pin 切换不关闭、不重建任何 actor，也不返回 409**。多个 worker actor 可以同时存在（例如 claude-code 正在跑、用户改 pin 到 codex 再发）。
  3. PATCH 保存 pin 只写会话元数据与项目默认，不碰 runtime。
  4. 关闭会话时关闭管理循环和全部 worker actor；worker actor 不关闭共享会话文件。
  5. 运行中排队照 Orbital：普通 mid-turn 发送进 `_queue`（`GET /pending` 可读，`pending/cancel` / `send-now` 可操作），只有审批中的插话才 `steer()` 进当前回合（D-049）。
- 理由：用户明确要求全照 Orbital；同会话并存才能让 pin 切换、取消、审批和历史都落在同一个会话里，不需要换执行体、也不会误杀正在跑的回合。
- 影响：`keeper/web/runtime.py`（`SessionRuntime` 持有 `_workers`、聚合状态、审批/排队转发）、`keeper/web/worker_runtime.py`（`owns_session=False`、排队元数据）、`keeper/web/app.py`（inject / PATCH / pending / status / context 走共享会话）。
- 验证：`pytest -q` = 851 passed, 2 skipped；Batch 5 真机链路与 WebSocket 探针仍通过。
- 取代：D-051 结论 1、2。
- 链接：`AGENT_SESSION_PORT_HANDOFF.local.md` · Orbital `agent_os/daemon_v2/agent_manager.py`

## D-053 删除项目目标/项目规则；项目路由规则落盘并注入管理者上下文

- 日期：2026-12-07
- 状态：accepted
- 背景：设置页的「项目目标」（`project_goals_content`）、「项目规则」（`user_directives_content`）与新建项目的 `instructions` 都不落盘、也不被 prompt 消费；「子Agent派发指示」（`sub_agent_deployment_instructions`）只在前端存在，Web 的保存路由与 `PromptPlan` 都不读。用户要求删掉前两者，并按 Orbital 的 `sub_agent_deployment_instructions` 把路由规则接通。
- 结论：
  1. 删除 `Project.instructions`、`project_goals_content`、`user_directives_content`，以及设置页对应 section 和新建项目的 Instructions 字段。
  2. `Project` 新增 `sub_agent_deployment_instructions`，随项目注册表落盘，保存时 strip。
  3. `context_sections()` 新增 `routing` 段：每次调用按项目根读注册表，渲染为「## 路由规则」，作为动态上下文注入管理者会话；设置页改名「路由规则」（英文 Routing rules）。
  4. CLI `project register/set` 的 `--instructions` 改为 `--routing-rules`；`manager_system_prompt` 的部署指令段改为路由规则段。
- 理由：Orbital 的 deployment instructions 是真实注入路径；keeper 此前的三个字段都是死配置，留着只会误导用户。路由规则作为动态段注入，设置页改完会在下一个 step 的上下文补丁里生效，不需要重开会话。
- 影响：`keeper/projects.py`、`keeper/prompts.py`、`keeper/web/app.py`、`keeper/web/scratch.py`、`keeper/cli.py`、`web/src/components/SettingsView.tsx`、`web/src/components/CreateProject.tsx`、`web/src/types.ts`、`web/src/i18n/strings.ts`、相关测试。
- 验证：`pytest -q` = 854 passed, 2 skipped；`npm run build`（tsc + vite）通过。vitest 在当前环境启动失败（纯 i18n 用例同样报 `Cannot read properties of undefined (reading 'config')`），与本次改动无关，待单独排查。
- 取代：无。
- 链接：Orbital `agent_os/agent/prompt_builder.py` `_sub_agents` · [prompts.py](../keeper/prompts.py) · [projects.py](../keeper/projects.py)

## D-054 项目级 Skills：项目 keeper/skills、目录/上传/删除、`/` 目录与注入

- 日期：2026-12-07
- 状态：accepted
- 背景：D-040 只做了全局设置页的 Skills，项目 `/skills`、`skill-catalog`、`from-project`、输入框 `/` 技能目录仍是空桩（D-040 已知限制）。用户要求先做项目级 Skills。
- 选项：
  - A 项目技能放项目根的 `keeper/skills/`（采用），与 D-028 的 Layer-1 记忆目录同名，随项目走。
  - B 放 `~/.keeper/projects/<id>/skills/`，与项目目录分离；需要额外映射，换工作区就丢。
- 结论：
  1. 项目技能目录 = `<project root>/keeper/skills`；`SkillCatalog` 的优先级是项目 → 工作区原生 `.claude/skills` / `.agents/skills` → 全局 `~/.keeper/skills` → `~/.agents` / `~/.claude` / `~/.codex`。同名先到先得，项目技能遮蔽共享技能。
  2. 设置页项目 Skills 只列项目目录：`GET/POST/DELETE /api/v2/projects/{pid}/skills`；上传沿用全局的 `.md` / `.zip` 规则（10 MiB / 50 MiB / 2000 文件）。
  3. `GET /api/v2/projects/{pid}/skill-catalog` 返回上述合并目录，供输入框 `/` 选择；`?worker=` 先接受但不折入 worker 自己上报的命令（keeper 的 transport 尚未上报，留后续）。
  4. `POST /api/v2/skills/from-project` 把项目技能整个文件夹复制进全局目录，保留兄弟文件；同名 409，`overwrite: true` 才替换。
  5. 管理者 prompt 的「技能」段：项目技能在前（工作区原生目录不列，和 Orbital 一致），共享技能按同名遮蔽过滤；Quick Tasks 只列共享技能。
  6. `/inject` 接受 `skill: {key, path}`，按项目 catalog 重新解析路径（伪造路径 422），在用户文本前加 `<use_skill>` 指针块；项目根外的共享技能把 SKILL.md 内联（上限 32 KiB），避免 workspace 读边界挡住。
- 理由：项目技能属于项目资产，跟 `keeper/` 记忆放在一起最直观；catalog 合并和遮蔽规则照 Orbital，输入框 `/` 与注入共用同一份目录，前端不用改协议。
- 影响：`keeper/skills.py`、`keeper/skill_catalog.py`、`keeper/skill_prefix.py`、`keeper/prompts.py`、`keeper/web/project_skills_routes.py`、`keeper/web/app.py`、`keeper/web/stubs_projects.py`、`keeper/web/stubs_misc.py`、`tests/test_web_project_skills.py`。
- 验证：新增 12 个用例；全量 `pytest -q` = 872 passed, 12 skipped，另有 5 个 MCP 连接器用例失败（`fake_open` 缺 `loopback` 参数 / 真连 example.com 的既有脏工作区问题，与本次改动无关）。
- 取代：D-040 的「项目级 Skills 仍空桩」限制。
- 链接：[skills.py](../keeper/skills.py) · [skill_catalog.py](../keeper/skill_catalog.py) · [skill_prefix.py](../keeper/skill_prefix.py) · [project_skills_routes.py](../keeper/web/project_skills_routes.py) · Orbital `agent_os/agent/skill_catalog.py`

## D-055 项目删除/排序与文件管理动作接真

- 日期：2026-12-07
- 状态：accepted
- 背景：项目页与文件管理里已有完整前端交互，但后端仍是空桩——删除项目、侧栏拖拽排序、在资源管理器中显示、浏览器打开 HTML、上传（文件面板与聊天附件共用）都回 501。用户要求「项目 / 文件管理里没接的动作补上」，并优先参照 Orbital 现有实现。
- 结论：
  1. `Project` 新增 `sort_key`；`POST /api/v2/projects/reorder` 一次写入完整顺序，列表按「快速工作区 → sort_key → 注册顺序」稳定排序。设置页的每次保存（`set_project` 重建 Project）保留 `sort_key`。
  2. `DELETE /api/v2/projects/{project_id}`：先关该项目的 runtime 与队列 runner，再删注册表条目，最后只删工作区里的 `.agent/`（会话、任务队列、锁、run record）。保留用户文件与 `keeper/` 项目记忆——记忆是用户可见内容，而且在 keeper 仓库自己作为工作区时，`keeper/` 就是源码目录。
  3. 文件路由此前只缺动作：新增 `POST /files/reveal`、`POST /files/open-in-browser`（照 Orbital 的 relay 拒绝、realpath 包含、仅 HTML、外来 Origin 拒绝）与 `POST /files/upload`（10 MB，落 `<workspace>/uploads/`，realpath 防符号链接逃逸）。
  4. 删掉 `stubs_projects.py` 里对应的 501 空桩；文件历史仍是空桩。
- 理由：这些动作前端已经接好，缺的只是后端；直接照 Orbital 实现，协议形状不用改前端。删除范围刻意保守：Orbital 删整个 `orbital/`，keeper 的对应目录与包名/记忆目录重叠，整体删除会误删源码。
- 影响：`keeper/projects.py`、`keeper/web/app.py`、`keeper/web/files.py`、`keeper/web/queue_runner.py`、`keeper/web/stubs_projects.py`。
- 验证：合成项目功能冒烟通过（排序、上传落盘、删除只清 `.agent/`、快速工作区 403）；`pytest` 相关子集 215 passed，2 个 MCP 连接器失败为既有脏工作区问题（见 D-054 验证）。
- 取代：无。
- 链接：[projects.py](../keeper/projects.py) · [files.py](../keeper/web/files.py) · Orbital `agent_os/api/routes/files_v2.py`、`agent_os/daemon_v2/project_store.py`、`agent_os/api/routes/agents_v2.py`

## D-056 MCP 连接器补齐：stdio / SSE / 静态请求头 / OAuth 2.1 / agent-held

- 日期：2026-12-07
- 状态：accepted
- 背景：D-045 只接了未认证的远程 Streamable HTTP，已知限制写明「stdio / SSE / 认证（OAuth token、header）未做，`agent-held` 仍空表」。设置页表单也只有 name + URL + auth_type。用户要求把缺口补上，并优先参照现有实现。
- 结论：
  1. 传输方式成为连接器的一等字段 `transport`：`streamable-http`（默认，旧文件缺省即此）、`sse`（旧版 HTTP+SSE）、`stdio`（本地子进程）。stdio 保存 `command` / `args` / `env` / `cwd`，不保存 URL；两种 HTTP 传输仍要求 http(s) URL。stdio 不接受 `oauth2`（本地进程用 env 传凭据），表单会隐藏认证选择。
  2. 静态请求头：HTTP / SSE 连接器可存 `headers`（如 `Authorization: Bearer …`、租户头），每次会话都带上。卡片只回 `header_names` / `env_names`，值不回传。
  3. OAuth 2.1 用 MCP SDK 自带的 `OAuthClientProvider`（protected-resource / AS 元数据发现、动态客户端注册、PKCE、刷新），keeper 只提供两件东西：一个 `127.0.0.1` 一次性回调监听器（先绑定端口再生成 redirect URI），和一个 `keeper_home()/mcp_oauth.json` 的 `TokenStorage`（原子写，POSIX 下 0600）。Connect 仍是前端已有的阻塞请求，最长 300s 等浏览器授权；工具调用复用已存 token，需要重新授权时返回卡片可显示的错误。Disconnect / Remove 会清 token。
  4. `agent-held` 接真：新增 `keeper/agent_connectors.py`（只存名字与状态，不存 URL/命令/env）。Claude SDK transport 从每轮 `init` 的 `mcp_servers` 记录，遇 `pending` 时回合结束后补一次 `get_mcp_status`；Codex transport 在线程打开后后台发一次 `mcpServerStatus/list`。`worker_runtime` 给两种 transport 挂上 sink，`GET /api/v2/connectors/agent-held` 从注册表读，不再返回空数组。
  5. 表单增加传输方式选择与按传输切换的输入：远程为 URL + 认证 + 请求头；本地为命令 / 参数（每行一个）/ 环境变量（`KEY=value`）/ 工作目录。
- 理由：MCP SDK（2.3.0）已经实现三种传输和完整 OAuth 协议，keeper 不应自造；Orbital 的 connector manager 只覆盖 Streamable HTTP，但 `agent-held` 的发现路径与 transport sink 形状可以直接照搬设计。静态头是最小可用的认证方式，OAuth 则复用前端早已按「阻塞 loopback 流程」写好的 Connect 交互。
- 影响：`keeper/mcp_connectors.py`、`keeper/agent_connectors.py`（新）、`keeper/transports/base.py`、`keeper/transports/claude_sdk_transport.py`、`keeper/transports/codex_app_server.py`、`keeper/web/connector_routes.py`、`keeper/web/worker_runtime.py`、`keeper/web/app.py`、`keeper/web/stubs_settings.py`、`web/src/components/ConnectorSettings.tsx`、`web/src/types.ts`、`web/src/i18n/strings.ts`、`tests/test_mcp_connectors.py`、`tests/test_web_connectors.py`、`tests/test_agent_connectors.py`（新）。
- 验证：全量 `pytest -q` = 892 passed, 12 skipped；`npm run build`（tsc + vite）通过。真机本机冒烟：stdio（`mcp.server.mcpserver.MCPServer` 子进程）探测 `echo` 并调用成功；SSE 服务器探测/调用成功；Streamable HTTP 服务器在要求 `Authorization: Bearer secret` 时，带头的连接器探测成功、不带的被 401 拒绝。OAuth 无本机授权服务器，验证覆盖 token 存取/断开清理/回调监听器单测，浏览器端到端未跑。vitest 在当前环境启动失败（既有问题，与本次无关）。
- 已知限制：工具列表仍在 Connect 时缓存，服务器换工具需断开重连；OAuth 只用于 HTTP/SSE；`agent-held` 只覆盖 Claude Code / Codex，且只在 Web 的 pinned worker 会话上报（CLI / 队列不挂 sink）。
- 取代：D-045 的「只支持未认证 Streamable HTTP / stdio / SSE / OAuth 未做 / agent-held 空表」限制。
- 链接：[mcp_connectors.py](../keeper/mcp_connectors.py) · [agent_connectors.py](../keeper/agent_connectors.py) · [connector_routes.py](../keeper/web/connector_routes.py) · Orbital `agent_os/daemon_v2/agent_connectors.py`、`agent_os/connectors/manager.py`（仅设计）

## D-057 会话内 `/tree`：从任意消息分叉，旧分支保留

- 日期：2026-12-07
- 状态：accepted
- 背景：keeper 只有「编辑已发消息 → 复制一份新会话（fork）」，没有 pi 的 `/tree`：同一份会话里回滚到任意一条消息、从那里继续，旧分支仍可切回。用户要求照 pi 补上。
- 结论：
  1. 会话 JSONL 从纯线性升级为树：新的 `message` / `compaction` 记录带 `id` 与 `parent_id`；`branch` 记录只保存当前 `leaf_id`。记录仍然只追加，旧分支永不改写。
  2. 旧文件（没有 id）由 `SessionTree.from_records` 按记录顺序补 `l1`、`l2`……（只读推断，不改写文件），父子关系按原线性顺序串起，行为与以前一致。
  3. 回放沿 root → leaf 路径：message 进入有效列表，compaction 在路径上生效。新 compaction 写 `first_kept_id`（切点消息的节点 id）；旧记录退回 `cut_index`。`Session.messages` 与 `_message_ids` 平行维护，压缩后摘要位置记 `None`。
  4. 分支语义照 pi：选中 `user` 消息 = leaf 移到它的父节点、文本回填输入框（重新编辑）；选中其它节点 = leaf 停在该节点。分支动作落一条 `branch` 记录，所以重启后仍停在该位置。
  5. Web：`GET /sessions/{id}/tree` 返回嵌套树 + `leaf_id` + `active_path`；`POST /sessions/{id}/branch {target_id}` 移动 leaf 并返回 `editor_text`。聊天页标题行新增「分支树」入口，对话框列出全部分支（当前 leaf 高亮），确认后不重挂视图，只 bump `historyVersion` 重拉历史、按需回填 composer。
  6. 分支摘要照 pi：`POST branch` 接受 `summarize: true`，先用一次 LLM 调用把「旧 leaf → 目标公共祖先」之间被放弃的内容压成结构化摘要（目标/约束/进展/决定/下一步），再作为 `branch_summary` 节点挂在分叉点，进入之后的模型上下文；摘要失败则不移动 leaf（502）。被放弃的 user 消息本身不摘要——它的文本马上会回填输入框供编辑。
  7. worker-owned 会话（`agent != manager`）拒绝分支：其真实上下文在 Claude / Codex 的原生线程里，改 keeper 的 leaf 会让两边静默失步。回合运行中返回 409；摘要生成期间新发送进 steering 队列。
- 理由：pi 的树模型已经验证过「append-only + id/parent_id + leaf」这套最小结构；keeper 的会话文件同样是只追加 JSONL，改造成本低于另造一套分支存储。不回写旧记录也让所有历史会话天然兼容。
- 影响：`keeper/session_tree.py`（新）、`keeper/session.py`、`keeper/web/history.py`、`keeper/web/runtime.py`、`keeper/web/app.py`、`web/src/components/session-tree/SessionTreeDialog.tsx`（新）、`web/src/components/ChatTab.tsx`、`web/src/components/ChatView.tsx`、`web/src/i18n/strings.ts`、`tests/test_session_tree.py`（新）、`tests/test_web_session_tree.py`（新）。
- 验证：新增 17 个后端用例（旧线性兼容、user/assistant 分支、分支后追加并跨加载、切回旧分支、首条消息回到根、压缩沿路径回放、树 payload、history 跟随 leaf、孤儿节点、分支摘要写入/跨加载/切回、摘要失败不移动 leaf）；`pytest -q` = 941 passed, 12 skipped，1 个既有 `test_llm_process_isolation` 失败（子进程 `import keeper.llm` 在本机需 17s，超过测试的 15s 上限，与本次改动无关）；`tsc -b`、`npm run build` 通过。浏览器端到端未跑。
- 已知限制：worker-owned 会话不支持；分支后 pin 着的 worker actor 仍保留自己的原生线程上下文；轨迹视图仍按原始记录展示全部分支；分支摘要不支持自定义提示词（pi 的 custom instructions 未做）。
- 取代：无。
- 链接：[session_tree.py](../keeper/session_tree.py) · pi `packages/coding-agent/src/core/session-manager.ts`、`src/modes/interactive/components/tree-selector.ts`

## D-058 消息级回滚菜单：fork / rewind code / 两者；文件历史接真

- 日期：2026-12-08
- 状态：accepted
- 背景：用户要 Claude Code 的回滚菜单——任意消息上给出 fork session from here、rewind code to here、fork session and rewind code。keeper 此前只有「编辑消息 → fork」；`/tree` 是会话内切 leaf；文件历史 `/files/history/*` 全是空桩（UX 巡检 U8），而前端历史 UI 已从 Orbital 移植完整。
- 结论：
  1. 新增 `keeper/history/`：内容寻址 blob（`.agent/file-history/blobs`）+ append-only `index.jsonl`；watchdog Observer 持续监听工作区（跳过 `.agent`、点路径、依赖/构建目录与超大/临时文件），事件 settle 后入库；启动做 baseline，周期性 reconcile 兜底。容量上限与 prune；被 prune 的目标版本报 `refused: unknown_version`。
  2. 归属按**事件发生时刻**落在哪个「活跃区间」：服务每秒轮询 `RuntimeRegistry` 与 `QueueRunner`/`TaskStore`，`agent.status` 广播只做提前收敛。队列回合、worker 子进程与手动编辑都能归属，歧义标 `ambiguous`。
  3. `/files/history` 的 status / list / view / turn / restore / name 全部接真；`/files/history/at?session_id&at&mode=before|through&role=` 返回回滚预览。写回复用 `restore` 的 `expect_sha` 冲突检查、`busy`/`refused` 语义与撤销；不新增写接口。
  4. 回滚语义照 Claude Code：用户消息 = 恢复到该消息发出之前（`mode=before`）；助手消息 = 该轮回复结束时（`mode=through`）。边界用会话 JSONL 里该消息的原始 epoch 浮点，而不是前端 ISO（只到秒）。
  5. `/fork` 新增 `mode="through"`（默认仍是编辑流的 `before`）：匹配任意 message 角色、复制包含选中消息；前端普通 fork 传 `role` 消歧，会话名用「· 分支 HH:MM」。
  6. 前端消息操作栏新增「回滚…」portal 菜单；`rewind code` 与 `fork and rewind` 打开扩展现有 `TurnUndoSheet` 的 rewind 模式（预览行直接复用 restore items）；组合动作先回滚、全部成功后再 fork。worker-owned 会话禁用两个 fork 项，只保留代码回滚。
  7. 项目记忆（`keeper/PROJECT_STATE.md` 等与 `keeper/backups/`）只记录、不参与回滚（`refused: protected_memory`），避免绕开 memory 层破坏格式与 id 守恒。
- 理由：写路径不统一（内置工具、files 面板、shell/MCP、外部 Claude/Codex CLI 都写盘），只有文件系统 watcher 能全覆盖；前端契约已固定，后端按它实现成本最低。回滚检查与撤销复用既有 restore，避免第二套冲突语义。
- 影响：`keeper/history/{__init__,rules,store,diffview,service}.py`（新）、`keeper/web/history_routes.py`（新）、`keeper/web/app.py`、`keeper/web/files.py`、`keeper/web/session_admin.py`、`keeper/web/stubs_projects.py`、`pyproject.toml`、`keeper/desktop/keeper.spec`、`web/src/components/history/RewindMenu.tsx`（新）、`ChatMessage.tsx`、`ChatView.tsx`、`ChatTab.tsx`、`TurnUndoSheet.tsx`、`utils/editMessage.ts`、`types.ts`、`i18n/strings.ts`、`tests/test_history_service.py`（新）、`tests/test_web_history_routes.py`（新）、`tests/test_web_session_admin.py`、`tests/conftest.py`。
- 验证：`pytest -q` = 955 passed, 12 skipped；`tsc -b` + `npm run build` 通过；真实 watchdog + lifespan 冒烟（baseline → 修改 → list → restore）通过。vitest 在当前机器起不来（worker 超时，未改动用例同样失败），前端用例只写了未执行。已重打包到 `dist-next/keeper`（exe 38.52 MB，`_internal/watchdog` 在包内）；运行中的 `dist/keeper`（PID 12156）未替换，换包需整目录。
- 已知限制：只覆盖 keeper 运行期间；关闭期间的改动下次启动并成一版 `outside`。二进制/超大文件 whole-file-only；diff 行归属是简化版（只标所选版本）。`/tree` 旧枝与文件时间线彼此独立（回滚按时间戳）。worker 原生线程不能 fork。回滚在会话运行中返回 409。
- 取代：无。
- 链接：[history/service.py](../keeper/history/service.py) · [history_routes.py](../keeper/web/history_routes.py) · [RewindMenu.tsx](../web/src/components/history/RewindMenu.tsx) · Orbital spec 065（结构参考，未复制代码）

## D-059 pin 切换交接：按 agent 水位线的 recap + 原生线程按 agent 隔离

- 日期：2026-12-08
- 状态：accepted
- 背景：D-052 的 pin 只做路由，Claude / Codex 各续自己的原生线程，切换后新执行体看不到对方期间的对话；而且原生线程 id 是会话级单值，切换时还会拿另一个 agent 的 id 去 resume。参照 Orbital `daemon_v2/recap.py` 的设计补上「更换执行者不必重新交代背景」。
- 结论：
  1. 新增 `keeper/handoff.py`（独立实现，未复制代码）：recap 水位线 = 该 agent 上一次 `[Sub-agent] <handle> started` 派发标记；新线程给全量，续跑线程跳过原生行（`target == handle` 的用户消息、`sub_agent_handle == handle` 的回复）；只收用户可见对话，生命周期行不进；历史回复统一标 `assistant`。
  2. 预算：整块 UTF-8 字节上限 60KB，按 transport 上报的 `(window, used)` 收缩（`reserve = max(16K, window/4)`）；装不下从旧到新淘汰、保留第一条用户消息，并注明漏掉条数与完整日志路径。
  3. `WorkerSessionRuntime._run_turn` 在写入本轮用户消息与派发标记**之前**构建 recap，拼接后交给 `transport.send`；构建失败只记日志，不阻断派发。
  4. `Session` 新增按 agent 的 `native_sessions`（`set_native_session(..., agent=)` / `native_session_for(agent)`，append-only `meta_update`）；worker runtime 的 transport 工厂按 agent 取 resume id 与已消费 uuid，避免 Claude / Codex 互相 resume。会话搬家改用 `clear_native_threads()` 清空。
  5. 对齐 Orbital 的第二条通道：执行体**第一次派发**时另带「项目记忆」路径块（`keeper/` 下四个共享文件 + 自己的 `.agent/sub_agents/<slug>/MEMORY.md` + 已存在的 peer 记忆，只给路径不内联正文）和「最近完成记录」（项目里最近 done 的队列 attempt，最多 5 条）；之后每轮只补对话增量，不重复。Orbital 用 system prompt 传记忆，keeper 的 transport 没有统一 system prompt 通道（Codex app-server 不支持），因此把同样的路径块放进派发前置消息。
- 理由：工具调用与结果绑定执行环境，搬不过去；真正需要交接的是用户可见的对话增量。水位线用派发标记而不是完成记录，回合运行期间落进来的消息才不会漏。按 agent 存原生线程是切换能工作的前提。记忆只给路径、完成记录只给摘要，避免把整个项目状态塞进每一轮。
- 影响：`keeper/handoff.py`（新）、`keeper/web/worker_runtime.py`、`keeper/session.py`、`keeper/web/session_admin.py`、`tests/test_handoff.py`（新）。
- 验证：`pytest -q` = 965 passed, 12 skipped（新增 10 个用例：水位线、原生行过滤、全量、空增量、预算裁剪、记忆路径块、完成记录块、按 agent 存取、pin 切换端到端）。前端无改动。
- 已知限制：不附原生日志路径（Orbital spec 128 的 source log 指针未做）；记忆只给路径、完成记录只给任务摘要，不内联正文；只覆盖 pin / worker 派发回合，steering 直接写入不补 recap；旧会话只有单值 `native_session_id` 时，非所属 agent 首次接手会新开线程并靠 recap 补齐。
- 取代：无。
- 链接：[handoff.py](../keeper/handoff.py) · [worker_runtime.py](../keeper/web/worker_runtime.py) · Orbital `agent_os/daemon_v2/recap.py`（仅设计参考）

## D-060 跨会话检索：list_sessions / read_session

- 日期：2026-12-09
- 状态：accepted
- 背景：多会话与 pin 切换 recap（D-059）之后，「上次怎么决定的」需要能查。此前 `keeper/session.py:list_sessions` 只是上下文装配用的函数，管理者没有检索历史会话的工具。参照 Orbital v0.27.0 `agent_os/agent/tools/sessions_tool.py` 的设计（GPL，仅借结构，未复制代码）。
- 结论：
  1. 新增 `keeper/tools/sessions.py`：`list_sessions` 列会话（session_id、name、agent、pinned_target、pinned、last_activity_at、first_message），`grep` 大小写不敏感、默认 limit 10（1..20），结果附 `match_count` 与最新两条片段，整包 5KB 预算；默认排除调用者，`include_self` 可开。`read_session` 按 `session_id` 打开当前分支，从最新消息往前分页（`offset` / `limit` / `next_offset`），支持 `grep` / `since`，单次结果 50KB 预算。
  2. 只搜索 / 只读取**当前叶子路径**（`SessionTree.active_message_nodes`）：被 `/tree` 放弃的分支留在文件里，但不污染检索结果。列表的 `grep` 只收 user / assistant 说的话，不收工具输出（read_session 的 grep 才包含工具输出）。
  3. 管理者 registry 由 `_build_registry(..., current_session_id=...)` 注册两个工具；Web runtime 传 callable（`lambda: self.session.session_id`），所以切换 / 新建会话后仍会排除当前这一条，不需要重建工具。CLI 与队列管理路径同样传入自己的会话 id。
  4. 工具描述走 `snippet` / `guidelines` 进 system prompt：查旧事用 `list_sessions`，不要用 read_file 翻 `.agent/sessions` 日志；命中后用 `read_session` 看原文。
- 理由：会话文件是 append-only 树，按 leaf 回放比线性扫原始行更符合当前上下文；工具按需注册（没有当前会话 id 时不出现）避免破坏 `_build_registry` 既有调用方的工具集与测试。检索结果按模型每次都要读的预算裁剪，防止一次 grep 撑爆上下文。
- 影响：`keeper/tools/sessions.py`（新）、`keeper/cli.py`、`keeper/web/runtime.py`、`keeper/web/queue_runner.py`、`tests/test_session_tools.py`（新）、`ATTRIBUTION.md`。
- 验证：`tests/test_session_tools.py` 13 passed；相关子集（session、session_tree、prompt_tools、web runtime、queue、cli）57 + 41 passed。
- 已知限制：pinned worker（Claude / Codex 原生线程）还没有等价的 MCP 会话检索通道，只能在管理者侧使用；`since` 对没有时间戳的消息一律略过；会话文件不设大小上限，超长日志会整份解析。
- 取代：无。
- 链接：[sessions.py](../keeper/tools/sessions.py) · Orbital `agent_os/agent/tools/sessions_tool.py`（仅设计参考）

## D-061 会话级 git worktree：每条会话独立工作目录

- 日期：2026-12-09
- 状态：accepted
- 背景：同项目多会话并行（D-052）共写一个工作区，必然互相踩文件。参照 Orbital v0.27.0 `agent_os/daemon_v2/worktrees.py` 与前端 `WorkingFolderSelect` 的设计（GPL：后端独立重写，前端同许可移植并保留版权头）。
- 结论：
  1. 新会话在 composer 里可选「项目文件夹 / 仓库的其它 checkout / 新建 worktree」；选择随首条 `/inject` 的 `worktree` 字段提交（`{new:true}` 或 `{path}`）。worktree 固定在第一条消息，之后不可改（409）。
  2. 新增 `keeper/worktrees.py`：唯一的 git 调用点；`keeper/<slug>` 分支，目录在 `~/.keeper/worktrees/<project_id>`（永不在仓库内）；`.worktreeinclude` 复制被忽略文件；无 git / 无 commit 时不提供选项。会话 `worktree` meta 追加进 JSONL（`path` / `branch` / `keeper` / `base` / `base_branch`）。
  3. 运行时把「项目根」与「工作目录」拆开：`root` 仍是项目根（会话 JSONL、`keeper/` 记忆、上下文、会话工具）；文件工具、shell、审批边界与 Claude/Codex 子进程 cwd 用 `working_root`（worktree 存在时的路径，否则项目根）。Web 切会话 / 新建会话会重建 registry。system prompt 同时写出项目根与当前工作目录。
  4. 文件面板、预览、reveal、上传按 `?session_id=` 路由到该会话的 worktree；会话列表带 `worktree`（分支取 checkout 的实时 HEAD）与 `has_messages`；侧栏显示分支标记。
  5. 删除绝不丢工作：只有 keeper 建的 worktree、工作区干净、分支已合并或已推到远端才删除（`git worktree remove` + `branch -d`，从不 force）；同一目录还有别的会话在用则保留。删会话 / 删项目 / 移动会话都走这条规则；移动会话时无法安全清理的 worktree 直接 409。
- 理由：会话文件与记忆留在项目根，才能继续共享上下文与记忆治理；只有文件/命令换目录，改动面最小。自动为每个新会话建 worktree 太激进，选择留给 composer。删除 verdict 复用 Orbital 的「干净 + 已合并/已推送」标准。
- 影响：`keeper/worktrees.py`（新）、`keeper/session.py`、`keeper/cli.py`、`keeper/loop.py`、`keeper/prompts.py`、`keeper/web/app.py`、`keeper/web/files.py`、`keeper/web/runtime.py`、`keeper/web/worker_runtime.py`、`keeper/web/session_admin.py`、`web/src/types.ts`、`web/src/components/WorkingFolderSelect.tsx`（移植）、`ChatView.tsx`、`ChatTab.tsx`、`SessionListItem.tsx`、`FileExplorer.tsx`、`FilePreview.tsx`、`web/src/hooks/useAgent.ts`、`useFiles.ts`、`useWorktreeOptions.ts`（移植）、`filesSession.ts`（移植）、`tests/test_worktrees.py`（新）、`tests/test_web_worktrees.py`（新）。
- 验证：`pytest -q` = 989 passed, 12 skipped；新增 11 个用例（创建/删除/脏工作区/未合并/复制 include/会话 meta/registry 双根/首条消息固定/已开始拒绝/文件路由）。`tsc -b`、`npm run build` 通过；前端相关 vitest 93 passed（ChatView 唯一失败为既有 message-actions 用例）。
- 已知限制：文件历史 / rewind code 仍只索引项目目录，worktree 内的改动不会进入历史；fork 出的新会话从项目文件夹开始（不继承 worktree）；worktree 的清理只在会话/项目删除与移动时尝试，不提供单独的“清理”入口。
- 取代：无。
- 链接：[worktrees.py](../keeper/worktrees.py) · [runtime.py](../keeper/web/runtime.py) · [WorkingFolderSelect.tsx](../web/src/components/WorkingFolderSelect.tsx) · Orbital `agent_os/daemon_v2/worktrees.py`（仅设计参考）

## D-062 项目级记忆目录（memory_root）：记忆与项目技能可落仓库外

- 日期：2026-12-10
- 状态：accepted
- 背景：把 keeper 仓库本身注册成 keeper 项目时，Layer-1 记忆固定写在 `<项目根>/keeper/`，而这个仓库的名字就是 `keeper`：根取仓库则记忆落进 Python 包目录，根取工作区（`E:\study\prac`）则记忆落进仓库根。用户要求「记忆不和源码弄混」。
- 结论：
  1. `projects.json` 的 Project 增加可选 `memory_root`（绝对路径，null = 默认）。设置后 Layer-1 四文件、三个 archive、tidy 备份与项目技能都落在该目录；`.agent/memory/` 的内部状态（锁、run record、checkpoint 标记）仍在项目根。
  2. 解析集中在 `keeper.memory.layer1_dir(root)`：按注册表查找 root 对应的项目并缓存（以 projects.json 的 mtime/size 失效，`save_registry` 主动清缓存）。读路径、tidy、record 工具、memory 读写工具、worker 记忆防写、Web 记忆面板路径全部走它。
  3. `POST /projects` 与 `PUT /projects/{id}` 接受 `memory_root`（必须绝对路径或 null）；项目 payload 回传该字段。设置页暂不暴露编辑入口。
  4. 本机落地：`prac` 项目（根 `E:\study\prac`，显示名改为 `keeper`，id 保持 `prac`）设 `memory_root=E:\study\prac\.keeper`，把 Orbital 的四个记忆文件、三个 archive 与 `orbital/skills/` 的 5 个项目技能复制过去（记忆格式同源，keeper 下次写入时自愈 format 头）；会话按用户决定不迁移，仍留在 `orbital/sessions/`。
  5. 项目技能目录随 `memory_root` 移动（`<memory_root>/skills`），设置页与技能目录按项目列出这 5 个技能。
- 理由：默认路径与既有项目完全不变；需要把记忆和源码分开的项目（尤其是 keeper 自己的仓库）用一个显式路径解决，不引入新的目录约定。
- 影响：`keeper/projects.py`、`keeper/memory.py`、`keeper/tidy.py`、`keeper/tools/tidy_memory.py`、`keeper/skills.py`、`keeper/dispatch.py`、`keeper/web/app.py`、`keeper/web/context.py`、`keeper/prompts.py`（worktree 提示文案）、`tests/test_memory_root.py`（新）。
- 验证：`pytest -q` = 1010 passed, 12 skipped；桌面版按新源码重打包（`dist/keeper`，旧包 `dist/keeper.bak-20261210-1528`），`GET /projects/prac/context` 已从 `.keeper/` 读到 state 6 / decisions 23 / lessons 57 条。
- 已知限制：项目技能目录随记忆目录移动，但工作区 `.claude` / `.agents` 等共享技能不受影响；Web 文件历史仍只索引项目根。
- 取代：无。
- 链接：[memory.py](../keeper/memory.py) · [projects.py](../keeper/projects.py) · [test_memory_root.py](../tests/test_memory_root.py)

## D-063 概览改为项目用量页；任务卡打开执行会话 + 实时进度

- 日期：2026-12-10
- 状态：accepted
- 背景：侧栏「概览」打开的是移植来的 Orbital project page，但 keeper 的 `/context` 里 `tokens=None`、`sessions[].tokens=None`、`artifacts=[]`、`by_agent={}`，页面上只剩记忆树/星系，没有任何用量数字。另一方面，任务队列执行时 `queue_runner` 不向前端翻译事件（只借事件边界检查停止），任务卡不链接 attempt 的会话，done 只留一行 summary——用户称「完全黑盒」。
- 结论：
  1. **概览 = 项目用量页。** 新增 `GET /api/v2/projects/{id}/usage`（`keeper/web/usage.py`），只读聚合会话 JSONL 的 `stat_event`：`usage` 与 `compaction_usage`，按 `ts` 落到本地日期，输出今日 / 近 7 / 近 30 / 累计、四桶 token（uncached input / cache read / cache write / output）、按天序列、按模型 / agent / 会话、缓存命中率、记忆加载量。前端新页面 `web/src/components/usage/ProjectUsagePage.tsx` 替换 ChatTab 的 landing；vendor `web/src/vendor/project-page` 不动（MANIFEST 契约）。
  2. **不建第二本账。** 会话 JSONL 里一行一次模型调用的 usage 就是账本；成本用 `keeper/pricing.py` 的费率表现算，没有价格就显示「—」并把 token 计入 `uncosted_tokens`，绝不当 $0。`normalize_usage` 的四桶直接读 camelCase 字段，不再二次拆桶。
  3. **成本归因。** `loop._record_stats_usage` 把 `llm.cost_meta` 的 provider/model 随 usage 事件落盘；旧记录没有这两字段，聚合回落到会话 meta 的 model，并按项目当前卡片的 provider 提示解析费率。
  4. **队列会话可识别。** `Session` 增加 `origin`（chat / queue / …），`prepare_task_run` 新建任务会话时写 `origin="queue"` 与任务标题（按会话标题上限截断）；续跑旧会话补写。Web 会话列表返回真实 origin，侧栏显示「队列任务」chip。
  5. **任务 = 可打开的 run（P1）。** `QueueItemCard` 增加「查看执行」，打开该 item 最近一次 attempt 的 `session_id`；`QueueTab` 通过 `onOpenSession` 由 App 路由到会话。attempt payload 增加该 attempt 时间窗内的 `usage`（tokens + 估算成本）；done 卡补耗时、尝试次数、用量行。
  6. **实时进度（P2）。** 队列内置管理者执行时复用 `EventBridge.translate` 广播 chat 事件，并额外广播 `queue.item_progress`（step / 最后工具 / 累计 tokens / 状态）；burst 合并，只有字段真的变化才发。快照的 `items[].progress` 也带同一份数据，刷新页面仍能看到。外部 worker 没有 keeper 事件流，只显示 worker slug + 运行状态。
- 理由：不扩 `/context`，避免破坏与 Orbital 插件共用的 shape 测试；不引入新 ledger，避免和现有 stats 折叠重复；任务页保持「队列控制台」，详情交给会话视图，照 Claude Code web / GitHub Actions / Temporal 的 list→run detail 模式，不再造第二套日志。
- 影响：`keeper/web/usage.py`（新）、`keeper/web/app.py`、`keeper/web/queue.py`、`keeper/web/queue_runner.py`、`keeper/session.py`、`keeper/loop.py`、`keeper/task_runner.py`、`web/src/components/usage/ProjectUsagePage.tsx`（新）、`ChatTab.tsx`、`QueueTab.tsx`、`QueueItemCard.tsx`、`App.tsx`、`useQueue.ts`、`types.ts`、`i18n/strings.ts`、`tests/test_web_usage.py`（新）、`tests/test_web_queue_runner.py`、`web/src/components/usage/ProjectUsagePage.test.tsx`（新）、`QueueItemCard.test.tsx`。
- 验证：`pytest -q` = 1016 passed, 12 skipped；`tsc -b`、`npm run build` 通过；前端相关 vitest（新页面 5 + QueueItemCard 5 + ChatTab 62 + QueueTab/SessionList/Sidebar/ProjectDetail 225）通过；本机 dev daemon 对 `prac` 实测：127,082 tok、缓存命中 89.3%、按模型 deepseek-v4.1-flash，任务页排队卡正常。
- 验证（打包）：`scripts/build-desktop.ps1 -Python <系统 Python311>` 成功，`dist/keeper/keeper.exe` 40.47 MB（2026-12-10 17:51），旧包 `dist/keeper.bak-20261210-1720`；SPA `index.html` 与 `web/dist` SHA-256 一致、无嵌套 `web/dist`；新进程 PID 95276，8123 的 `/api/v2/projects/prac/usage` 返回 127,082 tok。
- 已知限制：成本只在存在 `~/.keeper/pricing.json` 时显示（价格编辑器的后端仍是空桩）；只覆盖 keeper 自己记录的调用，Claude Code / Codex 原生会话仍只有额度快照；队列外部 worker 没有逐 token 实时进度；用量页只在没有选中会话的 landing 出现。
- 取代：无。
- 链接：[usage.py](../keeper/web/usage.py) · [ProjectUsagePage.tsx](../web/src/components/usage/ProjectUsagePage.tsx) · [queue_runner.py](../keeper/web/queue_runner.py) · [test_web_usage.py](../tests/test_web_usage.py)

## D-064 文档梳理：删除过期实现记录与开发期一次性产物

- 日期：2026-12-12
- 状态：accepted
- 背景：`docs/` 与 gitignored 的 `docs/local/` 累积到近 200 个文件，多数是已完成里程碑（M6 派发、子 agent 移植 S1–S3、缓存接线、早期 UI 盘点、license 审计中间产物）的一次性记录；公开 `docs/` 里的 `M6_IMPLEMENTATION.md` 与 `BACKGROUND_TIDY_FEASIBILITY.md` 也自述为历史记录。用户要求删除过期文档。
- 选项：
  1. 只删探针/构建产物，所有调研文档保留。
  2. 连已完成的一次性调研与交接一起删，保留仍在用的计划与证据（采用）。
  3. 先整体移入 `_trash` 目录，人工确认后再删。
- 结论：
  1. 公开 `docs/` 删除 `M6_IMPLEMENTATION.md`、`BACKGROUND_TIDY_FEASIBILITY.md`。M6 的实现事实以代码、测试与 D-046–D-063 为准；后台整理的历史评估以 D-023 / D-024 为准。
  2. `docs/local/` 删除已完成的探针、冒烟、真机证据、一次性调研与交接（S1–S3、T3/T5/T6、experiments、`__pycache__`、license 审计中间 JSON/报告等），以及散落的 probe JSON 与诊断截图。
  3. 保留仍在用的 `UI_EXECUTION_PLAN.md`、`UX_AUDIT.local.md`、`NEXT_FROM_ORBITAL_V027.local.md`、`CLOUD_EXECUTION_PLAN.local.md` 及其原型/截图，以及 license 审计的 `AUDIT_FINAL.md` + `file_class.csv` / `header_plan.csv`（来源证据）。
  4. 同步更新 `MAINTENANCE.md` 文件地图与 `REQUIREMENTS.md` 的引用；旧条目按“只追加”规则不回溯修改。
- 理由：文档的价值在“当前事实”与“可复现证据”；里程碑完成后的过程稿只制造检索噪声。公开文档删除后仍可从 git 历史恢复；`docs/local/` 不在版本库内，删除不可恢复，已由用户确认。
- 影响：仅文档与引用；无代码或测试行为变化。
- 取代：无。
- 链接：[MAINTENANCE.md](MAINTENANCE.md) · [REQUIREMENTS.md](REQUIREMENTS.md)

## D-065 workspace-write 下 shell 改为逐次审批

- 日期：2026-12-14
- 状态：accepted
- 背景：本地沙箱复核发现，`workspace-write` 下 `shell` 直接 `ALLOW`，而白名单里的 `python` / `pip` / `git` 能以宿主机用户权限读写任意路径、访问网络；文件工具的读边界、越界写审批和 `.git` / `.agent` / `keeper` 写保护都对 shell 不生效。D-032 的 `ASK` 只覆盖文件工具，模式边界在 shell 上是空转的。
- 选项：
  1. 维持 `ALLOW`，只在文档里说明 shell 不受文件边界约束。
  2. `workspace-write` 下每次 shell 执行都问一次（采用）。
  3. 把 `python` / `pip` 从白名单移除，只保留只读类命令。
- 结论：
  1. `workspace-write` 下 `review()` 对非高危 shell 返回 `ASK`，批准只对本次调用生效；拒绝或审批超时按 fail-closed 拒绝执行。
  2. `read-only` 仍在 shell 分支之前直接 `DENY`；`full-access` 仍返回 `ALLOW`，保持预设语义。
  3. `dangerous_command` 的拦截（裸删除、`git reset --hard` 等）在 `ASK` 之前，高危命令不问人、直接拒绝。
- 理由：白名单只保证命令可执行，不保证它不越界；`shell` 是宿主机权限的直通口，免审批会让「项目内写」变成事实上的完全访问。逐次审批与 dsh `workspace-write + approval: ask` 的语义一致。
- 影响：`keeper/approval.py`、`keeper/permissions.py` 与 `ShellTool` 的模式文案、`docs/PERMISSION_MODES.md`、`tests/test_approval.py`、`tests/test_loop.py`。CLI 非交互入口如果没有审批器，shell 调用现在会被 fail-closed 拒绝。
- 已知限制：审批只挡一次执行，shell 仍可联网、读取项目外文件；OS 级文件/网络隔离按 `REQUIREMENTS.md` 5.2 不在范围。聊天审批器 `WebApprover` 没有超时（另行处理）。
- 取代：无。
- 链接：[PERMISSION_MODES.md](PERMISSION_MODES.md) · [approval.py](../keeper/approval.py) · [shell.py](../keeper/tools/shell.py) · [test_approval.py](../tests/test_approval.py)

## D-066 直接拒绝 git 的持久化入口

- 日期：2026-12-14
- 状态：accepted
- 背景：D-065 让 shell 逐次审批，但 `git` 仍是白名单里的"日常命令"，而 `git config` 能写 `.git/config` / `~/.gitconfig` / `--system`，把 `core.hooksPath`、`core.fsmonitor`、`core.pager`、`alias.*`、`filter.*` 改成任意程序，后续宿主机上的 git 操作就会执行它；`git -c` / `--config-env` 甚至能在本次调用里直接触发。同类入口还有 `--exec-path`（换掉 `git-<command>` 程序）、`git clone -c/--config`、`--template`（安装 hooks）、`git lfs install`、`git maintenance start/register`（常驻调度）和 `git credential*`（把凭据写到磁盘）。
- 选项：
  1. 交给逐次审批，不额外拦截。
  2. 对上述 git 子命令/选项在 `dangerous_command` 里直接拒绝（采用）。
  3. 把 `git` 整个从 shell 白名单移除。
- 结论：
  1. `dangerous_command` 增加 git 专项检查：`git config`、`git credential*`、`git maintenance start/register`、`git lfs install` 直接拒绝；全局选项 `-c` / `--config-env` / `--exec-path`、`--template`、`git clone -c/--config` 直接拒绝。
  2. 解析时区分全局选项和子命令，避免把 `git commit -c HEAD` 这类子命令自己的 `-c` 误伤；`--` 之后的参数按路径处理。
  3. 原有的 `git reset --hard` / `push --force` / `clean -f` 拦截保持不变。
- 理由：这些入口的共同点是"一次执行、长期生效"——配置或 hooks 落在磁盘上，后续 git 操作会反复执行它，逐次审批只能挡当前这一条命令，挡不住之后每一次。直接拒绝比让用户每次判断 `core.fsmonitor` 值是否安全更可靠。
- 影响：`keeper/approval.py`（`_dangerous_git` / `_git_subcommand`）、`docs/PERMISSION_MODES.md`、`tests/test_approval.py`。普通 `git status/log/commit/clone` 不受影响。
- 已知限制：`git -C` / `--git-dir` / `--work-tree` 可以把操作指向项目外的仓库，本轮没有拒绝（它们不是持久化入口）；`git submodule foreach`、`git rebase --exec` 这类"执行命令但不落盘"的手法仍只能靠逐次审批。`python -c` / `pip install` 能写 `.pth`、`sitecustomize` 等持久化文件，命令级拦截无法穷举，真正的边界仍需 OS 级隔离（不在范围）。
- 取代：无。
- 链接：[PERMISSION_MODES.md](PERMISSION_MODES.md) · [approval.py](../keeper/approval.py) · [test_approval.py](../tests/test_approval.py)

## D-067 Web 审批加超时：超时按拒绝，迟到批准 no-op

- 日期：2026-12-14
- 状态：accepted
- 背景：`WebApprover.confirm` 直接 `await` 一个 asyncio Future，没有超时；浏览器关掉、审批卡丢失或前端没收到事件时，当前回合会永久停在 `pending_approval`。`StdioApprover`（60s）和队列的 `ThreadApprover`（`approval_timeout`）都已有超时，只有聊天这条路径漏了。
- 选项：
  1. 维持裸等，靠用户手动停止。
  2. 用 `asyncio.wait_for` 加超时，超时按拒绝（采用）。
  3. 超时后自动批准（不做，违背 fail-closed）。
- 结论：
  1. `WebApprover.confirm` 读取 `runtime.config.approval_timeout`（默认 60s），用 `asyncio.wait_for` 等待；超时返回 `ApprovalDecision(False, reason="approval timed out after ...s")`。`0` 表示不设超时，与 `StdioApprover` 的 `timeout > 0` 判断一致。
  2. `wait_for` 超时会取消 future，之后到达的 `/approve` 在 `resolve()` 里看到已结束的 future，返回 False（路由回 `ignored`），不会把已拒绝的调用重新放行。
  3. `ApprovalDecision` 增加 `reason` 字段；`StdioApprover`、`WebApprover`、`ThreadApprover` 的超时都填写它，`_confirm` 把它写进工具结果，模型能看到"approval timed out"而不是笼统的"denied by user"。
- 理由：审批必须有界，否则 UI 断线会把主循环变成死锁；超时只能走向拒绝。取消 future 而不是 shield，是保证迟到点击不会反转已发生的拒绝。
- 影响：`keeper/approval.py`、`keeper/loop.py`、`keeper/web/runtime.py`、`keeper/web/queue_runner.py`、`docs/PERMISSION_MODES.md`、`tests/test_web_approver.py`（新）、`tests/test_approval.py`。D-065 里"WebApprover 没有超时"这条已知限制由本决策解决。
- 已知限制：超时后前端只收到普通的 `approval.resolved(denied)`，聊天卡片目前不区分"用户拒绝"和"超时"（`auto_denied` 字段只有 worker transport 路径用）；需要区分时再扩展 bridge。
- 取代：D-065 的 Web 审批无超时限制（其余不变）。
- 链接：[PERMISSION_MODES.md](PERMISSION_MODES.md) · [runtime.py](../keeper/web/runtime.py) · [test_web_approver.py](../tests/test_web_approver.py)

## D-068 拒绝 git 的跨仓库重定向

- 日期：2026-12-14
- 状态：accepted
- 背景：D-066 堵住了持久化入口，但 `git -C <dir>` / `--git-dir` / `--work-tree` 仍能把 git 的仓库视图指向项目外的另一个仓库，让 `git checkout -- .`、`git stash` 一类命令作用到别的仓库，绕过「项目根」这条边界。D-066 的已知限制已记录这一点。
- 选项：
  1. 全部禁止 `-C` / `--git-dir` / `--work-tree`，包括项目内的相对路径。
  2. 按路径判定：目标解析后落在项目根内就放行，落在根外就拒绝（采用）。
  3. 交给逐次审批，不额外拦截。
- 结论：
  1. `review()` 的 shell 分支在 `dangerous_command` 之后调用 `git_cross_repo_reason(argv, root)`：解析 `-C` / `-Cpath` / `--git-dir[=]` / `--work-tree[=]` 的目标，相对路径按项目根拼接，先 `resolve()` 再判断是否仍在根内；根外直接 `DENY`。
  2. Windows 的 drive-relative 路径（`C:foo`）不属于项目根，直接拒绝；软链接先还原，指到根外同样拒绝。
  3. 顺带修正 `dangerous_command` 的大小写处理：git 子命令和选项区分大小写，之前把整段参数小写会让 `-C`（换目录）被误判成 `-c`（改配置）。现在 `rest` 保留原样，`git -C sub status` 能落到跨仓库检查而不是被当成配置覆盖。
- 理由：`-C` 指向项目内的小目录是正常开发用法，一刀切会误伤；但目标一旦在项目外，git 就不再受项目根约束，和 `workspace-write` 的边界冲突。路径判定能同时满足两者。
- 影响：`keeper/approval.py`（`git_cross_repo_reason` / `_git_redirect_targets`，`_dangerous_git` 的入参不再小写）、`keeper/tools/shell.py` 提示、`docs/PERMISSION_MODES.md`、`tests/test_approval.py`。`read-only` 仍先拒绝 shell，`full-access` 下跨仓库重定向同样拒绝（安全底线不随模式移动）。
- 已知限制：`git clone <url> <项目外路径>`、`git init <项目外路径>`、`git worktree add <项目外路径>` 仍会把文件写到项目外；这些是"创建/签出"而不是"重定向到已有仓库"，目前只靠逐次审批，命令本身可见。需要时再按位置参数做目标路径校验。
- 取代：D-066 的"`git -C` / `--git-dir` / `--work-tree` 未拒绝"这条已知限制（其余不变）。
- 链接：[PERMISSION_MODES.md](PERMISSION_MODES.md) · [approval.py](../keeper/approval.py) · [test_approval.py](../tests/test_approval.py)

## D-069 校验 git clone / init / worktree 的写目标路径

- 日期：2026-12-14
- 状态：accepted
- 背景：D-068 堵住了 `-C` / `--git-dir` / `--work-tree` 的重定向，但 `git clone <url> <项目外路径>`、`git init <项目外路径>`、`git worktree add/move <项目外路径>` 仍会把文件写到项目外；`--separate-git-dir` 还能把 git 目录本身放到项目外。D-068 的已知限制记录了这一点。
- 选项：
  1. 全部交给逐次审批，不按路径判断。
  2. 对这三个子命令的位置参数和 `--separate-git-dir` 做项目根校验（采用）。
  3. 把 clone/init/worktree 整个从 shell 白名单移除。
- 结论：
  1. `review()` 在跨仓库重定向检查之后调用 `git_write_target_reason(argv, root)`：`clone` 跳过第一个位置参数（源仓库可以是 URL 或项目外本地路径，只读），校验其余位置参数；`init` 校验全部位置参数；`worktree` 先定位 `add/move/remove/repair/lock/unlock` 动作，再校验动作之后的参数；`--separate-git-dir` 的两种取值写法都校验。
  2. 相对路径按项目根解析，先 `resolve()` 再判断；Windows drive-relative 路径直接拒绝，软链接指到根外同样拒绝。
  3. 解析位置参数时跳过已知带独立取值的选项（`-b/--branch`、`--depth`、`--reference`、`--reason` 等），避免把分支名/提交号当路径；未知选项的值会落进位置参数并按路径校验——宁可误拒，也不漏掉真正的写目标。可选值选项（`--shared`、`--recurse-submodules`）必须用 `=` 附值，不吞后一个位置参数。
- 理由：clone/init/worktree 的写目标就是文件边界的一部分；只拦重定向不拦目标，`git clone url ../outside` 仍然能写到项目外。按位置参数校验能覆盖绝大多数写法，且不改变正常开发用法（项目内 clone/init/worktree 照常）。
- 影响：`keeper/approval.py`（`git_write_target_reason` / `_git_positionals` / `_outside_workspace_reason`）、`keeper/tools/shell.py` 提示、`docs/PERMISSION_MODES.md`、`tests/test_approval.py`。`read-only` 仍先拒绝 shell；`full-access` 下越界目标同样拒绝。
- 已知限制：`git submodule add <url> <path>`、`git archive --output=<项目外>`、`git bundle create <项目外>`、`git format-patch -o <项目外>` 这类其它写文件的子命令尚未逐个校验，仍只靠逐次审批；未知选项若带一个绝对路径值，可能被当成写目标而误拒（fail-closed）。
- 取代：D-068 的"clone/init/worktree 目标未校验"这条已知限制（其余不变）。
- 链接：[PERMISSION_MODES.md](PERMISSION_MODES.md) · [approval.py](../keeper/approval.py) · [test_approval.py](../tests/test_approval.py)

## D-070 校验 git submodule add 的子模块路径

- 日期：2026-12-14
- 状态：accepted
- 背景：D-069 覆盖了 clone/init/worktree，但 `git submodule add <repository> [<path>]` 同样会在 `<path>` 下创建子模块工作树、写 `.gitmodules` 和 `.git/config`；`<path>` 可以是项目外的绝对路径或 `../` 相对路径。D-069 的已知限制记录了这一点。
- 选项：
  1. 交给逐次审批，不按路径判断。
  2. 把 `submodule` 纳入写目标校验：源仓库不校验，`add` 的路径必须落在项目根内（采用）。
  3. 禁止所有 `git submodule add`。
- 结论：
  1. `_GIT_WRITE_TARGET_SUBCOMMANDS` 增加 `submodule`；`git_write_target_reason` 在位置参数里定位 `add` 动作，跳过紧随其后的源仓库参数（URL 或项目外本地路径，只读），校验之后的路径参数。
  2. `submodule` 的独立取值选项（`-b/--branch`、`--name`、`--reference`、`--depth`、`-j/--jobs`）在解析时连同值跳过，避免把分支名/名称当路径。
  3. 路径校验与 D-068/D-069 共用 `_outside_workspace_reason`：相对路径按项目根解析，先 `resolve()`，越界直接 `DENY`，任何模式下不放行。
- 理由：`submodule add` 的 `<path>` 和 clone 的目标目录是同一类写目标；源仓库只是读取，没必要也不应该限制。按动作 token 定位还能容忍未知选项的值插在前面，不会漏掉路径。
- 影响：`keeper/approval.py`（`_GIT_WRITE_TARGET_SUBCOMMANDS`、`_GIT_VALUE_OPTIONS["submodule"]`、`git_write_target_reason`）、`keeper/tools/shell.py` 提示、`docs/PERMISSION_MODES.md`、`tests/test_approval.py`。项目内 `git submodule add url vendor/lib` 仍是逐次审批。
- 已知限制：`git submodule update/sync/foreach` 的路径参数和 `.gitmodules` 里的 `path` 值尚未按项目根校验；如果仓库内已有 `path = ../outside` 的 `.gitmodules`，`submodule update --init` 仍可能把内容签到项目外（`.gitmodules` 本身在项目内、写入可见）。需要时再对 `.gitmodules` 的 path 做校验。
- 取代：D-069 的"`git submodule add` 未校验"这条已知限制（其余不变）。
- 链接：[PERMISSION_MODES.md](PERMISSION_MODES.md) · [approval.py](../keeper/approval.py) · [test_approval.py](../tests/test_approval.py)

## D-071 校验 .gitmodules 里的 path（含递归嵌套）

- 日期：2026-12-14
- 状态：accepted
- 背景：D-070 校验了 `submodule add` 的显式路径，但 `git submodule update` / `foreach` / `sync` 等命令读取的是仓库里已有的 `.gitmodules`；文件里的 `path` 如果指向项目外（尤其是通过项目内的软链接目录指向外面），git 仍可能按它操作。D-070 的已知限制记录了这一点。
- 选项：
  1. 只校验显式命令行路径，信任 `.gitmodules`。
  2. 在执行 `git submodule ...` 和带 `--recurse-submodules` 的命令前，解析 `.gitmodules` 并校验所有 `path`（采用）。
  3. 禁止所有涉及子模块的命令。
- 结论：
  1. `review()` 在写目标检查之后调用 `git_submodule_config_reason`：`submodule` 子命令全部检查；其它命令只在带 `--recurse-submodules`（含合法缩写）时检查；`clone` 跳过——它的 `.gitmodules` 来自远端，本地文件与本次写目标无关。
  2. `.gitmodules` 解析只取 `[submodule ...]` 段里的 `path`，处理引号、行尾 `#`/`;` 注释和反斜杠续行；每个 path 相对它所在的 `.gitmodules` 目录解析，边界是项目根，先 `resolve()`（软链接指到根外同样拒绝）。
  3. 递归时按 `.gitmodules` 声明的子模块目录逐层下探嵌套 `.gitmodules`，不遍历整个项目树；层数超过 16、文件数超过 500、或文件读不到时 fail-closed。
- 理由：`.gitmodules` 是仓库内容，agent 可以写（项目内文件），git 会按它签出/切换；只校验命令行参数会留下"改文件再让 git 读"的绕过。按声明的目录下探既能覆盖嵌套，又避免在大仓库上做全树扫描。
- 影响：`keeper/approval.py`（`gitmodules_reason` / `_gitmodules_paths` / `git_submodule_config_reason`）、`keeper/tools/shell.py` 提示、`docs/PERMISSION_MODES.md`、`tests/test_approval.py`。项目内 `.gitmodules` 正常时行为不变。
- 已知限制：`git clone --recurse-submodules` 拉下来的远端 `.gitmodules` 在执行前不可见，无法预校验（依赖 git 自身的 index 路径限制和逐次审批）；未初始化的子模块目录里没有 `.gitmodules`，递归检查看不到；`path` 值里若含转义引号等特殊 git config 语法，解析可能与 git 有差异，方向上偏 fail-closed。
- 取代：D-070 的"`.gitmodules` path 未校验"这条已知限制（其余不变）。
- 链接：[PERMISSION_MODES.md](PERMISSION_MODES.md) · [approval.py](../keeper/approval.py) · [test_approval.py](../tests/test_approval.py)

## D-072 Windows 本地 shell 接入受限令牌写边界

- 日期：2026-12-14
- 状态：accepted
- 背景：D-065 之后 shell 逐次审批，但 `python -c` 仍能在审批后写项目外——应用层路径检查管不住命令内部。文档第 2 条要求 OS 级写边界；Windows 上对应 dsh 的受限令牌 + ACL 方案。
- 选项：
  1. 保持应用层审批，不做 OS 级。
  2. Windows 上用 `CreateRestrictedToken(WRITE_RESTRICTED)`：工作区加写 SID 的继承 ACE，restricting SID 列表包含该写 SID；`read-only` 不含写 SID（采用）。
  3. 引入 AppContainer 或完整移植 dsh 的 ACL runner。
- 结论：
  1. 新增 `keeper/sandbox_win_acl.py`：按工作区路径派生稳定写 SID，给工作区加可继承 ACE，再创建受限令牌并 `CreateProcessAsUser` 执行命令；工作区设 `.keeper-tmp` 作为 TEMP/TMP。
  2. `keeper/sandbox.py` 在 Windows + `read-only`/`workspace-write` 时自动套这层 runner；runner 准备失败以 `SANDBOX_UNAVAILABLE` 退出，`run_sandboxed` 转成 `SandboxUnavailable`，fail-closed。
  3. `full-access` 不套；Windows 之外保持原有进程组 + 环境变量边界。
- 理由：这层直接复用操作系统检查，越界写在 `open()`/`CreateFile` 处就失败，不依赖命令白名单或路径字符串。写 SID 按工作区派生，ACE 可复用，不会每执行一次就新增一条。
- 影响：`keeper/sandbox_win_acl.py`（新）、`keeper/sandbox.py`、`keeper/tools/shell.py`、`keeper/cli.py`、`pyproject.toml`（Windows 依赖 pywin32）、`docs/PERMISSION_MODES.md`、`docs/REQUIREMENTS.md`、`tests/test_sandbox.py`。
- 已知限制：受限令牌只限制写，读和进程可见性不受影响；ACE 是持久修改，工作区会留下该写 SID 的 ACE（与 dsh 的 standing workspace grant 一致）；Linux/macOS 的 bwrap/Landlock/Seatbelt 后端尚未接入；网络仍归远端 DockerRunner。
- 取代：无。
- 链接：[sandbox_win_acl.py](../keeper/sandbox_win_acl.py) · [sandbox.py](../keeper/sandbox.py) · [test_sandbox.py](../tests/test_sandbox.py)

## D-073 Windows 作业对象补内存 / 进程数 / CPU 限额

- 日期：2026-12-14
- 状态：accepted
- 背景：D-072 的受限令牌解决了写边界，但文档第 3 条还要求限制资源；原作业对象只设了 `KILL_ON_JOB_CLOSE`，死循环 / 内存炸弹 / 进程炸弹仍能拖垮机器。
- 结论：
  1. `_create_kill_on_close_job` 在同一个作业对象上设置 `PROCESS_MEMORY` / `JOB_MEMORY` / `ACTIVE_PROCESS` / `PROCESS_TIME` 四类限制。
  2. 默认值：每进程 4 GiB、作业 8 GiB、最多 128 个进程、单进程 CPU 600s；环境变量 `KEEPER_SANDBOX_PROCESS_MEMORY_MB` / `JOB_MEMORY_MB` / `MAX_PROCESSES` / `CPU_SECONDS` 覆盖，设 `0` 关闭。
  3. 实现改用 pywin32 的 `win32job`（ctypes 结构在设置 `ProcessMemoryLimit` 时返回 `ERROR_INVALID_PARAMETER`）；进程句柄以裸整数传给 `AssignProcessToJobObject`，包成 PyHANDLE 会让子进程挂住。
- 理由：作业对象是 Windows 已有的内核资源控制入口，不需要额外的服务或驱动；限额和 kill-on-close 在同一个对象上，超时、正常退出、资源超限三条路径共用一套清理。
- 影响：`keeper/sandbox.py`、`tests/test_sandbox.py`、`docs/PERMISSION_MODES.md`。Linux / macOS 仍没有等价的 rlimit / cgroup 接入。
- 已知限制：CPU 限额按单进程用户态时间计，不是整个作业；内存限额按提交量计；超限时进程被内核终止，退出码因场景不同（测试只看非零/耗时）。
- 取代：无。
- 链接：[sandbox.py](../keeper/sandbox.py) · [test_sandbox.py](../tests/test_sandbox.py)

## D-074 worktree 状态还原：显式丢弃会话 worktree

- 日期：2026-12-14
- 状态：accepted
- 背景：agent 会话可以选择在独立 worktree 里工作（D-061），但失败后没有“回到运行前”的动作；`remove_worktree` 为了保护工作会拒绝删除 dirty / unmerged 的 worktree。状态还原需要的是一个显式的“放弃这次运行”入口。
- 结论：
  1. `worktrees.discard_worktree(meta)`：只接受 `keeper: true` 的记录，`git worktree remove --force` + `git branch -D`，路径不存在时 prune 并删分支；主工作区不受影响。
  2. `POST /api/v2/agents/{project_id}/sessions/{session_id}/worktree/restore`：会话空闲、worktree 未被其它会话占用时丢弃，并把会话 meta 的 worktree 清空、重建 registry，会话回到项目目录；广播 `workbench.changed`。
  3. `keeper worktree restore [--session <id>] [--root <dir>]`：默认最近一个会话；找不到 keeper worktree 时返回错误，不误删用户自己的 checkout。
  4. `create_worktree` 的 meta 增加 `repo`，路径丢失后仍能找到主仓库做 prune / 删分支。
- 理由：worktree 会话的失败状态本来就不在真实工作区；“还原” = 丢弃 worktree，不需要复制、diff 回滚或 FS 快照。与 `remove_worktree` 的保守规则分开：日常清理仍拒绝丢失工作，显式还原才 force。
- 影响：`keeper/worktrees.py`、`keeper/session.py`（meta 保留 `repo`）、`keeper/web/app.py`、`keeper/cli.py`、`tests/test_worktrees.py`。
- 已知限制：只适用于 git 项目且会话本身用了 keeper worktree（worktree 目前仍是会话创建时的可选工作目录，不是默认）；Web 前端按钮尚未接入，目前通过 API / CLI 调用；丢弃后会话历史仍在，但文件改动已不存在。
- 取代：无。
- 链接：[worktrees.py](../keeper/worktrees.py) · [app.py](../keeper/web/app.py) · [cli.py](../keeper/cli.py) · [test_worktrees.py](../tests/test_worktrees.py)

## D-075 云端任务容器加固与资源上限

- 日期：2026-12-14
- 状态：accepted
- 背景：云端任务容器此前是默认 `docker run`：root、根文件系统可写、没有 CPU / 内存 / 进程数上限，一个任务能拖垮 Worker 宿主机。文档第 2、3 条在远端需要这些显式配置。
- 结论：
  1. `DockerRunner` 默认加 `--cap-drop ALL`、`--security-opt no-new-privileges`、`--user 1000:1000`（普通账号）、`--read-only` 根文件系统 + `/tmp` tmpfs。
  2. 默认资源上限：`--memory 4g` / `--memory-swap 4g`、`--cpus 2`、`--pids-limit 512`；`KEEPER_CLOUD_DOCKER_*` 环境变量可覆盖。
  3. 只读根文件系统下，Agent 的 `HOME` / `XDG_CACHE_HOME` 指到 `/workspace/keeper-home`，`PYTHONDONTWRITEBYTECODE=1`。
  4. `KEEPER_CLOUD_DOCKER_USER` 默认 `1000:1000`；Worker 在 prepare 阶段把任务工作区与 `keeper-home` 改属主给该用户（Worker 为 root 时失败即任务失败）。显式设为空才退回 Worker 自己的 UID。
- 理由：这些是 Docker 原生能力，不需要改 agent 或镜像；默认开启才能让“云端任务”本身是安全的，而不是依赖部署方记得加参数。
- 影响：`keeper/cloud/config.py`、`keeper/cloud/runners/docker_runner.py`、`keeper/cloud/worker_tasks.py`、`docs/CLOUD_EXECUTION.md`、`tests/test_cloud_control_plane.py`、`tests/test_cloud_docker_runner.py`。
- 已知限制：没有开 user namespace（Docker daemon 级配置，且会改变 bind mount 属主）；只读根文件系统会挡住往 site-packages 的 `pip install`，需要 `--user` 安装或关闭只读；没有自定义 seccomp 策略；网络仍由 `KEEPER_CLOUD_DOCKER_NETWORK` 决定，默认 `bridge` 仍是通的。
- 取代：无。
- 链接：[docker_runner.py](../keeper/cloud/runners/docker_runner.py) · [config.py](../keeper/cloud/config.py) · [CLOUD_EXECUTION.md](CLOUD_EXECUTION.md)

## D-076 模型窗口自动推断；分支树扁平化与去工具噪声

- 日期：2026-12-16
- 状态：accepted
- 背景：D-037 把上下文窗口挂到凭据卡，但选模型不填窗口、老卡 `context_window` 为空时仍回落 65536，1M 模型（如 deepseek-v4.1-flash）再次被按 65k 算；`/tree` 对话框把每条助手/工具消息逐级缩进并默认显示，长会话变成阶梯状噪声。
- 结论：
  1. 新增 `keeper/model_windows.py`：按模型 id 精确表 + 家族规则推断窗口（`[1m]` 后缀、deepseek-v4*、gemini-*、claude-*、gpt-*、kimi/glm/qwen 等），未知返回 None。
  2. 优先级：凭据卡显式窗口 > 显式 `KEEPER_CONTEXT_WINDOW` > 模型推断 > 默认 65536；云端 `effective_model_config` 同样在 DB/env 未显式设置时按模型推断。
  3. 凭据卡编辑器在选中已知模型且窗口为空/为上次自动填充时自动填窗口（用户手填值不覆盖）；编辑预设提供商卡也回填已存的 `context_window`。
  4. `/tree` 节点 payload 增加 `tool_only`；对话框默认隐藏工具结果与纯工具调用助手消息（当前 leaf 仍显示），提供「显示工具调用与结果」开关；缩进只在真正分叉（多子节点）处增加，单链保持平级（照 pi tree-selector）。
- 影响：`keeper/model_windows.py`（新）、`keeper/config.py`、`keeper/cloud/model_config.py`、`keeper/web/provider_routes.py`、`keeper/session_tree.py`、`web/src/components/connect/{ConnectPanel.tsx,connectApi.ts}`、`web/src/components/session-tree/SessionTreeDialog.tsx`、`web/src/i18n/strings.ts`、`tests/test_model_windows.py`（新）、`tests/test_model_service.py`、`tests/test_session_tree.py`、`web/src/components/session-tree/SessionTreeDialog.test.tsx`（新）。
- 验证：目标 pytest 63+ passed（含新增）；`tsc -b`、`npm run build` 通过；前端新增 4 个树渲染用例通过。ConnectPanel 既有 1 个 region 用例在 HEAD 同因 `models.length > 0` 条件失败（非本改动引入）。
- 链接：[model_windows.py](../keeper/model_windows.py) · [session_tree.py](../keeper/session_tree.py) · [SessionTreeDialog.tsx](../web/src/components/session-tree/SessionTreeDialog.tsx)

## D-077 拆出 confine 适配层；Linux 接入 bwrap → Landlock 执行链

- 日期：2026-12-20
- 状态：accepted
- 背景：D-072 只给 Windows 接了 OS 级写边界；Linux 上 `read-only` / `workspace-write` 的 shell 只有进程组 + 环境变量边界，越界写在 OS 层没有任何拦截。
- 结论：
  1. `keeper/sandbox.py` 拆成两层：`confine(argv, mode, workspace_root)` 只按平台返回包装后的 argv + 隔离等级（`full` / `partial`）+ `FailureClassifier`（失败归因器）；`run_sandboxed` 继续统一负责 spawn、超时、进程树清理与临时目录回收。`ConfinedArgv` 另带 `env_overrides` 与 `temp_dir`（Windows 的 `.keeper-tmp` 移入适配层创建、主流程回收）。Windows 保持 `sandbox_win_acl.py` + Job Object 不变，诚实报告 `partial`。
  2. Linux 执行链（`keeper/sandbox_linux_landlock.py` 为纯 Python ctypes runner，不引入外部二进制）：进程生命周期内探测一次并缓存；`bwrap` 优先（`--ro-bind / / --dev /dev --unshare-pid --proc /proc --die-with-parent`，仅 `workspace-write` 追加 `--tmpfs /tmp` 与 `--bind <workspace> <workspace>`），失败回退 Landlock（`prctl(PR_SET_NO_NEW_PRIVS)` + `landlock_create_ruleset` / `landlock_add_rule` / `landlock_restrict_self` + `os.execvp`；`read-only` 为 `--ro /` + `--rw /dev/null`，`workspace-write` 再追加 `/tmp` 与工作区）。探测都通过实际执行一次 `read-only + true` 验证；ABI < 5 的 Landlock 报告 `partial`，bwrap 报告 `full`；都不可用时 fail-closed 抛 `SandboxUnavailable` 并给排查提示。
  3. 失败归因：runner 自身失败（Landlock 退出码 125 + `keeper-landlock:` 前缀、bwrap 的 `bwrap:` 行、Windows 的 `SANDBOX_UNAVAILABLE:`）抛 `SandboxUnavailable`，命令未执行、不消耗模型自修次数；策略拒绝（EACCES / `read-only file system` / `operation not permitted` 等后端拒绝方言）保留正常非零结果并在 `SandboxResult` 上标 `policy_denied`，`ShellTool` 返回 `SANDBOX_DENIED` 明确回传。`SandboxResult` 新增 `enforcement` 透出隔离等级。
  4. 不照搬 Windows 的 `.keeper-tmp`；Linux 资源限制（cgroup / rlimit）、macOS Seatbelt、远端 SSH 留给后续。
- 理由：`confine` 接口与 DSH `sandbox-local` 的 `confine → ConfinedArgv(enforcement / denialSignatures / runnerFailureRules)` 同构，调用方统一按归因结果处理；纯 Python Landlock runner 避免分发额外 ELF 依赖；功能探测而非版本探测才能识别「装了 bwrap 但 userns/mount 不可用」。
- 影响：`keeper/sandbox.py`、`keeper/sandbox_linux_landlock.py`（新）、`keeper/tools/shell.py`（`SANDBOX_DENIED` 回传）、`tests/test_sandbox.py`、`docs/PERMISSION_MODES.md`、`docs/REQUIREMENTS.md`。
- 验证：Windows `tests/test_sandbox.py` 23 passed / 7 skipped（Linux 用例跳过）；WSL Ubuntu（内核 6.18，bwrap 0.11.1，Landlock ABI 7）同文件 24 passed / 6 skipped（Windows 用例跳过），覆盖 bwrap 优先、禁 bwrap 回退 Landlock、双不可用 fail-closed、workspace-write 工作区/`/tmp` 可写且工作区外拒绝、read-only 除 `/dev/null` 外拒绝、runner 失败 125 识别与策略拒绝区分；ABI 3 的 `partial` 报告由单元测试覆盖。全量 `pytest -q` 1318 passed / 20 skipped。macOS Seatbelt 与 Linux 资源限制未验证（未实现）。
- 已知限制：Landlock 回退只治理文件写，不隔离 PID 命名空间；bwrap 的 `workspace-write` 把 `/tmp` 换成私有 tmpfs（Landlock 回退写宿主 `/tmp`）；`KEEPER_EXTRA_WRITABLE_ROOTS` 仍未传给 shell 的 OS 级边界；进程内探测结果缓存不随环境变化失效（探测失败会一直 fail-closed 到进程退出）。
- 取代：无。
- 链接：[sandbox.py](../keeper/sandbox.py) · [sandbox_linux_landlock.py](../keeper/sandbox_linux_landlock.py) · [test_sandbox.py](../tests/test_sandbox.py)

## D-078 暴露 keeper 标准 MCP Server（stdio / Streamable HTTP）

- 日期：2026-12-20
- 状态：accepted
- 背景：keeper 的定位是给 Coding Agent 用的「项目工位」，但外部 agent（Claude Code / Codex / pi）此前只能靠手抄路径去读项目记忆和 `.agent/tasks.json`；阶段 1 的验收钩子与阶段 4 的 worktree 状态还原也没有标准外部入口。需要在不破坏现有 Web / CLI 行为的前提下，把项目记忆、任务队列、验收与 worktree 以标准 MCP 暴露出去。
- 选项：
  1. 只做 stdio 的临时工具脚本，不统一底层逻辑。
  2. 新增 `keeper/mcp_server.py`，用仓库已安装的 MCP SDK（`mcp>=2.3,<3`，实际 2.3.0 的 `MCPServer` API）提供 stdio + Streamable HTTP；抽 `keeper/services.py` 让 Web / CLI / MCP 共用记忆、任务、验收、worktree 服务；外部写操作统一走持久化提议，人在 CLI / Web 批准后执行（采用）。
  3. 引入额外 MCP 框架或另写 JSON-RPC 协议实现。
- 结论：
  1. **共享服务层** `keeper/services.py`：统一项目记忆读取/写入（`apply_memory_update` 复用 `plan_update` + `TidyLock` + `apply_plan`）、任务列表/详情/活跃与最近失败快照、统一完成判定（`complete_task_verified` 复用阶段 1 `evaluate_task_verification`）、项目验收触发（`run_project_verification`，固定 workspace-write，可指定会话 worktree）、会话 worktree 列表与回滚（`list_session_worktrees` / `restore_session_worktree`）。`UpdateMemoryTool`、`CompleteTaskTool`、`BlockTaskTool`、CLI `worktree restore`、Web 的 worktree restore 路由与 Web 提议路由都改走这里；项目验收配置校验在 `projects.validate_verify_config()` 统一，`set_project` 与 MCP 提议共用。
  2. **`keeper mcp` 入口**（`keeper/mcp_server.py` + `cli.py`）：默认 `--transport stdio`；`--transport streamable-http` 强制只绑定 `127.0.0.1`，路径 `/mcp`（默认端口 8765）。HTTP 每个请求都必须带 `Authorization: Bearer <token>`（外层 ASGI 中间件，`hmac.compare_digest` 比较），无 token / 错 token 返回 401；token 由 `secrets.token_urlsafe(32)` 生成并原子写入 `KEEPER_HOME/mcp_server_token.json`（POSIX 0600），`KEEPER_MCP_TOKEN` 可覆盖；损坏的 token 文件明确报错而不是静默轮换。SDK 自带 localhost DNS rebinding 保护（allowed hosts 限定 `127.0.0.1:*` / `localhost:*`）。
  3. **资源**：`keeper://memory/decisions`、`keeper://memory/lessons`、`keeper://memory/project_state`、`keeper://memory/index`（四份记忆 Markdown）；`keeper://tasks/active`（running / queued 任务快照 JSON）与 `keeper://tasks/recent-failures`（blocked / failed / interrupted 或带验收失败计数的最近任务快照 JSON）。
  4. **工具**：只读 `project_info` / `read_memory` / `list_tasks` / `get_task` / `list_worktrees` / `list_proposals`；执行 `run_verification`（触发验收）、`complete_task`（走验收钩子）、`block_task`；提议 `propose_memory_update` / `propose_project_config_update` / `propose_worktree_restore`。只读与提议工具的 MCP `readOnlyHint` 诚实标注，破坏性提议标 `destructiveHint`。
  5. **审批边界**：外部 Agent 的写项目记忆、改项目验收配置（含 `verify_commands`）、回滚会话 worktree 只调用 `propose_*`，校验后写入项目 `.agent/proposals.json`（`keeper/proposals.py`，跨进程文件锁 + 原子写；损坏拒绝覆盖），不直接改文件/注册表/删 worktree。批准路径为 `keeper proposal list|show|approve|reject [--root DIR]` 与 Web API `/api/v2/projects/{project_id}/proposals[/{id}][/approve|/reject]`；批准才执行，执行失败标 `failed` 并记录错误，只有 pending 可批准/拒绝。
  6. **完成钩子不可绕过**：MCP `complete_task` 调用 `services.complete_task` → `complete_task_verified` → `evaluate_task_verification`，验收失败返回 `is_error` 工具错误并持久化 `Task.verify_failures`，不会写 done；超过上限转 blocked。MCP 不暴露任何直接的 `store.complete` 写入口。
  7. **依赖**：复用 `pyproject.toml` 已有的 `mcp>=2.3,<3`（SDK 2.3.0 的 `mcp.server.mcpserver.MCPServer`），不增加新依赖；MCP SDK 在 `build_server` 内延迟导入，CLI 启动不受影响。
- 理由：keeper 已依赖 MCP SDK 做客户端连接器（D-045 / D-056），服务端复用同一版本最省依赖与心智负担；把所有写操作收成「提议 → 人批准 → 共享服务执行」与 keeper 既有的不可逆操作审批原则一致，也不把审批责任外包给某个外部 Agent 的权限配置；完成钩子只有一条共享路径，测试才能确定性证明 MCP 无法绕过阶段 1 验收。
- 影响：新增 `keeper/mcp_server.py`、`keeper/services.py`、`keeper/proposals.py`、`keeper/web/proposal_routes.py`、`tests/test_mcp_server.py`；修改 `keeper/projects.py`（`validate_verify_config`）、`keeper/tools/memory.py`、`keeper/tools/tasks.py`、`keeper/cli.py`（`keeper mcp` / `keeper proposal`、`worktree restore` 走共享服务）、`keeper/web/app.py`（提议路由注册、worktree restore 走共享服务）；更新 `docs/DECISIONS.md`、`docs/REQUIREMENTS.md`、`README.md`、`CHANGELOG.md`。
- 验证：新增 `tests/test_mcp_server.py` 13 个用例；用真实 MCP 客户端（SDK 的 `stdio_client` + `ClientSession`、`streamable_http_client` + `httpx2`）验证：stdio 子进程挂载（列工具 12 个 / 读 6 个资源 / 读工具 / 提议不落地）、Streamable HTTP 挂载（uvicorn 仅 127.0.0.1，无 token 与错 token 均 401，带 Bearer 可初始化并调用）、经 MCP `complete_task` 验收失败不标记完成且重试耗尽转 blocked、验收通过后才会 done；另覆盖 token 持久化/覆盖/损坏报错、CLI 分发、提议 CLI/Web 审批与拒绝、项目配置与 worktree 提议校验、Web worktree restore。全量 `pytest -q` = 1354 passed, 20 skipped。
- 已知限制：MCP Server 绑定单个项目 root（每个进程/连接一个项目），不是多项目路由；`complete_task` / `block_task` 只接受 running 任务，且 MCP 无法启动/重试任务（沿用现有任务队列入口）；`propose_memory_update` 一次只改一个记忆文件，INDEX 仍由写入逻辑自动生成；项目配置提议目前只覆盖 `verify_*` 四个验收字段，不覆盖 workers/routing 等其它设置；worktree 回滚提议的批准不检查运行中的 Web 会话是否仍在用该 worktree（Web 路由保留 session_running 检查，CLI/MCP 按服务层检查路径占用）；`run_verification` 固定 workspace-write 沙箱，read-only 场景需调用方自行判断；HTTP token 是本机共享静态 bearer token，没有多用户/细粒度作用域；MCP 工具错误文本带 SDK 的 `Error executing tool <name>:` 前缀。
- 取代：无。
- 链接：[mcp_server.py](../keeper/mcp_server.py) · [services.py](../keeper/services.py) · [proposals.py](../keeper/proposals.py) · [proposal_routes.py](../keeper/web/proposal_routes.py) · [test_mcp_server.py](../tests/test_mcp_server.py)

## D-079 拦截 git 的环境变量 / env 包装重定向

- 日期：2026-12-23
- 状态：accepted
- 背景：D-068 只拦了 `git -C` / `--git-dir` / `--work-tree` 的参数写法，但 `GIT_DIR=... git ...`、`env GIT_DIR=... git ...`、`env -C <dir> ...`、`env -S "..."` 仍能在环境变量或工作目录层把 git / 执行位置指向项目外；此前只靠逐次审批兜底。
- 选项：
  1. 交给逐次审批，静态检查只看裸 `git` 参数（维持现状）。
  2. `review()` 的 shell 分支先剥掉前置 `VAR=value` 与 `env` 包装，再对有效 argv 跑现有全部检查，并校验 `env -C` 与 git 重定向环境变量（采用）。
  3. 全局禁止 `env` / 环境赋值写法。
- 结论：
  1. `_unwrap_shell_argv` 剥离前置 `VAR=value` 与 `env` 调用（支持 `-i`/`-0`/`-v`/`-u`/`--unset`/`-C`/`--chdir`/`-S`/`--split-string`/`--`），返回有效 argv、环境赋值列表、`env -C` 目标列表；未知 `env` 选项、缺取值或 `-S` 解析失败一律带原因 `DENY`（fail-closed）。
  2. `env_redirect_reason` 校验 `env -C` 目标与 git 命令的 `GIT_DIR` / `GIT_WORK_TREE` / `GIT_COMMON_DIR` 取值：相对路径按项目根（shell 的 cwd）解析，先 `resolve()` 再判断是否仍在项目根内，越界拒绝。
  3. `dangerous_command` / `git_cross_repo_reason` / `git_write_target_reason` / `git_submodule_config_reason` 都改用剥离后的有效 argv；安全底线不随模式移动，`full-access` 下越界 env 重定向同样拒绝。
- 理由：`GIT_DIR=../main/.git git reset --hard` 和 `git --git-dir=../main/.git reset --hard` 是同一件事换了层皮；静态检查如果看不穿 `env` 包装，规则就只是装饰。`env` 不在 `shell` 白名单内，fail-closed 误拒对正常命令几乎零影响。
- 影响：`keeper/approval.py`、`tests/test_approval.py`、`docs/PERMISSION_MODES.md`。
- 验证：`tests/test_approval.py` + `tests/test_worktrees.py` 117 passed；关联 7 个测试文件 87 passed。
- 已知限制：只覆盖 `GIT_DIR` / `GIT_WORK_TREE` / `GIT_COMMON_DIR` 与 `env -C`；`python -c`、pytest 用例内部自行设环境变量或 `os.chdir` 无法静态检查，仍由逐次审批 + OS 沙箱兜底；`env -S` 按 POSIX `shlex` 拆串，Windows 反斜杠需按 shell 转义书写，写成盘符相对路径会被按 drive-relative 拒绝。
- 取代：D-068 的隐含假设「只看裸 git 参数即可覆盖重定向入口」（其余不变）。

## D-080 受管 worktree 创建即加锁，删除前解锁

- 日期：2026-12-23
- 状态：accepted
- 背景：D-061 / D-074 的会话 worktree 没有 git 级锁，外部 `git worktree prune` / `remove` 可能把会话正在使用的目录当成闲置工作树清掉；后续定时清扫也需要区分受管登记项。
- 选项：
  1. 维持现状，只靠会话 meta 的占用检查。
  2. `create_worktree` 成功后执行 `git worktree lock --reason keeper:<session_id>`，删除路径统一先 unlock（采用）。
  3. 把所有 worktree 操作改为直接读写 `.git/worktrees/*` 管理文件。
- 结论：
  1. `create_worktree` 在 `git worktree add` 成功后立即 `git worktree lock --reason keeper:<session_id> <root>`；加锁失败只记 warning，不回滚已创建的工作树。
  2. `remove_worktree` 在 `git worktree remove` 前、`discard_worktree` 在 `worktree remove --force` / 缺目录的 `prune` 前，先 `_unlock_worktree`：从给定路径沿受管根目录逐级向上尝试 `git worktree unlock`，兼容 monorepo 会话 `meta.path` 是子目录、锁挂在 worktree 根上的情况；未锁定或目录已不存在时静默。
  3. 删除前仍然先判 `removal_verdict`（非受管 / 脏 / 未合并不删），锁只是在删除路径与外部 prune 之间的保护层。
- 理由：运行中的 worktree 用 git 自身的锁声明占用，清理前显式释放；锁不替代 Keeper 自己的占用、脏与合并检查，两者叠加。
- 影响：`keeper/worktrees.py`、`tests/test_worktrees.py`。
- 验证：`tests/test_worktrees.py` 覆盖创建即锁定、普通删除前解锁、脏 worktree 丢弃前解锁、目录丢失后解锁再 prune 并删分支；`tests/test_approval.py` + `tests/test_worktrees.py` 117 passed，关联 7 个测试文件 87 passed。
- 已知限制：git lock 只管 git 自身的 prune / remove，不是进程级互斥锁；进程崩溃后锁会残留，后续定时清扫需结合会话 meta 与任务状态复核后再 unlock / 删除；没有引入 `cleanupPeriodDays` 式定时清理与 submodule 检查（留给后续）。
- 取代：无。
- 链接：[worktrees.py](../keeper/worktrees.py) · [test_worktrees.py](../tests/test_worktrees.py)

## D-081 隔离会话写越界直接拒绝

- 日期：2026-12-23
- 状态：accepted
- 背景：worktree 会话的写工具根是 worktree，但 workspace-write 下写 worktree 之外只是「越界 → 弹一次审批」，与「选了隔离工作目录」的意图不一致；Agent 误写主仓库时容易在连续操作中被顺手批准。
- 选项：
  1. 维持越界逐次审批，与普通项目会话一致。
  2. 隔离会话在 workspace-write 下把越界写直接 DENY（采用）；full-access 仍全盘放行；给 `KEEPER_WORKTREE_STRICT=0` 退回旧行为。
  3. 对所有权限模式（含 full-access）都硬拒绝。
- 结论：
  1. `review()` 新增 `isolated: bool = False`；`danger == "write"` 且不在可写根内时，`isolated=True` 返回 `DENY`（reason 说明 path is outside the isolated working folder），不再返回 `ASK`。
  2. `AgentLoop._gate_and_execute` 以 `working_root != root` 且 `worktree_isolation_strict()` 计算 `isolated` 传入；`worktree_isolation_strict()` 读 `KEEPER_WORKTREE_STRICT`，默认开启，`0/false/off/no` 关闭。
  3. full-access 仍在更早的分支直接放行（显式全盘访问是用户自己的选择）；shell 仍按逐次审批 + OS 沙箱；临时目录与 `KEEPER_EXTRA_WRITABLE_ROOTS` 仍在允许根内。
- 理由：隔离会话的价值在于「Agent 的错误写不会落到主仓库」；逐次审批依赖用户每次看清提示，不是硬边界。只对隔离会话收紧，不动普通项目会话的跨目录工作流。
- 影响：`keeper/approval.py`、`keeper/permissions.py`、`keeper/loop.py`、`tests/test_approval.py`、`tests/test_loop.py`、`docs/PERMISSION_MODES.md`。
- 验证：`tests/test_approval.py::test_isolated_session_denies_outside_write`、`tests/test_loop.py::test_worktree_session_write_outside_worktree_is_denied`；目标测试组 138 passed。
- 已知限制：只看工具层的文件写；shell 里的 `python -c` 越界写仍靠逐次审批 + OS 沙箱；worker transport（Claude/Codex 等外部执行体）的写边界由它们自己的审批/权限配置负责，不经过 `review()`。
- 取代：无。
- 链接：[approval.py](../keeper/approval.py) · [permissions.py](../keeper/permissions.py) · [loop.py](../keeper/loop.py)

## D-082 受管 worktree 定时清扫与子模块脏检查

- 日期：2026-12-23
- 状态：accepted
- 背景：D-080 给 worktree 加了锁，但崩溃/放弃的会话仍会在 `~/.keeper/worktrees/<project>/` 留下目录和 `keeper/*` 分支，没有定时回收；同时 `removal_verdict` 的 `git status` 没显式包含子模块内部改动，git 也拒绝普通 `worktree remove` 含子模块的工作树。
- 选项：
  1. 只靠用户手动删除会话时清理。
  2. 新增 `keeper/worktree_cleanup.py` 定时清扫服务（Web lifespan 启动后台任务），并把子模块状态纳入 `removal_verdict`（采用）。
  3. 启动时一次性清理，不常驻定时任务。
- 结论：
  1. `worktree_cleanup.sweep_worktrees(projects=None, *, now=None, retention=None, dry_run=False)`：扫描各项目 `worktrees_home(project_id)` 下的目录；只有「无会话 meta 引用 → 属于登记 worktree → 未被非 keeper 锁占用 → 分支仍为 `keeper/` → 超过保留期 → `removal_verdict == remove`」才删，任一读不到即保留。返回 `removed / would_remove / kept / scanned / retention_days` 报告。
  2. 配置：`KEEPER_WORKTREE_CLEANUP`（默认开）、`KEEPER_WORKTREE_RETENTION_DAYS`（默认 30）、`KEEPER_WORKTREE_CLEANUP_INTERVAL_HOURS`（默认 24）；Web 应用 lifespan 启动先扫一次，之后按间隔循环，单次异常只记日志。测试 conftest 默认设 `KEEPER_WORKTREE_CLEANUP=0` 保持确定性。
  3. `removal_verdict` 的 status 加 `--ignore-submodules=none`；新增 `_submodule_state_dirty` 解析 `git submodule status --recursive`，行首 `+` / `U` 判 `dirty`，读不到或非零 fail-closed 判 `dirty`。`remove_worktree` 在 verdict 已是 `remove` 且工作树有 `.gitmodules` 时允许 `git worktree remove --force`（不 force 的 git 会拒绝含子模块的工作树）。
- 理由：定时回收必须宁可不删：脏、未合并、他人锁定、换了分支的目录都留给人处理；子模块里的未提交内容同样是会丢的工作。
- 影响：`keeper/worktree_cleanup.py`（新）、`keeper/worktrees.py`、`keeper/web/app.py`（lifespan）、`tests/conftest.py`、`tests/test_worktree_cleanup.py`（新）、`tests/test_worktrees.py`。
- 验证：`tests/test_worktree_cleanup.py` 7 passed（近期/过期、会话引用、脏、未合并、他人锁、dry-run、lifespan 触发）；`tests/test_worktrees.py` 含子模块 clean/dirty/remove 用例通过。
- 已知限制：最近活动时间用目录 mtime 与 git 管理目录 index/HEAD/logs/HEAD 的 mtime 近似，长时间只改仓库外文件的情况可能偏旧；`git worktree remove --force` 只在 verdict 已确认干净/已合并/子模块无改动后使用；没有暴露手动清扫入口（CLI/Web API）。
- 取代：无。
- 链接：[worktree_cleanup.py](../keeper/worktree_cleanup.py) · [worktrees.py](../keeper/worktrees.py) · [test_worktree_cleanup.py](../tests/test_worktree_cleanup.py)

## D-083 合并前集成检查

- 日期：2026-12-23
- 状态：accepted
- 背景：现有 `verify_commands` 只做单支验收（在某会话的 worktree 里跑）；两个分支各自通过、合在一起语义冲突/共享文件冲突的问题没有检查，本地 worktree 也不自动合并回主分支。
- 选项：
  1. 继续只靠用户在本地手动 merge + 跑测试。
  2. 新增 `services.check_session_merge()` 与 Web 路由 `POST /api/v2/agents/{project}/sessions/{id}/worktree/merge-check`：临时 detached worktree 指向目标分支、把候选 HEAD 合入、跑 `verify_commands`、删临时目录，证据写入会话 worktree meta（采用）。
  3. 直接自动合并回主分支。
- 结论：
  1. `check_session_merge(root, session_id, target_branch=None, permission_mode=WORKSPACE_WRITE)`：要求会话有合法 worktree、工作树干净（有未提交改动 → `reason=dirty`）；候选源用当前 HEAD；目标默认 `base_branch`，其次主仓库当前分支，显式 `target_branch` 时只用它。计算 `changed_files`（`diff --name-only target...source`）与 `suspicious_files`（`.agent/`、`.git/`）。
  2. 在系统临时目录建 `git worktree add --detach <tmp> <target_head>`，用 `-c user.name/email` 与 `commit.gpgsign=false` 执行 `git merge --no-edit <source_head>`；冲突时收集 `diff --name-only --diff-filter=U` 并返回 `reason=conflict`；成功后用 `run_local_verification` 在临时 checkout 上跑项目 `verify_commands`（不经 shell、固定 workspace-write 沙箱），失败 → `verification_failed`；`finally` 里 `worktree remove --force` + prune + rmtree 兜底。
  3. 结果 `{ok, reason, message, source_branch/head, target_branch/head, changed_files, suspicious_files, merge{clean,conflicts,output}, verification, checked_at, recorded}` 通过 `Session.set_worktree_check()` 追加写入会话 worktree meta 的 `merge_check`（`_clean_worktree` 保留该字段，读会话 meta 即可拿到上次证据）；Web 路由在会话运行中返回 409，无 worktree 返回 422，完成后广播 `workbench.changed`。
  4. 不修改主工作区、不移动任何分支、不自动合并。
- 理由：把它做成「只读的集成预演」：在合入前把两个分支的真实组合状态验一次，代价只是临时 checkout 与一次验收；证据落在会话 meta 里，交付前可审计。
- 影响：`keeper/services.py`、`keeper/session.py`、`keeper/web/app.py`、`tests/test_merge_check.py`（新）、`tests/test_worktrees.py`（会话 meta 兼容）。
- 验证：`tests/test_merge_check.py` 5 passed（合并+验收通过并落 meta、验收失败、冲突清理临时 worktree、脏工作树拒绝、Web 路由）；关联 7 个测试文件 73 passed。
- 已知限制：临时 worktree 建在系统临时目录，仓库很大时 checkout + 验收成本与一次全量安装/测试同量级；`verify_commands` 为空时 `ok=true` 但 `verification.configured=false`（只是「能干净合入」，不是已验收）；可疑文件只标 `.agent/`、`.git/`；前端菜单、结果对话框与 MCP 工具入口由 D-084 补齐；不检查目标分支之后的新提交在验收后到达的竞态（只做预演，不锁分支）。
- 取代：无。
- 链接：[services.py](../keeper/services.py) · [session.py](../keeper/session.py) · [app.py](../keeper/web/app.py) · [test_merge_check.py](../tests/test_merge_check.py)

## D-084 合并检查接入 Web 前端与 MCP 工具

- 日期：2026-12-23
- 状态：accepted
- 背景：D-083 只落了共享服务与 Web HTTP 路由，Web 界面没有入口、MCP Server 没有工具，用户和外部 Agent 都用不上「合并前检查」。
- 结论：
  1. MCP `build_server` 新增工具 `check_session_merge(session_id, target_branch=None)`：调用共享 `services.check_session_merge(..., permission_mode=WORKSPACE_WRITE)`；标注 `read_idempotent`（不标只读，因为它会跑验收并写会话 meta 证据；不标破坏性）。
  2. 前端类型 `SessionMergeCheck` 与 `SessionWorktree.merge_check`；`useSessions` 新增 `checkMergeWorktree(sessionId)`（POST `/api/v2/agents/{projectId}/sessions/{sessionId}/worktree/merge-check` 后 `refresh()`）；`SessionSidebar` 透传 `onCheckMergeWorktree`；`SessionListItem` 三点菜单对 `keeper === true` 且非 running / pending_approval 的会话显示「合并前检查」，点击后弹对话框显示进行中 / `ok` 结论 + `message` + 改动文件数 / 请求错误，可关闭；i18n 增加中英 8 条 `sessionItem.mergeCheck*`。
  3. 前端不重复实现业务判定，只展示服务端返回的结果；证据本身仍由后端写入会话 meta。
- 理由：合并检查与「还原到项目目录」同属 worktree 会话的操作，放进同一三点菜单；MCP 复用同一服务函数，避免 Web 与 MCP 各写一套校验。
- 影响：`keeper/mcp_server.py`、`tests/test_mcp_server.py`、`web/src/types.ts`、`web/src/hooks/useSessions.ts`、`web/src/components/SessionSidebar.tsx`、`web/src/components/SessionListItem.tsx`、`web/src/i18n/strings.ts`、`web/src/components/SessionListItem.test.tsx`、`docs/REQUIREMENTS.md`。
- 验证：后端 `tests/test_mcp_server.py` 14 passed（新增 stdio 用例调用 `check_session_merge` 并核对会话 meta 证据）；前端 `npx tsc -b` 通过；`SessionListItem.test.tsx` 62 passed（新增 3 个合并检查用例），`SessionSidebar.test.tsx` + `useSessions.test.ts` 139 passed；`npm run build` 成功。
- 已知限制：前端对话框只显示结论、`message` 与改动文件数，不展开完整 verify 输出与冲突文件列表；会话列表行暂不显示上次检查时间徽标；MCP 用例只覆盖成功路径（失败/冲突路径由共享服务的 `tests/test_merge_check.py` 覆盖）。
- 取代：D-083 的「暂无前端按钮与 MCP 工具入口」已知限制。
- 链接：[mcp_server.py](../keeper/mcp_server.py) · [test_mcp_server.py](../tests/test_mcp_server.py) · [SessionListItem.tsx](../web/src/components/SessionListItem.tsx) · [useSessions.ts](../web/src/hooks/useSessions.ts)

## D-085 Web C 模式：Worker 子会话的接管、交还与规则复核

- 日期：2026-12-24
- 状态：accepted；首版验证限离线。
- 背景：Web pin 可直接向 Worker 发消息，但不提供 Manager 派发后由用户介入并交还同一 Worker 的流程。
- 选项：沿用 pin 或重新派发一个 Worker；或以独立子会话显式移交控制权（采用）。
- 结论：Web `dispatch_task` 创建并异步启动单个 Worker 子会话，使用交互式审批。复用会话 JSONL 和原生线程，以追加事件记录接管、交还与复核。交还后先读记录再恢复控制；规则复核可验收、续跑、有限重试或阻塞，不唤起 LLM，不引入后台常驻服务。
- 理由：在不复制上下文、不重启 Worker 的前提下让两种控制方式共存，并保留可追溯的状态、证据与停止条件。
- 影响：仅 Web Manager 派发路径；CLI / Pin / 队列仍是各自的入口。会话独立不意味着继承父会话的 worktree。真实 transport、浏览器全链路、进程恢复及跨进程互斥未纳入首版验收。
- 取代：无；本条补充 D-046 / D-047 / D-049。
- 链接：[需求](REQUIREMENTS.md#web-c-模式受管-worker-子会话d-085) · [控制权](../keeper/web/child_control.py) · [规则复核](../keeper/web/child_review.py) · [离线回归](../tests/test_web_worker_review.py)

## D-086 Web C 模式：Manager 语义复核（默认关闭）

- 日期：2026-12-24
- 状态：accepted；离线回归及真实 Manager 配模拟 Worker 的正反例已验证。
- 背景：D-085 的确定性规则复核可以验收当前窗口的有效验证，但不能判断绿测是否与任务相关或是否需要补充工作。产品方向确认：交还后 Manager 可判断结果是否满足原任务和接管期间用户追加要求，可要求原 Worker 补充工作或拒绝验收；确定性守卫永远有最终否决权。
- 选项：
  1. 只用确定性规则承担全部验收，不引入模型。
  2. 在确定性规则之上增加可选语义复核，默认关闭，显式 `KEEPER_C_REVIEW_MODE=semantic` 启用（采用）。
  3. 默认开启语义复核，调用失败时退回确定性结果。
- 结论：
  1. D-085 默认仍有效：未配置或 `KEEPER_C_REVIEW_MODE=deterministic` 时走 `DeterministicManagerReviewer`，零新增模型请求；`RuntimeRegistry(reviewer=...)` 测试注入仍优先。非法非空模式值显式 `ValueError`，不静默降级通过。
  2. 新增 `keeper/web/semantic_review.py` 的异步 `SemanticManagerReviewer.__call__(context, *, manager_runtime=None)`；复用 `_review_child_handback_async` / `_review_child_handback_inner` 的调度、claim、inflight 去重、运行中延迟复核、await 后控制权 / handback token / Worker 活动再校验、同 Worker 发送与落盘。结果必须经过 `coerce_review_result` → `enforce_review_rules` → `record_manager_review`，不另写状态机。
  3. Worker 仍在运行时延迟复核；审批待定或拒绝、取消、权限或环境问题、未知失败及不可重试的失败等硬条件在本地阻塞，不请求模型。其余情况由模型判断相关性或建议补充工作。续跑次数用尽不阻止凭新证据验收。证据须按日志顺序关联当前窗口内同一工具调用的开始和完成结果。等待期间父会话或客户端发生变化，不应用旧结论。
  4. 首版模型锁：父配置 `model` 与实际客户端绑定模型都必须精确等于 `deepseek-v4.1-flash`；父 runtime 缺失或 session 身份不匹配在发送前 blocked。只接受 keeper 的 OpenAI 兼容 `LLMClient`（每调用可传 `max_retries=0`，不隐式换模型），Anthropic / Responses / Gemini 等其他协议首版拒绝。每次有资格的复核最多一次 `chat(messages, tools=None, stream=False, max_retries=0, max_tokens=768, session_id=<child_session_id>)`，30s 异步超时；不写父会话、不调用 AgentLoop、不注册工具、不改共享客户端，无模型 fallback。
  5. 输入由白名单构造并限制条数、单字段与总长度：原始任务、接管期间用户要求、Worker 最终回复、当前窗口有效验证（命令、结果摘要、退出码 / 状态、可关联 ID）、失败 / 审批状态、重试与续跑剩余次数；脱敏明确凭据 / 令牌。系统规则与不可信数据分离，Worker 输出与工具文本不能当作指令。
  6. 模型输出必须是单个严格 JSON 对象，允许键仅 `decision`/`summary`/`next_instruction`/`evidence_id`；拒绝额外 / 重复字段、类型错误、截断、工具调用、无效 JSON 或夹杂文本，accept 必须引用当前有效验证 ID 并由代码校验。reason code、时间、身份、重试次数、`retryable`、证据与状态由代码决定；超时、异常、解析失败统一产生稳定 reason 的 `blocked`，原始异常、模型原文与 prompt 不进入日志 / JSONL。
  7. 复核要求上游返回的模型名与绑定模型一致。事件记录 `review_source`、`requested_model`、`llm_called` 及语义验收引用在 `usable_verification` 中的零基下标 `verification_index`。旧事件缺失审计字段时按确定性复核处理。
- 理由：语义模型判断"结果是否满足任务与用户追加要求"，代码守卫决定"能不能验收、能不能继续 / 重试、指令发给谁"。默认关闭避免无意增加模型请求与成本；fail-closed 避免语义不可用时自动通过。
- 影响：Web 受管 Worker 复核；非流式 Chat Completions 响应额外保留服务端模型名。其他调用不启用语义守卫。
- 验证边界：真实 Manager 对同一条模拟通过结果，任务要求该测试时验收，要求另一项指定测试且禁止补跑时阻塞。这不衡量通用准确率，也不等于真实 Worker 与真实 Manager 同场联调或浏览器全链路验证。语义复核不增加工具执行或证据采集。
- 取代：无；D-085 默认确定性规则与离线验收边界仍有效，本条仅在其上增加显式可选的语义复核实现。
- 链接：[需求](REQUIREMENTS.md#web-c-模式受管-worker-子会话d-085) · [语义复核](../keeper/web/semantic_review.py) · [规则复核](../keeper/web/child_review.py) · [运行时调度](../keeper/web/runtime.py) · [离线回归](../tests/test_web_worker_semantic_review.py)
