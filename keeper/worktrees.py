# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""会话级 git worktree：唯一直接调用 git 的模块。

一个 git 项目里的会话可以选择在独立的 worktree 里工作，而不是和别的
会话共写项目目录。会话 meta 记
``worktree: {"path", "branch", "keeper", "base", "base_branch"}``；
``path`` 是会话的工作目录（worktree 根 + 项目在仓库里的相对位置）。会话
JSONL 与项目记忆仍然留在项目目录。

设计参照 Orbital v0.27.0 的 ``agent_os/daemon_v2/worktrees.py``（GPL，
只借结构，未复制代码）。这里的函数都是阻塞的（子进程 + 超时），调用方
要放到事件循环外。没有 git 时所有查询回答“不可用”，不提供功能。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from keeper.projects import keeper_home
from keeper.subprocess_flags import hidden_window_kwargs

logger = logging.getLogger(__name__)

GIT_TIMEOUT = 15.0
ADD_TIMEOUT = 120.0
BRANCH_PREFIX = "keeper/"
INCLUDE_FILE = ".worktreeinclude"
_SLUG_MAX = 40
_SHORT_SHA = 7
_HEX = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


# --------------------------------------------------------------------------
# Running git
# --------------------------------------------------------------------------

def git_binary() -> str | None:
    return shutil.which("git")


def git_available() -> bool:
    return git_binary() is not None


