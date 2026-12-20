# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""全局设置 → 子 agent：真实检测、安装提示与 locate。

这一批只覆盖「未安装」卡片：在 PATH（或用户指定的 locate 覆盖）里找到
外部 CLI、跑一次 ``--version``、给出该平台的安装命令，并提供 locate 的
提示词与测试接口。登录 / 登出 / 凭据仍由空桩模块回 501。

检测结果缓存 60 秒：打开设置页不会每次渲染都起子进程；前端点「刷新」或
带 ``check=1`` 打开时强制重探。locate 的提示词是 keeper 自己的措辞，解析
复用 ``keeper.locate_answer``（容忍 YAML、代码块、裸路径）。
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from keeper.locate_answer import LocateAnswerError, parse_locate_answer
from keeper.projects import keeper_home
from keeper.sub_agent_config import SubAgentConfigStore
from keeper.subprocess_flags import hidden_window_kwargs
from keeper.web import agent_quota
from keeper.workers import DEFAULT_WORKER_SPECS

CACHE_TTL_SECONDS = 60.0
PROBE_TIMEOUT_SECONDS = 15.0
LOGIN_TIMEOUT_SECONDS = 10.0

# slug -> (可执行文件名, 安装命令)。内置 loop 不在此表里。
_CLI_INFO: dict[str, tuple[str, str]] = {
    "claude-code": ("claude", "npm install -g @anthropic-ai/claude-code"),
    "codex": ("codex", "npm install -g @openai/codex"),
    "pi": (
        "pi",
        "npm install -g --ignore-scripts @earendil-works/pi-coding-agent",
    ),
}
CLI_SLUGS: tuple[str, ...] = tuple(_CLI_INFO)

_NAMES = {spec.slug: spec.name for spec in DEFAULT_WORKER_SPECS}

_VERSION_RE = re.compile(r"\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?")


def is_cli_slug(slug: str) -> bool:
    return slug in _CLI_INFO


def default_direct_target(
    detections: dict[str, "Detection"] | None = None,
) -> str | None:
    """新项目默认直连的单个强 Agent（已安装外部 CLI 中按偏好取第一个）。

    显式开关：项目 ``default_pinned_target`` 为 slug 即直连该 worker，为
    ``None`` 回到 Manager；创建请求可以直接传该字段覆盖这里的默认选择。
    """
    if detections is None:
        detections = detect_all()
    for slug in CLI_SLUGS:
        detection = detections.get(slug)
        if detection is not None and detection.installed:
            return slug
    return None


def display_name(slug: str) -> str:
    return _NAMES.get(slug, slug)


def install_command(slug: str) -> str:
    return _CLI_INFO[slug][1]


@dataclass(frozen=True)
class Detection:
    """一次探测的结果；``installed`` 只看可执行文件是否存在。"""

    installed: bool
    binary_path: str | None = None
    version: str | None = None
    override_path: str | None = None
    override_missing: bool = False
    version_output: str | None = None
    error: str | None = None


_cache: dict[str, tuple[float, Detection]] = {}
_cache_lock = threading.Lock()


def _store() -> SubAgentConfigStore:
    return SubAgentConfigStore(str(keeper_home() / "sub_agent_config.json"))


def _probe_env(path_prepend: list[str]) -> dict[str, str]:
    """把 locate 的 ``path_prepend`` 放到 PATH 最前，其余继承当前环境。"""
    env = dict(os.environ)
    if not path_prepend:
        return env
    existing = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    front = [p for p in path_prepend if p and p not in existing]
    env["PATH"] = os.pathsep.join(front + existing)
    return env


def launch_env(slug: str, store: SubAgentConfigStore | None = None) -> dict[str, str]:
    """The environment a probe/worker for ``slug`` starts with.

    Same precedence as dispatch: the locate override's ``path_prepend`` goes
    to the front of PATH, and its env names fill only variables the current
    environment does not already define (empty values are ignored). Probes
    must use the same environment as a real dispatch, or a version manager
    the user configured would work for workers but not for the model list.
    """
    store = store or _store()
    override = store.get_override(slug)
    path_prepend = list(override["path_prepend"]) if override else []
    env = _probe_env(path_prepend)
    if override:
        for name, value in (override.get("env") or {}).items():
            if value and name not in env:
                env[name] = value
    return env


