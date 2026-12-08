# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""设置页子 agent：真实检测、安装提示、locate 与参数配置。

前端 ``SubAgentSettings.tsx`` 的 ``SubAgentEntry`` 形状来自 keeper 的
``/api/v2/settings/sub-agents``。keeper 这一批把「未安装」卡片做成真的：
在 PATH（或 locate 覆盖）里找外部 CLI、跑 ``--version``、给出安装命令，
并提供 locate 的提示词与测试。登录 / 登出 / 安装 / 凭据动作仍由空桩模块
回 501，前端在当前载荷下也不会显示这些按钮。

存储位置与 CLI 一致：``keeper_home() / "sub_agent_config.json"``。
"""

from __future__ import annotations

import asyncio

from fastapi import FastAPI, HTTPException, Request

from keeper.locate_answer import LocateAnswerError
from keeper.model_probes import (
    clear_model_caches,
    get_claude_models_cached,
    get_codex_models_cached,
)
from keeper.projects import keeper_home
from keeper.sub_agent_config import (
    SubAgentConfigError,
    SubAgentConfigStore,
    resolve_params,
)
from keeper.web.sub_agent_setup import (
    detect_all,
    detected_binary,
    display_name,
    install_command,
    is_cli_slug,
    launch_env,
    locate_prompt,
    save_locate_answer,
    test_locate,
)
from keeper.workers import DEFAULT_WORKER_SPECS


def _store() -> SubAgentConfigStore:
    """每次请求新建 store，避免长期缓存看不到 CLI 侧刚写入的配置。"""
    return SubAgentConfigStore(str(keeper_home() / "sub_agent_config.json"))


def _param_schema(store: SubAgentConfigStore, slug: str) -> dict[str, dict]:
    """把 ``SCHEMA`` 转成前端 ``ParamSchemaEntry`` 的形状。

    ``schema_for`` 已经给 claude-code 的静态模型兜底表带上显示名；实时探测
    会在这之上覆盖 ``allowed`` / ``labels``。
    """
    return store.schema_for(slug)


def sub_agents_payload(*, refresh: bool = False) -> list[dict]:
    """按前端 ``SubAgentEntry`` 返回 keeper 的外部 CLI worker。

    内置 loop 不在这个列表里：它不是可安装 / 可登录的外部 agent，设置页
    只管理外面的 CLI。外部 CLI 的安装状态是真实的：``detect_all`` 会解析
    可执行文件并跑 ``--version``；登录 / 登出这一批还没接，已安装的卡片用
    ``credential_state="unknown"`` 如实显示「请在 CLI 中确认登录状态」。
    """
    store = _store()
    detections = detect_all(refresh=refresh)
    payload: list[dict] = []
    for spec in DEFAULT_WORKER_SPECS:
        if spec.kind == "built-in":
            continue

        detection = detections[spec.slug]
        payload.append(
            {
                "slug": spec.slug,
                "name": spec.name,
                "installed": detection.installed,
                "binary_path": detection.binary_path,
                "version": detection.version,
                "ready": detection.installed,
                "dependencies_met": True,
                "missing_dependencies": [],
                "credentials_configured": False,
                "missing_credentials": [],
                "supports_login": False,
                "supports_logout": False,
                "update_needed": False,
                "min_version": None,
                "supports_update": False,
                "override_path": detection.override_path,
                "override_missing": detection.override_missing,
                "auth_expired": False,
                # 登录态还没探测：已安装的卡片明确显示「请在 CLI 中确认」。
                "credential_state": "unknown" if detection.installed else None,
                "emits_tool_activity": True,
                "setup_actions": [
                    {
                        "action": "install_agent",
                        "label": f"安装 {display_name(spec.slug)}",
                        "command": install_command(spec.slug),
                        "blocking": False,
                    }
                ],
                "install": {
                    # keeper 不代跑 npm；卡片只显示命令，用户自己装。
                    "supported": False,
                    "state": (
                        "installed" if detection.installed else "not_installed"
                    ),
                    "platforms": [],
                },
                "config": resolve_params(spec.slug, store),
                "param_schema": _param_schema(store, spec.slug),
            }
        )
    return payload


# 前端 PUT body 用 snake_case；SCHEMA 的参数名是 kebab-case。
_PARAM_ALIASES = {
    "model": "model",
    "effort": "effort",
    "permission_mode": "permission-mode",
    "permission-mode": "permission-mode",
    "approval_mode": "approval-mode",
    "approval-mode": "approval-mode",
}


def _normalized_params(body: dict) -> dict:
    if not isinstance(body, dict):
        raise SubAgentConfigError("params must be an object")
    return {_PARAM_ALIASES.get(str(k), str(k)): v for k, v in body.items()}


def register_worker_settings(app: FastAPI) -> None:
    """挂载设置页子 agent 配置的刷新与写入路由。"""

    # 不注册 GET /api/v2/settings/sub-agents：app.py 已有该路由。
    @app.post("/api/v2/settings/sub-agents/refresh")
    async def refresh_sub_agents():
        clear_model_caches()
        return await asyncio.to_thread(sub_agents_payload, refresh=True)

    def _require_cli(slug: str) -> None:
        if not is_cli_slug(slug):
            raise HTTPException(
                status_code=404, detail=f"unknown sub-agent: {slug}"
            )

    @app.get("/api/v2/settings/sub-agents/{slug}/locate-prompt")
    async def sub_agent_locate_prompt(slug: str):
        """locate 卡片复制的提示词：让对应 agent 报告自己的可执行文件路径。"""
        _require_cli(slug)
        return {"slug": slug, "prompt": locate_prompt(slug)}

    @app.post("/api/v2/settings/sub-agents/{slug}/locate/test")
    async def sub_agent_locate_test(slug: str, request: Request):
        """测试用户粘贴的回答：解析路径并真跑一次 ``--version``。"""
        _require_cli(slug)
        body = await request.json()
        answer = body.get("answer") if isinstance(body, dict) else None
        if not isinstance(answer, str) or not answer.strip():
            raise HTTPException(status_code=400, detail="answer must be non-empty")
        return await asyncio.to_thread(test_locate, slug, answer)

    @app.put("/api/v2/settings/sub-agents/{slug}/config")
    async def save_sub_agent_config(slug: str, request: Request):
        body = await request.json()
        try:
            params = _normalized_params(body)
        except SubAgentConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        store = _store()
        extra_allowed = None
        model = str(params.get("model") or "").strip()
        if model:
            binary = await asyncio.to_thread(detected_binary, slug)
            if binary:
                env = await asyncio.to_thread(launch_env, slug)
                if slug == "codex":
                    # Codex gates model ids per account+client: a free-text
                    # value the gate rejects saves fine and then 400s on
                    # every dispatch. Fail at save time with the valid ids.
                    live = await get_codex_models_cached(binary, env=env)
                    if live is not None and model not in live:
                        raise HTTPException(status_code=400, detail=(
                            f"invalid value for codex.model: '{model}'. "
                            f"This account's codex CLI accepts: {live}"))
                elif slug == "claude-code":
                    # The account's live list widens the static whitelist, so
                    # a new generation saves before keeper learns its ids.
                    live = await get_claude_models_cached(binary, env=env)
                    if live:
                        extra_allowed = {
                            "model": [m["value"] for m in live],
                        }
        try:
            store.set(slug, params, extra_allowed=extra_allowed)
        except SubAgentConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "saved"}

    @app.put("/api/v2/settings/sub-agents/{slug}/locate")
    async def save_sub_agent_location(slug: str, request: Request):
        """保存 locate 位置。

        前端 ``NotDetectedRow`` 发的是 ``{"answer": <测试过的文本>}``；
        ``keeper agent set-override`` 走同一套解析。旧的显式
        ``{binary, path_prepend, env}`` 形状保留，方便既有调用方。
        """
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")

        answer = body.get("answer")
        if isinstance(answer, str):
            if not answer.strip():
                raise HTTPException(
                    status_code=400, detail="answer must be non-empty"
                )
            _require_cli(slug)
            try:
                override = await asyncio.to_thread(
                    save_locate_answer, slug, answer
                )
            except LocateAnswerError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except SubAgentConfigError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"status": "saved", "override": override}

        binary = body.get("binary")
        path_prepend = body.get("path_prepend")
        env = body.get("env")
        if not isinstance(binary, str):
            raise HTTPException(
                status_code=400, detail="binary must be a string"
            )
        if path_prepend is not None and not isinstance(path_prepend, list):
            raise HTTPException(
                status_code=400, detail="path_prepend must be a list"
            )
        if env is not None and not isinstance(env, dict):
            raise HTTPException(status_code=400, detail="env must be an object")
        try:
            _store().set_override(
                slug,
                binary=binary,
                path_prepend=path_prepend,
                env=env,
            )
        except SubAgentConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "saved"}

    @app.delete("/api/v2/settings/sub-agents/{slug}/locate")
    async def clear_sub_agent_location(slug: str):
        _store().clear_override(slug)
        return {"status": "cleared"}