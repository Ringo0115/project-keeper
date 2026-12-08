# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Live model probes: protocol, failure semantics, and TTL cache."""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from keeper import model_probes


class FakeWriter:
    def __init__(self) -> None:
        self.lines: list[dict] = []

    def write(self, data: bytes) -> None:
        for raw in data.decode("utf-8").splitlines():
            if raw.strip():
                self.lines.append(json.loads(raw))

    async def drain(self) -> None:
        return None


def _feed(reader: asyncio.StreamReader, *objs: dict) -> None:
    for obj in objs:
        reader.feed_data((json.dumps(obj) + "\n").encode("utf-8"))


CLAUDE_INIT = {
    "type": "control_response",
    "response": {
        "subtype": "success",
        "request_id": "keeper-models",
        "response": {
            "models": [
                {"value": "default", "displayName": "Default (recommended)"},
                {"value": "opus", "displayName": "Opus",
                 "description": "Opus 5.5 · Best for complex work"},
                {"value": "sonnet", "displayName": "Sonnet 5"},
                {"value": "opus", "displayName": "duplicate"},
                {"value": "", "displayName": "empty"},
                {"displayName": "no value"},
                "not a dict",
            ],
        },
    },
}

CODEX_INIT = {"jsonrpc": "2.0", "id": 1,
              "result": {"userAgent": "codex/0.153.4"}}
CODEX_MODELS = {
    "jsonrpc": "2.0", "id": 2,
    "result": {"data": [{"id": "gpt-5.6-sol"},
                        {"id": "openai/gpt-6.2-sol"},
                        {"no_id": True}],
               "nextCursor": None},
}


class TestClaudeProtocol:
    def test_reads_values_labels_and_skips_default_duplicates(self):
        async def run():
            reader = asyncio.StreamReader()
            writer = FakeWriter()
            _feed(reader, {"type": "system", "subtype": "hook"}, CLAUDE_INIT)
            return writer, await model_probes.read_claude_models(
                reader, writer, timeout=2)

        writer, models = asyncio.run(run())
        assert writer.lines[0]["request"]["subtype"] == "initialize"
        assert [m["value"] for m in models] == ["opus", "sonnet"]
        # displayName is kept; the description fills in a missing version.
        assert models[0]["label"] == "Opus 5.5"
        assert models[1]["label"] == "Sonnet 5"

    def test_duplicate_display_names_get_the_value_appended(self):
        async def run():
            reader = asyncio.StreamReader()
            _feed(reader, {"type": "control_response", "response": {
                "subtype": "success", "response": {"models": [
                    {"value": "opus", "displayName": "deepseek"},
                    {"value": "sonnet", "displayName": "deepseek"},
                ]}}})
            return await model_probes.read_claude_models(
                reader, FakeWriter(), timeout=2)

        models = asyncio.run(run())
        assert [m["label"] for m in models] == [
            "deepseek · opus", "deepseek · sonnet"]

    def test_error_response_raises(self):
        async def run():
            reader = asyncio.StreamReader()
            _feed(reader, {"type": "control_response", "response": {
                "subtype": "error", "request_id": "keeper-models",
                "error": "boom"}})
            return await model_probes.read_claude_models(
                reader, FakeWriter(), timeout=2)

        with pytest.raises(RuntimeError):
            asyncio.run(run())

    def test_eof_raises(self):
        async def run():
            reader = asyncio.StreamReader()
            reader.feed_eof()
            return await model_probes.read_claude_models(
                reader, FakeWriter(), timeout=2)

        with pytest.raises(RuntimeError):
            asyncio.run(run())

    def test_missing_models_list_raises(self):
        async def run():
            reader = asyncio.StreamReader()
            _feed(reader, {"type": "control_response", "response": {
                "subtype": "success", "response": {}}})
            return await model_probes.read_claude_models(
                reader, FakeWriter(), timeout=2)

        with pytest.raises(RuntimeError):
            asyncio.run(run())

    def test_timeout_raises(self):
        async def run():
            reader = asyncio.StreamReader()
            return await model_probes.read_claude_models(
                reader, FakeWriter(), timeout=0.05)

        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(run())


