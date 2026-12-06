"""system prompt。静态说明在前，项目记忆拼在最后，任务块再拼在记忆之后。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from keeper.memory import render_memory
from keeper.projects import Project, keeper_home
from keeper.skill_catalog import scan_shared
from keeper.text_io import read_text_lenient
from keeper.workers import WorkerSpec, render_roster

# 照搬 upstream agent_os/agent/prompt_builder.py:140 的截断上限。
_BOOTSTRAP_TRUNCATE = 20_000


def _read_truncated(filepath: str) -> str | None:
    """Read a file, truncating at _BOOTSTRAP_TRUNCATE chars. Returns None if missing."""
    # 照搬 upstream agent_os/agent/prompt_builder.py:878-885。
    content = read_text_lenient(filepath, limit=_BOOTSTRAP_TRUNCATE + 1)
    if content is None:
        return None
    if len(content) > _BOOTSTRAP_TRUNCATE:
        content = content[:_BOOTSTRAP_TRUNCATE] + "\n... [truncated]"
    return content if content.strip() else None


def _global_preferences() -> str | None:
    """用户级个人偏好：``keeper_home()/user_preferences.md``。

    段落格式照搬 upstream agent_os/agent/prompt_builder.py:484-490。
    """
    content = _read_truncated(str(keeper_home() / "user_preferences.md"))
    if content is None:
        return None
    return f"## Global User Preferences\n\n{content}"


@dataclass(frozen=True)
class TaskContext:
    """本次 attempt 的任务上下文；只在任务模式下注入。"""

    id: str
    title: str
    attempt_number: int
    session_id: str


def _task_block(task: TaskContext) -> str:
    return f"""# 当前任务（M3 任务队列）

本节规则优先于上面的通用规则；冲突时以本节为准。

- id: {task.id}
- title: {task.title}
- 这是第 {task.attempt_number} 次 attempt；session={task.session_id}。
- 完成流程：任务真正完成后，先调用 complete_task，再给出简短回答；
  只输出文本说“做完了”不算完成。
- 无法完成时调用 block_task，reason 必须写清具体原因；空原因会被拒绝。
- 完成或阻塞后直接给出简短回答，不要再调用其他工具。"""


CONTEXT_MARKER = "[keeper-context]"
CONTEXT_UPDATE_MARKER = "[keeper-context-update]"


def _static_base(root: Path) -> str:
    """会话期间不会变的 system 头部；动态内容全部走 context sections。"""
    return f"""你是 keeper，一个跑在本地项目里的 agent。

项目根目录：{root}

运行形态：
- keeper 是本地 agent 应用：桌面壳、浏览器里的 Web 界面、命令行都是入口，命令行不是唯一形态，也不是「keeper 本身」。
- 用户说「左侧栏」「任务页」「自动任务」「设置页」时，指的是 keeper 的 Web / 桌面界面。不要声称自己没有界面、只是命令行工具。
- 项目页的「任务」里有「队列 / 自动任务」两个页签；自动任务（Automations）是定时或文件监听触发器，由用户通过聊天或页面创建。后端未接通时列表为空，不要凭空描述不存在的任务。
- 你操作的是项目文件和工具，不直接操作界面；用户的界面操作会以消息、审批或工具结果的形式到达。

可用工具：
- read_file / list_dir / search：只读，直接执行。
- write_file：新建或覆盖项目文件，执行前需要用户确认。
- update_memory：提议更新项目记忆（decisions / lessons / project_state）；写入前展示 diff 并请求确认。
- request_memory_checkpoint：请求在下一次记忆整理轮整理项目记忆；只写请求标记，不立即整理，也不绕过 due 闸门。
- shell：执行受限命令（argv 数组、命令白名单、固定项目根目录），执行前需要用户确认。

工作方式：
- 先用工具看清现状，再下结论；不要凭想象编造文件内容。
- 路径一律相对项目根目录。
- 工具失败会返回以 "ERROR:" 开头的文本，读懂它再调整，不要原样重试。
- 删除操作和高危命令会被直接拒绝；写入/执行被拒绝时，换一种更小的方案，
  或向用户说明需要什么，不要把同一条命令原样重试。
- shell 不支持管道、重定向和 shell 语法；需要复杂操作时用多个简单命令，
  或者改用 read_file / list_dir / search / write_file。
- 任务完成时直接给出简短回答，不再调用工具。

记忆维护：
- 项目记忆会在会话上下文中提供；不要用 read_file 重复读它。
- 任务结束、确认了耐久决策 / 教训、或当前状态变化时，用 update_memory 提议写入。
- add 追加一条 entry；supersede 用新条目替换旧条目，旧条目会原样进入 *_ARCHIVE.md。
- 一条 entry 是一行；细节放 detail；主题分组用 section。INDEX.md 自动生成，不能手改。
- 记忆是笔记，不是第二份需求文档；只记耐久事实，不记日常流水账。

