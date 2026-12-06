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
from keeper.workers import DEFAULT_WORKER_SPECS

CACHE_TTL_SECONDS = 60.0
PROBE_TIMEOUT_SECONDS = 15.0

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


def invalidate(slug: str | None = None) -> None:
    with _cache_lock:
        if slug is None:
            _cache.clear()
        else:
            _cache.pop(slug, None)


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