def detected_binary(slug: str) -> str | None:
    """The executable the last detection sweep found for ``slug``, or None."""
    if not is_cli_slug(slug):
        return None
    detection = detect_all().get(slug)
    return detection.binary_path if detection is not None else None


def run_version(
    binary: str, path_prepend: list[str] | None = None
) -> tuple[str | None, str | None]:
    """跑 ``<binary> --version``，返回 ``(输出, 错误)``。

    输出取 stdout，空则取 stderr；退出码非 0 视为探测失败。找不到、没有
    执行权限、超时都折成一句人话错误，不抛给 HTTP 层。
    """
    try:
        result = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_TIMEOUT_SECONDS,
            env=_probe_env(path_prepend or []),
            shell=False,
            **hidden_window_kwargs(),
        )
    except subprocess.TimeoutExpired:
        return None, f"{binary} --version 超时（{PROBE_TIMEOUT_SECONDS:g}s）"
    except OSError as exc:
        return None, f"无法执行 {binary}：{exc}"

    output = (result.stdout or "").strip() or (result.stderr or "").strip()
    if result.returncode != 0:
        return output or None, f"{binary} --version 退出码 {result.returncode}"
    return output or None, None


def _parse_version(output: str | None) -> str | None:
    if not output:
        return None
    match = _VERSION_RE.search(output)
    if match:
        return match.group(0)
    return output.splitlines()[0].strip()[:120] or None


def detect_one(slug: str, store: SubAgentConfigStore | None = None) -> Detection:
    """探测一个 CLI；用户指定过位置时优先用它。"""
    if not is_cli_slug(slug):
        raise KeyError(slug)
    store = store or _store()
    override = store.get_override(slug)
    override_path = override["binary"] if override else None
    path_prepend = list(override["path_prepend"]) if override else []

    candidate: str | None = None
    override_missing = False
    if override is not None:
        if Path(override_path or "").is_file():
            candidate = override_path
        else:
            # 用户指定的位置已经不在：不悄悄回落到 PATH，卡片会明确提示。
            override_missing = True
    if candidate is None and not override_missing:
        candidate = shutil.which(_CLI_INFO[slug][0])

    if candidate is None:
        return Detection(
            installed=False,
            override_path=override_path,
            override_missing=override_missing,
        )

    output, error = run_version(candidate, path_prepend)
    return Detection(
        installed=True,
        binary_path=candidate,
        version=_parse_version(output),
        override_path=override_path,
        version_output=output,
        error=error,
    )


def detect_all(*, refresh: bool = False) -> dict[str, Detection]:
    """并行探测全部 CLI；``refresh`` 绕过缓存。"""
    now = time.monotonic()
    with _cache_lock:
        cached = {
            slug: detection
            for slug, (stamp, detection) in _cache.items()
            if not refresh and now - stamp < CACHE_TTL_SECONDS
        }
    missing = [slug for slug in CLI_SLUGS if slug not in cached]
    if missing:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=len(missing)
        ) as pool:
            results = list(pool.map(detect_one, missing))
        stamp = time.monotonic()
        with _cache_lock:
            for slug, detection in zip(missing, results):
                _cache[slug] = (stamp, detection)
        cached.update(zip(missing, results))
    return cached


