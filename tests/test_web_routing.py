"""项目路由规则：Web 设置落盘，并以动态 section 进入管理者上下文。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from keeper.projects import load_registry, register_project, set_project
from keeper.prompts import context_sections
from keeper.web.app import create_app


def _client() -> TestClient:
    return TestClient(create_app())


def test_routing_rules_round_trip_and_reach_context(tmp_path):
    client = _client()
    project = register_project(tmp_path, project_id="demo")

    response = client.put(
        f"/api/v2/projects/{project.id}",
        json={"sub_agent_deployment_instructions": "  编码交给 Claude Code  "},
    )
    assert response.status_code == 200
    assert response.json()["sub_agent_deployment_instructions"] == (
        "编码交给 Claude Code"
    )
    assert load_registry().projects["demo"].sub_agent_deployment_instructions == (
        "编码交给 Claude Code"
    )

    sections = context_sections(tmp_path)
    assert "routing" in sections
    assert "编码交给 Claude Code" in sections["routing"]
    assert "路由规则" in sections["routing"]


def test_routing_rules_are_reread_on_every_call(tmp_path):
    register_project(tmp_path, project_id="demo")
    assert "routing" not in context_sections(tmp_path)

    set_project("demo", sub_agent_deployment_instructions="先读 docs/")
    assert "先读 docs/" in context_sections(tmp_path)["routing"]

    set_project("demo", sub_agent_deployment_instructions="")
    assert "routing" not in context_sections(tmp_path)


def test_routing_rules_must_be_a_string(tmp_path):
    client = _client()
    project = register_project(tmp_path, project_id="demo")
    response = client.put(
        f"/api/v2/projects/{project.id}",
        json={"sub_agent_deployment_instructions": 42},
    )
    assert response.status_code == 400
