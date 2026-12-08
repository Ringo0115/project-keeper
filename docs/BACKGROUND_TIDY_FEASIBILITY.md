# 后台整理“前台优先”可行性评估（2026-11-25，未上线）

> 本地文档，不提交。结论：**严格保证无法在 keeper 侧成立**。2026-11-25 用户明确
> 不做后台整理（D-024）：M5.1b 只含四项，保留同步整理。本报告仅作历史评估记录，
> 不是待办，也不保留“以后重开”的计划。

## 1. 要解决什么

M5.1b 希望把自动整理放到 CLI 边界的一次性后台进程里，同时保证：

1. 已有活动会话时（即使该会话用了 `--no-tidy`），后台不得发起整理 LLM；
2. 后台已经进入整理 LLM 请求时，下一 CLI 的用户会话不能为这个请求排队到
   自然完成；不能只隔离 Python 对象或只测整理锁。

同步整理只保证在本进程会话结束后才跑；从另一个终端启动 CLI 时，仍可能与整理争用 provider。后台子进程则会让用户更容易在上一轮整理未结束时启动下一轮 CLI。

## 2. 生命周期与 LLM 边界（现状）

- 一次性 chat：`_chat_main` 创建 session + `LLMClient` → `AgentLoop.run`
  （0..N 次 `llm.chat`）→ `_maybe_auto_tidy`（同步）→ `llm.close()`。
- REPL：同上，clean exit（`/exit` / `/quit` / EOF）后自动整理；Ctrl+C 不整理。
- task attempt：`_execute_task` 创建 `LLMClient` → `run_task_once`（0..N 次
  `llm.chat`）→ `_maybe_auto_tidy` → 关闭 session。
- 整理 pass：备份成功后最多 8 次 `llm.chat`，总 deadline 600 秒；每次都是
  `LLMClient` 的同步 `httpx.Client.post`，失败重试 3 次（1s + 2s backoff）。
- 当前跨进程只有 `TidyLock`（整理 ↔ 整理 / `update_memory`），没有会话租约，
  也没有跨进程 LLM 准入。

## 3. 探针

- 探针脚本与原始输出保存在开发期记录中，不随仓库发布。
- 方法：真实本地 HTTP（`ThreadingHTTPServer`）+ 真实子进程 + `threading.Event`
  栅栏；子进程用 keeper 的 `LLMClient`。没有真实 provider、没有付费调用。
- 服务端按 prompt 里的 `TIDY_MARK` 区分“整理请求”和“用户请求”；可配置为
  并发 / 串行两种 provider 行为。
- 复现：在开发期记录中运行该探针脚本。

### 3.1 结果

| 场景 | 结果 |
|---|---|
| 活动会话租约存在 | 子进程输出 `yield: active session`；服务端收到 0 个请求 |
| 租约移除后 | 子进程发出 1 个整理请求（服务端 3 个 arrive/enter/done 事件） |
| 并发 provider，整理请求被 hold | 用户进程先完成（`done:user@1.344`），整理请求仍 hold；释放后才 `done:tidy@1.375` |
| 串行 provider，整理请求被 hold | 用户请求已到达但在锁上等待；先 `done:tidy`，后 `enter:user` / `done:user` |
| 客户端超时退出 | `LLMClient` 三次重试后 `LLMError: timed out`；服务端在客户端退出后仍完成计算（`server_computed_after_client_exit=true`） |
| 客户端在请求中途 `close()` | 调用线程约 1.0 秒内以 `RuntimeError` 结束；这是客户端侧中断，不证明服务端停止计算 |

## 4. 分析

1. **keeper 自身没有跨进程 LLM 队列。** 两个 CLI 是两个进程、两个
   `httpx.Client`，并发 provider 下用户请求不会等整理请求；探针的并发场景
   直接证明了这一点（用户 `done` 早于整理 `done`）。
2. **串行 / 限流 provider 下，前台仍会等待。** 探针的串行场景显示：即使用户
   请求先到达服务端，执行权仍在整理请求手里，用户只能等整理完成。keeper
   无法从本地改变 provider 的调度。
3. **本地取消 ≠ 远端取消。** `httpx.Client.close()` 或超时能让客户端调用
   结束，但通用 OpenAI 兼容接口不保证服务端停止生成；探针的断连场景里伪
   服务端在客户端退出后仍完成了计算。若 provider 串行，断开连接是否释放
   执行槽取决于 provider 实现，不能作为通用保证。
4. **租约只能解决“发起”。** 活动会话租约可以让后台在开始前 / 每次调用前
   放弃，从而满足第 1 条；但它无法消除已经在飞的请求，也无法阻止 provider
   把前台排在后面。
5. **“只在调用前 poll”有 TOCTOU。** 检查租约后、请求发出前，新会话仍可能
   开始；要覆盖这个窗口，只能在请求发出后继续观察并本地取消，而这又回到
   第 3 条。
6. **阻塞新会话 / 杀整理进程 / 让子进程 join 同步**都违反 brief：它们分别
   把等待转移给用户、引入半写和残锁风险，或直接退化成同步。

因此，严格满足两条验收需要至少一个 keeper 之外的条件：provider 支持真正的
并发/取消/优先级，或为整理使用独立的配额/端点，或接受“只在本地不排队”的
较弱语义。

## 5. 选项

| 方案 | 做法 | 能满足什么 | 代价 / 风险 |
|---|---|---|---|
| **A. 保持同步（已选，D-024）** | 不恢复后台路径 | 不新增后台争用；跨终端仍可能争用；M5.0 闸门 / 备份 / 守恒不变 | 退出可能多等 2–5 分钟；后台项结束，不进入范围 |
| **B. 最佳努力后台** | 活动会话租约 + 原子准入（不能只靠检查）+ 请求 in-flight 时本地 abort | 活动会话优先准入；本地不排队，不能保证 provider 不排队 | provider 串行/限流时前台仍可能等；abort 不等于远端取消；需要接受较弱验收语义 |
| **C. provider 隔离** | 整理用独立 API key / endpoint / quota（如 `KEEPER_TIDY_*`） | 前台与整理不共享 provider 配额，最接近硬保证 | 需要 provider 支持与配置决策；可能产生额外成本 |
| **D. 常驻 broker / 本地队列** | 一个前台常驻进程统一调度 LLM 请求，前台优先 | 本地优先级最强 | 引入常驻服务、状态与故障面；仍不能保证远端取消；超出 M5 形态约束 |

## 6. 最终结论（D-024）

1. **后台整理不做：** 用户明确表示从未要求后台整理；M5.1b 只含四项，后台执行不进入范围，不保留路径或配置。
2. **同步边界：** 自动整理只在 CLI 正常结束边界同步执行，只保证本进程的会话已经结束；另一个终端仍有活动会话时，双方仍可能争用 provider。`TidyLock` 只序列化整理与整理 / `update_memory`。
3. **本报告的处理：** 探针与 A/B/C 结论只作为历史评估记录保留，不是待办；不再写成“以后重开”的条件。

## 7. 当前状态

- D-024 已生效：keeper 代码保持同步整理；后台配置 / 隐藏入口 / 测试保持撤回，后台整理不进入范围。
- M5.1b 按四项结项：pinned 跨文件回滚、checkpoint 条件消费、自适应冷却、预算缩放。
- `pytest -q` 345 passed，含 `tests/test_llm_process_isolation.py`（真实 HTTP + 两个子进程，证明 keeper 没有本地串行化）与 `tests/test_tidy_sync_boundary.py`（跨进程锁边界）。
- 未提交、未改公开 `README.md`、未使用真实付费 LLM。