def run_git(
    cwd: str | os.PathLike[str], *args: str, timeout: float = GIT_TIMEOUT
) -> subprocess.CompletedProcess | None:
    """``git -C cwd args…``；git 缺失、启动失败或超时返回 None。"""
    binary = git_binary()
    if binary is None:
        return None
    try:
        return subprocess.run(
            [binary, "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env={
                **os.environ,
                "GIT_OPTIONAL_LOCKS": "0",
                "GIT_TERMINAL_PROMPT": "0",
            },
            **hidden_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        logger.debug("git %s failed in %s", args[:2], cwd, exc_info=True)
        return None


def _out(cwd: str | os.PathLike[str], *args: str) -> str | None:
    result = run_git(cwd, *args)
    if result is None or result.returncode != 0:
        return None
    return result.stdout


def _key(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(child: str | os.PathLike[str], parent: str | os.PathLike[str]) -> bool:
    child_key, parent_key = _key(child), _key(parent)
    return child_key == parent_key or child_key.startswith(
        parent_key.rstrip(os.sep) + os.sep)


# --------------------------------------------------------------------------
# The repository a folder is in
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class RepoInfo:
    toplevel: str
    common_dir: str
    rel: str
    has_commits: bool


def repo_info(folder: str | os.PathLike[str]) -> RepoInfo | None:
    """``folder`` 所在的 git 仓库；不是仓库或没有 git 时返回 None。"""
    if not folder or not os.path.isdir(folder):
        return None
    out = _out(
        folder, "rev-parse", "--path-format=absolute",
        "--show-toplevel", "--git-common-dir",
    )
    if out is None:
        return None
    lines = out.strip().splitlines()
    if len(lines) < 2:
        return None
    top = os.path.normpath(lines[0])
    common = os.path.normpath(lines[1])
    try:
        rel = os.path.relpath(os.path.realpath(folder), os.path.realpath(top))
    except ValueError:
        return None
    if rel == ".":
        rel = ""
    if rel.startswith(".."):
        return None
    head = run_git(folder, "rev-parse", "--verify", "--quiet", "HEAD")
    has_commits = head is not None and head.returncode == 0
    return RepoInfo(top, common, rel, has_commits)


def list_worktrees(folder: str | os.PathLike[str]) -> list[dict]:
    """``git worktree list --porcelain``；主 checkout 在最前，跳过 bare /
    prunable。"""
    out = _out(folder, "worktree", "list", "--porcelain")
    if out is None:
        return []
    items: list[dict] = []
    current: dict | None = None
    for line in out.splitlines() + [""]:
        if not line.strip():
            if (
                current
                and current.get("root")
                and not current.get("bare")
                and not current.get("prunable")
            ):
                items.append(current)
            current = None
            continue
        if current is None:
            current = {}
        key, _, value = line.partition(" ")
        if key == "worktree":
            current["root"] = os.path.normpath(value)
        elif key == "HEAD":
            current["head"] = value
        elif key == "branch":
            current["branch"] = (
                value[len("refs/heads/"):]
                if value.startswith("refs/heads/") else value
            )
        elif key == "bare":
            current["bare"] = True
        elif key == "prunable":
            current["prunable"] = True
        elif key == "detached":
            current["branch"] = None
    for index, item in enumerate(items):
        item["main"] = index == 0
        item.setdefault("branch", None)
        item.pop("bare", None)
    return [item for item in items if os.path.isdir(item["root"])]


def worktree_options(project_folder: str | os.PathLike[str]) -> dict:
    """合成器“工作目录”菜单能提供什么。

    不是 git 仓库 / 没有 git 时 ``{"available": False}``。否则
    ``{"available": True, "can_create": bool, "worktrees": [{"path",
    "branch", "main"}]}``：仓库的其它 checkout，路径已经映射到项目文件夹
    在该仓库里的相对位置。
    """
    info = repo_info(project_folder)
    if info is None:
        return {"available": False}
    own = _key(info.toplevel)
    options: list[dict] = []
    for worktree in list_worktrees(project_folder):
        if _key(worktree["root"]) == own:
            continue
        path = (
            os.path.join(worktree["root"], info.rel) if info.rel
            else worktree["root"]
        )
        if not os.path.isdir(path):
            continue
        options.append({
            "path": path,
            "branch": worktree.get("branch"),
            "main": bool(worktree.get("main")),
        })
    return {
        "available": True,
        "can_create": info.has_commits,
        "worktrees": options,
    }


def existing_worktree_meta(
    project_folder: str | os.PathLike[str], path: str
) -> dict | None:
    """选择仓库的另一个 checkout 时的 ``worktree`` meta；不是本仓库的
    checkout 返回 None。"""
    if not path:
        return None
    for option in worktree_options(project_folder).get("worktrees", []):
        if _key(option["path"]) == _key(path):
            return {
                "path": option["path"],
                "branch": option.get("branch"),
                "keeper": False,
            }
    return None


# --------------------------------------------------------------------------
# What is checked out in a session's worktree now
# --------------------------------------------------------------------------

def _head_file(path: str) -> str | None:
    """``path`` 所在 checkout 的 HEAD 文件。"""
    current = os.path.abspath(path)
    for _ in range(64):
        dot = os.path.join(current, ".git")
        if os.path.isdir(dot):
            return os.path.join(dot, "HEAD")
        if os.path.isfile(dot):
            try:
                with open(dot, "r", encoding="utf-8", errors="replace") as stream:
                    first = stream.readline().strip()
            except OSError:
                return None
            if not first.startswith("gitdir:"):
                return None
            gitdir = first[len("gitdir:"):].strip()
            if not os.path.isabs(gitdir):
                gitdir = os.path.join(current, gitdir)
            return os.path.join(gitdir, "HEAD")
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent
    return None


def current_branch(
    worktree: dict | None, *, git_ok: bool | None = None
) -> str | None:
    """会话的 worktree 当前检出的分支（detached 时给短 commit id）。

    agent 可能在 shell 里改名 / 切分支；保存的 ``branch`` 不随之改变。
    读 checkout 的 HEAD 文件，不启动 git（reftable 仓库才退回一次调用）。
    """
    if not isinstance(worktree, dict):
        return None
    saved = worktree.get("branch") if isinstance(worktree.get("branch"), str) else None
    path = worktree.get("path")
    if git_ok is None:
        git_ok = git_available()
    if not git_ok or not isinstance(path, str) or not path or not os.path.isdir(path):
        return saved
    try:
        head = _head_file(path)
        if head is None:
            return saved
        with open(head, "r", encoding="utf-8", errors="replace") as stream:
            text = stream.read(512).strip()
    except OSError:
        return saved
    if text.startswith("ref:"):
        ref = text[len("ref:"):].strip()
        name = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        if name and name != ".invalid":
            return name
        out = (_out(path, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
        if out == "HEAD":
            out = (_out(path, "rev-parse", f"--short={_SHORT_SHA}", "HEAD") or "").strip()
        return out or saved
    if _HEX.fullmatch(text):
        return text[:_SHORT_SHA]
    return saved


# --------------------------------------------------------------------------
# New worktree
# --------------------------------------------------------------------------

def slugify(text: str | None, fallback: str) -> str:
    raw = unicodedata.normalize("NFKD", text or "")
    raw = raw.encode("ascii", "ignore").decode("ascii").lower()
    words = re.findall(r"[a-z0-9]+", raw)
    slug = ""
    for word in words:
        candidate = f"{slug}-{word}" if slug else word
        if len(candidate) > _SLUG_MAX:
            break
        slug = candidate
    if not slug:
        slug = re.sub(
            r"[^a-z0-9]+", "-", (fallback or "session").lower()
        ).strip("-")[:_SLUG_MAX]
    return slug or "session"


def managed_worktrees_root() -> Path:
    """keeper 管理的 worktree 根目录：``~/.keeper/worktrees``。"""
    return keeper_home() / "worktrees"


def worktrees_home(project_id: str) -> Path:
    """keeper 自己创建的 worktree 放在 ``~/.keeper/worktrees/<project>``，
    永远不在仓库或项目目录里。"""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", project_id or "project")
    return managed_worktrees_root() / safe


def _managed_path(path: str | os.PathLike[str]) -> str | None:
    """解析后的路径必须位于受管 worktree 根目录内（不含根本身）。"""
    try:
        managed = managed_worktrees_root().resolve()
        candidate = Path(path).expanduser().resolve()
    except (OSError, RuntimeError):
        return None
    if candidate == managed or not _inside(candidate, managed):
        return None
    return str(candidate)


def _anchor_from_path(path: str) -> str | None:
    """从 checkout 自己的 git common dir 求主仓库目录，不信任 meta.repo。"""
    common = (
        _out(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        or ""
    ).strip()
    if not common:
        return None
    anchor = (
        os.path.dirname(common)
        if os.path.basename(common) == ".git" else common
    )
    return anchor if os.path.isdir(anchor) else None


def _branch_exists(cwd: str, branch: str) -> bool:
    result = run_git(cwd, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    return result is not None and result.returncode == 0


class WorktreeError(RuntimeError):
    """没能创建 worktree；消息是 git 自己的话。"""


def create_worktree(
    project_folder: str | os.PathLike[str],
    *,
    project_id: str,
    first_message: str | None,
    session_id: str,
) -> dict:
    """为会话执行 ``git worktree add -b keeper/<slug> <path> HEAD``。

    分支名取首条消息的 ASCII slug（没有就取 session id）；重名时追加
    session id 尾部。worktree 放在 :func:`worktrees_home`，随后按仓库的
    ``.worktreeinclude`` 把被 git 忽略的路径复制进去。返回会话的
    ``worktree`` meta；失败抛 :class:`WorktreeError`。
    """
    info = repo_info(project_folder)
    if info is None:
        raise WorktreeError("not a git repository, or git is not available")
    if not info.has_commits:
        raise WorktreeError("the repository has no commit yet")
    base = (_out(info.toplevel, "rev-parse", "HEAD") or "").strip()
    base_branch = (
        _out(info.toplevel, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
    ).strip() or None
    home = worktrees_home(project_id)
    if _inside(home, info.toplevel) or _inside(
        home, Path(project_folder) / "keeper"
    ):
        raise WorktreeError("the worktree folder would be inside the repository")
    slug = slugify(first_message, session_id)
    tail = re.sub(r"[^a-z0-9]", "", (session_id or "").lower())[-6:] or "x"
    candidates = [slug, f"{slug}-{tail}"] + [
        f"{slug}-{tail}-{n}" for n in range(2, 20)
    ]
    branch = root = None
    for candidate in candidates:
        candidate_branch = BRANCH_PREFIX + candidate
        candidate_root = home / candidate
        if (
            not _branch_exists(info.toplevel, candidate_branch)
            and not os.path.lexists(candidate_root)
        ):
            branch, root = candidate_branch, candidate_root
            break
    if branch is None or root is None:
        raise WorktreeError("no free branch name")
    try:
        home.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise WorktreeError(f"cannot create the worktree folder: {exc}") from exc
    result = run_git(
        info.toplevel, "worktree", "add", "-b", branch, str(root), base,
        timeout=ADD_TIMEOUT,
    )
    if result is None:
        raise WorktreeError("git did not answer")
    if result.returncode != 0:
        raise WorktreeError(
            (result.stderr or result.stdout or "git worktree add failed").strip())
    # 加锁兜住外部 `git worktree prune` / `remove`：正在被会话使用的目录
    # 不应被别的进程当成闲置工作树清掉。删除路径会先 unlock。
    lock = run_git(
        info.toplevel, "worktree", "lock", "--reason",
        f"keeper:{session_id}", str(root),
    )
    if lock is None or lock.returncode != 0:
        logger.warning(
            "worktree: could not lock %s (%s)", root,
            (lock.stderr if lock is not None else "no git").strip())
    copy_included(info.toplevel, str(root))
    path = os.path.join(str(root), *info.rel.split("/")) if info.rel else str(root)
    os.makedirs(path, exist_ok=True)
    meta = {
        "path": path,
        "branch": branch,
        "keeper": True,
        "base": base,
        "repo": info.toplevel,
    }
    if base_branch:
        meta["base_branch"] = base_branch
    return meta


def copy_included(repo_root: str, worktree_root: str) -> list[str]:
    """把 ``repo_root/.worktreeinclude`` 列出的、被 git 忽略的路径复制到
    新 worktree。缺失、已跟踪、越界或已存在的路径跳过。"""
    listing = os.path.join(repo_root, INCLUDE_FILE)
    try:
        with open(listing, "r", encoding="utf-8", errors="replace") as stream:
            lines = stream.read().splitlines()
    except OSError:
        return []
    copied: list[str] = []
    for line in lines:
        rel = line.strip().strip("/").replace("\\", "/")
        if not rel or rel.startswith("#"):
            continue
        source = os.path.join(repo_root, *rel.split("/"))
        destination = os.path.join(worktree_root, *rel.split("/"))
        if (
            not os.path.lexists(source)
            or not _inside(source, repo_root)
            or os.path.lexists(destination)
        ):
            continue
        ignored = run_git(repo_root, "check-ignore", "-q", "--", rel)
        if ignored is None or ignored.returncode != 0:
            continue
        try:
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            if os.path.isdir(source) and not os.path.islink(source):
                shutil.copytree(source, destination, symlinks=True)
            else:
                shutil.copy2(source, destination, follow_symlinks=False)
            copied.append(rel)
        except OSError:
            logger.warning("worktree: could not copy %s", rel, exc_info=True)
    return copied


# --------------------------------------------------------------------------
# Removal on delete — never loses work
# --------------------------------------------------------------------------

def _submodule_state_dirty(path: str) -> bool:
    """worktree 里的子模块是否有本地改动、未提交提交或冲突。

    只看已声明子模块的 checkout 状态：``git submodule status`` 的行首
    ``+``（当前检出与索引记录不同）和 ``U``（合并冲突）算脏；未初始化的
    ``-`` 跳过（没有本地工作可丢）。``.gitmodules`` 不存在时直接放行；
    读不到状态或 git 返回非零按脏处理（fail-closed，不删）。
    """
    top = (_out(path, "rev-parse", "--show-toplevel") or "").strip() or path
    if not os.path.isfile(os.path.join(top, ".gitmodules")):
        return False
    result = run_git(path, "submodule", "status", "--recursive")
    if result is None or result.returncode != 0:
        return True
    for line in result.stdout.splitlines():
        if line[:1] in {"+", "U"}:
            return True
    return False


def removal_verdict(meta: dict) -> str:
    """keeper 建的 worktree 能不能删：``"remove"`` 或原因
    （``not_keeper`` / ``missing`` / ``no_git`` / ``dirty`` / ``unmerged``）。"""
    if not isinstance(meta, dict) or meta.get("keeper") is not True:
        return "not_keeper"
    path = meta.get("path")
    branch = meta.get("branch")
    if not isinstance(path, str) or not os.path.isdir(path):
        return "missing"
    if not git_available():
        return "no_git"
    # --ignore-submodules=none：子模块里的未跟踪/修改内容也要体现在状态里，
    # 不能因为用户配置了 ignoreSubmodules 就被当成干净。
    status = run_git(
        path, "status", "--porcelain", "--untracked-files=all",
        "--ignore-submodules=none",
    )
    if status is None or status.returncode != 0:
        return "no_git"
    if status.stdout.strip():
        return "dirty"
    if _submodule_state_dirty(path):
        return "dirty"
    tip = (_out(path, "rev-parse", "HEAD") or "").strip()
    if not tip:
        return "no_git"
    merged = False
    for target in (meta.get("base_branch"), meta.get("base")):
        if not isinstance(target, str) or not target:
            continue
        if target == meta.get("base_branch") and not _branch_exists(path, target):
            continue
        result = run_git(path, "merge-base", "--is-ancestor", tip, target)
        if result is not None and result.returncode == 0:
            merged = True
            break
    if not merged:
        remotes = _out(
            path, "for-each-ref", "--contains", tip,
            "--format=%(refname)", "refs/remotes",
        )
        merged = bool(remotes and remotes.strip())
    if not merged:
        return "unmerged"
    return "remove"


def remove_worktree(meta: dict) -> str:
    """在 :func:`removal_verdict` 允许时删除 keeper 建的 worktree
    （``git worktree remove`` + ``git branch -d``，从不 force）。"""
    verdict = removal_verdict(meta)
    if verdict != "remove":
        return verdict
    path = meta["path"]
    root = (_out(path, "rev-parse", "--show-toplevel") or "").strip() or path
    common = (
        _out(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        or ""
    ).strip()
    anchor = (
        os.path.dirname(common)
        if common and os.path.basename(common) == ".git" else common
    )
    if not anchor or not os.path.isdir(anchor):
        return "no_git"
    _unlock_worktree(anchor, root)
    remove_args = ["worktree", "remove"]
    if os.path.isfile(os.path.join(root, ".gitmodules")):
        # git 拒绝普通 remove 含子模块的 worktree（"working trees containing
        # submodules cannot be moved or removed"）。上面的 verdict 已经
        # 确认干净、已合并、子模块无改动，这里才允许 --force。
        remove_args.append("--force")
    result = run_git(anchor, *remove_args, root)
    if result is None or result.returncode != 0:
        logger.info(
            "worktree: kept %s (%s)", root,
            (result.stderr if result else "no git").strip())
        return "dirty"
    branch = meta.get("branch")
    if isinstance(branch, str) and branch.startswith(BRANCH_PREFIX):
        run_git(anchor, "branch", "-d", branch)
    return "removed"


def _worktree_anchor(meta: dict) -> str | None:
    """能执行 ``git worktree`` 的主仓库目录。"""
    repo = meta.get("repo")
    if isinstance(repo, str) and repo and os.path.isdir(repo):
        return repo
    path = meta.get("path")
    if not isinstance(path, str) or not os.path.isdir(path):
        return None
    common = (
        _out(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        or ""
    ).strip()
    if not common:
        return None
    anchor = (
        os.path.dirname(common)
        if os.path.basename(common) == ".git" else common
    )
    return anchor if os.path.isdir(anchor) else None


def _unlock_worktree(anchor: str | None, path: str | os.PathLike[str]) -> None:
    """尽力解除 Keeper 给 worktree 加的 git 锁；未锁定或已不存在时静默。

    monorepo 会话的 ``meta.path`` 是 worktree 内的子目录，登记的锁却挂在
    worktree 根上；所以从 ``path`` 起沿受管根目录逐级向上试，命中即停。
    """
    if not anchor:
        return
    candidates: list[str] = []
    current = Path(path)
    try:
        managed = managed_worktrees_root().resolve()
    except (OSError, RuntimeError):
        managed = None
    while True:
        candidates.append(str(current))
        parent = current.parent
        if (
            managed is None
            or parent == current
            or not _inside(parent, managed)
        ):
            break
        current = parent
    for candidate in candidates:
        result = run_git(anchor, "worktree", "unlock", candidate)
        if result is not None and result.returncode == 0:
            return


def _drop_branch(anchor: str | None, branch: object) -> None:
    if (
        anchor
        and isinstance(branch, str)
        and branch.startswith(BRANCH_PREFIX)
    ):
        run_git(anchor, "branch", "-D", branch)


def discard_worktree(meta: dict) -> str:
    """状态还原：强制丢弃 keeper 建的 worktree（删目录 + 它自己的分支）。

    与 :func:`remove_worktree` 不同，这里**故意不要** clean/merged 检查：
    调用方是在“放弃这次运行”的明确动作里。主工作区不受影响。只接受
    ``keeper: true`` 且 ``path`` 位于受管 worktree 根目录内的记录，避免
    误删用户自己的 checkout 或项目外目录。

    monorepo 会话的 ``path`` 是 worktree 内的项目子目录：先通过
    ``git rev-parse --show-toplevel`` 求真实 worktree 根，再移除整棵
    worktree，避免只删子目录而留下 worktree 登记和分支。
    """
    if not isinstance(meta, dict) or meta.get("keeper") is not True:
        return "not_keeper"
    path = meta.get("path")
    if not isinstance(path, str) or not path.strip():
        return "missing"
    resolved = _managed_path(path)
    if resolved is None:
        return "refused"
    if not os.path.isdir(resolved):
        anchor = _worktree_anchor(meta)
        if anchor:
            _unlock_worktree(anchor, resolved)
            run_git(anchor, "worktree", "prune")
        _drop_branch(anchor, meta.get("branch"))
        return "missing"

    top = (_out(resolved, "rev-parse", "--show-toplevel") or "").strip()
    if top:
        root = _managed_path(top)
        if root is None:
            return "refused"
    else:
        root = resolved
    # 主仓库锚点优先从 checkout 自己的 git 元数据求，不依赖可伪造的 meta.repo。
    anchor = _anchor_from_path(root) or _worktree_anchor(meta)
    _unlock_worktree(anchor, root)
    removed = False
    if anchor:
        result = run_git(
            anchor, "worktree", "remove", "--force", root, timeout=ADD_TIMEOUT
        )
        removed = result is not None and result.returncode == 0
    if not removed:
        shutil.rmtree(root, ignore_errors=True)
        removed = not os.path.exists(root)
        if anchor:
            run_git(anchor, "worktree", "prune")
    if not removed:
        return "failed"
    _drop_branch(anchor, meta.get("branch"))
    return "discarded"
