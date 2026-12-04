"""Màn hình sơ đồ đội agent (#74): dữ liệu đọc thẳng từ agents/<dept>/agent.yaml."""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from opsagent.api.agents_view import load_agent_team
from opsagent.api.app import create_app

from .test_hr_api import DemoWorkflow

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "data/hr"


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, FIXTURES, workflow_factory=DemoWorkflow, schedule_factory=lambda _dir: None)
    with TestClient(app) as test_client:
        yield test_client


def login(client, code="giamdoc"):
    assert client.post("/api/login", json={"code": code}).status_code == 200


def test_page_is_served_and_never_uses_innerhtml(client):
    page = client.get("/agents")
    assert page.status_code == 200 and "Đội agent" in page.text and "innerHTML" not in page.text


def test_login_is_required(client):
    assert client.get("/api/agents").status_code == 401


def test_staff_cannot_read_agent_config(client):
    login(client, "nhanvien-012")
    assert client.get("/api/agents").status_code == 403


def test_team_matches_agents_folder(client):
    login(client)
    team = client.get("/api/agents").json()["agents"]
    folders = sorted(p.parent.name for p in (ROOT / "agents").glob("*/agent.yaml"))
    assert sorted(a["config_path"].split("/")[1] for a in team) == folders
    assert team[0]["department"] == "orchestrator"
    for agent in team:
        config = yaml.safe_load((ROOT / agent["config_path"]).read_text(encoding="utf-8"))
        tools = [t if isinstance(t, str) else t["name"] for t in config.get("tools") or []]
        assert agent["tools"] == tools


def test_status_ready_incomplete_and_error(tmp_path):
    (tmp_path / "hr").mkdir()
    (tmp_path / "hr" / "agent.yaml").write_text(
        "name: hr\ndepartment: hr\ndescription: Đơn nghỉ phép\nprompt_file: prompt.md\n"
        "actions:\n  - name: review_leave\ntools: [hr_mcp.get_leave_balance]\napproval_tools: [hr_mcp.update_leave]\n",
        encoding="utf-8",
    )
    (tmp_path / "hr" / "prompt.md").write_text("Always reply to the user in Vietnamese.", encoding="utf-8")
    (tmp_path / "ops").mkdir()
    (tmp_path / "ops" / "agent.yaml").write_text("name: ops\ndepartment: ops\ndescription: TODO\ntools: []\n", "utf-8")
    (tmp_path / "cs").mkdir()
    (tmp_path / "cs" / "agent.yaml").write_text("name: [cs\n", encoding="utf-8")

    team = {a["department"]: a for a in load_agent_team(tmp_path)}
    assert team["hr"]["status"] == "ready" and team["hr"]["approval_tools"] == ["hr_mcp.update_leave"]
    assert team["hr"]["actions"] == ["review_leave"] and team["hr"]["department_name"] == "Nhân sự"
    assert team["ops"]["status"] == "incomplete" and team["ops"]["description"] == ""
    assert team["cs"]["status"] == "error" and team["cs"]["tools"] == [] and team["cs"]["config_path"]
    assert str(tmp_path) not in team["cs"]["error"]


def test_bad_values_do_not_pass_as_ready(tmp_path):
    (tmp_path / "hr").mkdir()
    (tmp_path / "hr" / "agent.yaml").write_text(
        "department: hr\ndescription: 'TODO - fill in'\ntools: hr_mcp.get_leave_balance\nprompt_file: ../README.md\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    agent = load_agent_team(tmp_path)[0]
    assert agent["tools"] == ["hr_mcp.get_leave_balance"]
    assert agent["description"] == ""
    assert agent["prompt_exists"] is False and agent["status"] == "incomplete"