class TestCodexProtocol:
    def test_handshake_returns_ids_and_sends_the_pinned_methods(self):
        async def run():
            reader = asyncio.StreamReader()
            writer = FakeWriter()
            _feed(reader, CODEX_INIT,
                  {"jsonrpc": "2.0", "method": "thread/started", "params": {}},
                  CODEX_MODELS)
            return writer, await model_probes.read_codex_models(
                reader, writer, timeout=2)

        writer, ids = asyncio.run(run())
        assert ids == ["gpt-5.6-sol", "openai/gpt-6.2-sol"]
        assert [m.get("method") for m in writer.lines] == [
            "initialize", "initialized", "model/list"]
        assert writer.lines[2]["params"] == {"includeHidden": False}

    def test_error_response_raises(self):
        async def run():
            reader = asyncio.StreamReader()
            _feed(reader, CODEX_INIT, {"jsonrpc": "2.0", "id": 2,
                                       "error": {"code": -1, "message": "no"}})
            return await model_probes.read_codex_models(
                reader, FakeWriter(), timeout=2)

        with pytest.raises(RuntimeError):
            asyncio.run(run())

    def test_malformed_result_raises(self):
        async def run():
            reader = asyncio.StreamReader()
            _feed(reader, CODEX_INIT,
                  {"jsonrpc": "2.0", "id": 2, "result": {"unexpected": True}})
            return await model_probes.read_codex_models(
                reader, FakeWriter(), timeout=2)

        with pytest.raises(RuntimeError):
            asyncio.run(run())

    def test_eof_raises(self):
        async def run():
            reader = asyncio.StreamReader()
            reader.feed_eof()
            return await model_probes.read_codex_models(
                reader, FakeWriter(), timeout=2)

        with pytest.raises(RuntimeError):
            asyncio.run(run())


@pytest.fixture(autouse=True)
def _clear_cache():
    model_probes.clear_model_caches()
    yield
    model_probes.clear_model_caches()


def test_success_is_cached(monkeypatch):
    calls = []

    async def fake(binary, *, env=None, timeout=0):
        calls.append(binary)
        return [{"value": "opus", "label": "Opus"}]

    monkeypatch.setattr(model_probes, "fetch_claude_models", fake)

    async def run():
        first = await model_probes.get_claude_models_cached("claude-a")
        second = await model_probes.get_claude_models_cached("claude-a")
        return first, second

    first, second = asyncio.run(run())
    assert first == second == [{"value": "opus", "label": "Opus"}]
    assert calls == ["claude-a"]


def test_failure_is_negative_cached_then_retried(monkeypatch):
    calls = []

    async def fake(binary, *, env=None, timeout=0):
        calls.append(binary)
        return None

    clock = [1000.0]
    monkeypatch.setattr(model_probes, "fetch_codex_models", fake)
    monkeypatch.setattr(model_probes.time, "monotonic", lambda: clock[0])

    async def run():
        assert await model_probes.get_codex_models_cached(
            "codex", failure_ttl=60) is None
        assert await model_probes.get_codex_models_cached(
            "codex", failure_ttl=60) is None
        clock[0] += 61
        assert await model_probes.get_codex_models_cached(
            "codex", failure_ttl=60) is None

    asyncio.run(run())
    assert len(calls) == 2


def test_success_is_refetched_after_ttl(monkeypatch):
    calls = []

    async def fake(binary, *, env=None, timeout=0):
        calls.append(binary)
        return ["gpt-5.6-sol"]

    clock = [1000.0]
    monkeypatch.setattr(model_probes, "fetch_codex_models", fake)
    monkeypatch.setattr(model_probes.time, "monotonic", lambda: clock[0])

    async def run():
        await model_probes.get_codex_models_cached("codex", ttl=600)
        clock[0] += 601
        await model_probes.get_codex_models_cached("codex", ttl=600)

    asyncio.run(run())
    assert len(calls) == 2


def test_cache_is_keyed_by_binary(monkeypatch):
    calls = []

    async def fake(binary, *, env=None, timeout=0):
        calls.append(binary)
        return [binary]

    monkeypatch.setattr(model_probes, "fetch_codex_models", fake)

    async def run():
        assert await model_probes.get_codex_models_cached("codex-a") == ["codex-a"]
        assert await model_probes.get_codex_models_cached("codex-b") == ["codex-b"]

    asyncio.run(run())
    assert calls == ["codex-a", "codex-b"]


def test_clear_forces_refetch(monkeypatch):
    calls = []

    async def fake(binary, *, env=None, timeout=0):
        calls.append(binary)
        return [{"value": "opus", "label": "Opus"}]

    monkeypatch.setattr(model_probes, "fetch_claude_models", fake)

    async def run():
        await model_probes.get_claude_models_cached("claude-a")
        model_probes.clear_model_caches()
        await model_probes.get_claude_models_cached("claude-a")

    asyncio.run(run())
    assert len(calls) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="posix fake shell script")
def test_spawn_layer_failure_returns_none(tmp_path):
    script = tmp_path / "claude"
    script.write_text("#!/bin/sh\nexit 1\n")
    script.chmod(0o755)
    assert asyncio.run(model_probes.fetch_claude_models(
        str(script), timeout=2)) is None