def available_agents_payload() -> list[dict]:
    """``GET /api/v2/agents/available`` 的真数据，照 Orbital 的载荷形状。

    与设置页的 ``sub_agents_payload`` 共用 ``detect_all`` 的 60 秒缓存；
    这里只给队列/聊天选人控件需要的字段，不带安装命令和参数 schema。
    内置 loop 不出现：选人菜单的 keeper 行代表管理者。

    登录状态是真实探测（Batch 5）：

    - claude-code：``claude auth status --json`` 的 ``loggedIn``；
    - codex：``codex login status`` 的退出码。

    探测超时 / 无法判断时 ``credential_state`` 为 ``"unknown"``，仍按
    「可运行」处理（``ready`` 不因未知而 false），与 Orbital 一致：只有
    明确的「未登录」才把 ready 压下去并给出 ``not_ready`` 原因。额度来自
    ``keeper/web/agent_quota.py`` 的进程内快照；拿不到就不带 ``quota``。
    """
    detections = detect_all(refresh=False)
    login_states = _login_states(detections)
    quotas = agent_quota.snapshots()
    payload: list[dict] = []
    for spec in DEFAULT_WORKER_SPECS:
        if spec.kind == "built-in":
            continue
        detection = detections[spec.slug]
        login = login_states.get(spec.slug) or {
            "configured": None, "state": "unknown", "detail": None}
        missing_login = login["configured"] is False
        ready = bool(detection.installed and not missing_login)
        if not detection.installed:
            not_ready = {"reason": "not_installed", "detail": None}
        elif missing_login:
            not_ready = {"reason": "signed_out", "detail": login.get("detail")}
        else:
            not_ready = None
        entry = {
            "slug": spec.slug,
            "name": spec.name,
            "installed": detection.installed,
            "binary_path": detection.binary_path,
            "version": detection.version,
            "ready": ready,
            "not_ready": not_ready,
            "dependencies_met": True,
            "missing_dependencies": [],
            "credentials_configured": (
                not missing_login if detection.installed else False),
            "missing_credentials": (
                [_LOGIN_KEYS[spec.slug]] if missing_login else []),
            # None = 未安装，不适用；unknown = 探测没给出答案，但可运行。
            "credential_state": (
                login["state"] if detection.installed else None),
            "update_needed": False,
            "min_version": None,
        }
        if spec.slug in quotas:
            entry["quota"] = quotas[spec.slug]
        payload.append(entry)
    return payload


_LOGIN_KEYS = {
    "claude-code": "claude_auth",
    "codex": "codex_auth",
    "pi": "pi_auth",
}

_login_cache: dict[str, tuple[float, dict]] = {}
_login_lock = threading.Lock()


def _run_login_probe(
    slug: str, binary: str, path_prepend: list[str]
) -> dict:
    """跑一次登录状态探测；任何失败都收敛成 ``unknown``，不抛异常。"""
    if slug == "claude-code":
        argv = [binary, "auth", "status", "--json"]
    elif slug == "codex":
        argv = [binary, "login", "status"]
    else:
        return {"configured": None, "state": "unknown", "detail": None}
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LOGIN_TIMEOUT_SECONDS,
            env=_probe_env(path_prepend),
            shell=False,
            **hidden_window_kwargs(),
        )
    except subprocess.TimeoutExpired:
        return {"configured": None, "state": "unknown", "detail": "timeout"}
    except OSError as exc:
        return {"configured": None, "state": "unknown", "detail": str(exc)}

    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    if slug == "codex":
        # `codex login status` 是纯文本：退出码 0 = 已登录。
        if result.returncode == 0:
            return {"configured": True, "state": "configured", "detail": None}
        return {
            "configured": False,
            "state": "missing",
            "detail": (stdout or stderr or f"exit {result.returncode}")[:300],
        }

    if result.returncode != 0:
        # 可能是未登录，也可能是 CLI 太旧没有 auth 子命令；两者都按
        # Orbital 的退出码语义读作未登录，并把原话留在 detail 里。
        return {
            "configured": False,
            "state": "missing",
            "detail": (stdout or stderr or f"exit {result.returncode}")[:300],
        }
    try:
        data = json.loads(stdout)
    except ValueError:
        # 有的 CLI 版本多行输出，但最后一行仍是完整 JSON。
        try:
            data = json.loads(stdout.splitlines()[-1] if stdout else "")
        except (ValueError, IndexError):
            return {"configured": None, "state": "unknown",
                    "detail": stdout[:300]}
    if not isinstance(data, dict) or "loggedIn" not in data:
        return {"configured": None, "state": "unknown", "detail": stdout[:300]}
    logged_in = bool(data.get("loggedIn"))
    return {
        "configured": logged_in,
        "state": "configured" if logged_in else "missing",
        "detail": None if logged_in else (stdout or None),
    }