回答用简体中文，除非任务本身要求其他语言。""".rstrip()


@dataclass(frozen=True)
class PromptPlan:
    """静态 system 头 + 会被单独渲染成会话上下文/增量补丁的动态段。"""

    static: str
    sections: dict[str, str]


def _skills_section() -> str | None:
    """可用技能清单：全局与用户 home 下启用中的技能。

    照搬 upstream agent_os/agent/prompt_builder.py:789-829 的表述；keeper
    暂无项目级技能，``shadowed_by`` 为空。开关关掉的技能、被同名技能遮蔽的
    技能都不出现，所以设置页的开关会影响下一轮 run 的上下文。
    """
    try:
        rows = scan_shared(shadowed_by=(), require_description=True)
    except Exception:
        return None
    if not rows:
        return None
    lines = [
        "## 技能",
        "",
        "如果下面的技能与任务匹配，动手前先读它的 SKILL.md：里面是之前"
        "验证过的步骤和已知的坑。",
        "",
        "可用技能：",
    ]
    for row in rows:
        lines.append(f"- {row['name']}: {row['description']} ({row['path']})")
    return "\n".join(lines)


def context_sections(
    root: Path,
    task: TaskContext | None = None,
    context_window: int | None = None,
    *,
    include_project_memory: bool = True,
) -> dict[str, str]:
    """按固定顺序返回所有动态段；空段不出现。

    ``include_project_memory=False`` is the Quick Tasks session: global
    preferences still go in, project memory does not.
    """
    sections: dict[str, str] = {}
    preferences = _global_preferences()
    if preferences:
        sections["preferences"] = preferences
    skills = _skills_section()
    if skills:
        sections["skills"] = skills
    if include_project_memory:
        memory = render_memory(root, context_window=context_window)
        if memory:
            sections["memory"] = memory
    if task is not None:
        sections["task"] = _task_block(task)
    return sections


def system_prompt_plan(
    root: Path,
    task: TaskContext | None = None,
    context_window: int | None = None,
    *,
    include_project_memory: bool = True,
) -> PromptPlan:
    return PromptPlan(
        static=_static_base(root),
        sections=context_sections(
            root,
            task,
            context_window,
            include_project_memory=include_project_memory,
        ),
    )


def render_context_message(
    sections: dict[str, str],
    *,
    update: bool = False,
) -> str:
    """把动态段渲染成一条会话消息；更新版只含发生变化的段。"""
    if not sections:
        return ""
    if update:
        header = (
            f"{CONTEXT_UPDATE_MARKER}\n\n"
            "以下是 keeper 运行期间系统上下文的变更。请以最新内容为准；"
            "与更早的上下文或系统提示冲突时，以本条为准。"
        )
    else:
        header = (
            f"{CONTEXT_MARKER}\n\n"
            "以下是本会话的系统上下文（个人偏好、项目记忆、任务）。"
            "请把它当作系统级上下文使用。"
        )
    return f"{header}\n\n" + "\n\n".join(sections.values()).rstrip()


def system_prompt(
    root: Path,
    task: TaskContext | None = None,
    context_window: int | None = None,
) -> str:
    """兼容旧调用：静态头 + 全部动态段拼成一个字符串。"""
    plan = system_prompt_plan(root, task, context_window)
    parts = [plan.static, *plan.sections.values()]
    return "\n\n".join(part for part in parts if part).rstrip()


def manager_system_prompt(
    root: Path,
    project: Project,
    workers: Iterable[WorkerSpec],
    context_window: int | None = None,
) -> str:
    """管理者的 system prompt：职责 + 部署指令 + 名册 + 项目记忆。

    该路径由 ``system_override`` 传入，仍是整段 prompt；Web 项目聊天走
    ``PromptPlan`` 的静态头 + 尾部上下文补丁。
    """
    root_path = Path(root).resolve()
    parts = [
        f"""你是 keeper 的项目管理者，负责项目「{project.name}」（id: {project.id}）。

项目根目录：{root_path}

职责：
- 维护 PROJECT_STATE / DECISIONS / LESSONS / INDEX 四个项目记忆文件；运行开始重新读盘，运行结束写回。
- 运行形态：keeper 是本地 agent 应用（桌面壳 / 浏览器 Web / 命令行入口）；本次会话可能从任一入口发起，不要自称纯 CLI 工具或声称看不到界面。
- 负责规划、委派、监督和记录；把任务切开，交给合适的 worker。
- 自己处理小事：读文件、短改动、直接回答；编码和长任务优先派给 worker。
- 不可逆操作仍需用户审批；worker 按 hands-off 执行，worker 不可再派 worker。
- worker 名册是数据，由你判断谁合适；不按固定打分规则选择。
- worker 的产出按完成记录核验；纯文本不算完成。

回答用简体中文，除非任务本身要求其他语言。"""
    ]

    instructions = project.instructions.strip()
    # 全局个人偏好放在部署指令之前：keeper 把它排在 semi-stable 段首位。
    preferences = _global_preferences()
    if preferences:
        parts.append(preferences)

    skills = _skills_section()
    if skills:
        parts.append(skills)

    if instructions:
        parts.append(
            "## 项目部署指令（优先）\n\n"
            "以下部署指令优先于名册中的通用路由建议：\n\n"
            f"{instructions}"
        )

    parts.append(render_roster(workers))

    memory = render_memory(root_path, context_window=context_window)
    if memory:
        parts.append(memory)
    return "\n\n".join(parts).rstrip() + "\n"