def _login_states(
    detections: dict[str, Detection], *, refresh: bool = False
) -> dict[str, dict]:
    """并行探测已安装 CLI 的登录状态（60 秒缓存，与安装检测同寿命）。"""
    now = time.monotonic()
    with _login_lock:
        cached = {
            slug: state for slug, (stamp, state) in _login_cache.items()
            if not refresh and now - stamp < CACHE_TTL_SECONDS
        }
    pending = [
        slug for slug in CLI_SLUGS
        if slug not in cached
        and detections.get(slug) is not None
        and detections[slug].installed
    ]
    # 未安装的不探测：没有可执行文件，探测只会得到一条无意义的失败。
    with _login_lock:
        for slug in CLI_SLUGS:
            if slug not in pending and slug not in cached:
                _login_cache.pop(slug, None)
    if pending:
        def probe(slug: str) -> tuple[str, dict]:
            detection = detections[slug]
            binary = detection.binary_path or _CLI_INFO[slug][0]
            if not Path(binary).is_file() and shutil.which(binary) is None:
                # Detection said installed but the path is gone: no probe.
                return slug, {
                    "configured": None, "state": "unknown",
                    "detail": "binary not found"}
            store = _store()
            override = store.get_override(slug)
            path_prepend = list(override["path_prepend"]) if override else []
            state = _run_login_probe(slug, binary, path_prepend)
            return slug, state

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=len(pending)
        ) as pool:
            results = dict(pool.map(probe, pending))
        stamp = time.monotonic()
        with _login_lock:
            for slug, state in results.items():
                _login_cache[slug] = (stamp, state)
        cached.update(results)
    return cached


def invalidate(slug: str | None = None) -> None:
    with _cache_lock:
        if slug is None:
            _cache.clear()
        else:
            _cache.pop(slug, None)
    with _login_lock:
        if slug is None:
            _login_cache.clear()
        else:
            _login_cache.pop(slug, None)


_PROMPT = """keeper（一个桌面应用）在这台机器上找不到 {name}。请报告你的安装位置，方便 keeper 启动你。

用 shell 命令确认自己的位置（`command -v`、`which`，Windows 上用 `Get-Command`）。只回复下面这段 YAML，不要加别的内容：

agent: <你的产品名>
command: <keeper 应该启动的可执行文件绝对路径；优先稳定启动器或软链接，不要用带版本号的内部文件>
target: <启动器指向的真实文件；没有就省略>
version: <你的版本>
env: <keeper 必须设置的环境变量名，只要名字，不要值；没有写 {{}}>
path: <必须加到 PATH 的目录，例如版本管理器的 node 目录；没有写 []>
"""


def locate_prompt(slug: str) -> str:
    return _PROMPT.format(name=display_name(slug))


def test_locate(slug: str, answer: str) -> dict:
    """解析用户粘贴的回答，确认可执行文件存在并跑一次版本检查。"""
    if not is_cli_slug(slug):
        raise KeyError(slug)
    try:
        parsed = parse_locate_answer(answer)
    except LocateAnswerError as exc:
        return {"ok": False, "error": str(exc)}

    binary = parsed.command
    if not os.path.isabs(binary) or not os.path.isfile(binary):
        return {"ok": False, "binary": binary, "error": f"找不到可执行文件：{binary}"}

    output, error = run_version(binary, list(parsed.path_prepend))
    result: dict = {
        "ok": error is None,
        "binary": binary,
        "path_prepend": list(parsed.path_prepend),
        "env_names": list(parsed.env_names),
        "version_output": output or "",
    }
    if error is not None:
        result["error"] = error
    return result


def save_locate_answer(slug: str, answer: str) -> dict:
    """保存 locate 回答。

    Windows 上 npm 装的是 ``.cmd`` 垫片，而 keeper 的派发本来就走
    ``shutil.which`` + 垫片，所以这里允许保存垫片（``allow_shim=True``）。
    """
    if not is_cli_slug(slug):
        raise KeyError(slug)
    parsed = parse_locate_answer(answer)
    store = _store()
    store.set_override(
        slug,
        binary=parsed.command,
        path_prepend=list(parsed.path_prepend),
        env={name: "" for name in parsed.env_names},
        allow_shim=True,
    )
    invalidate(slug)
    return store.get_override(slug) or {}


__all__ = [
    "CLI_SLUGS",
    "Detection",
    "available_agents_payload",
    "detect_all",
    "detect_one",
    "detected_binary",
    "display_name",
    "install_command",
    "invalidate",
    "is_cli_slug",
    "launch_env",
    "locate_prompt",
    "run_version",
    "save_locate_answer",
    "test_locate",
]
