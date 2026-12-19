"""UC-05 qua Workspace với dữ liệu seed và ba MCP server thật."""

from email import policy
from email.parser import BytesParser
from zipfile import ZipFile

from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from scripts.seed import seed


def test_sales_workspace_approval_and_draft(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_LIVE_LLM", "0")
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    db = tmp_path / "db"
    seed(output=db)
    app = create_app(
        data_dir=tmp_path / "hr", db_dir=db, schedule_dir=db, trace_dir=tmp_path / "traces", enable_scheduler=False
    )
    endpoint = "/api/sales/uc05"
    body = {"customer_id": "cust_001", "items": [{"sku": "CF-01", "quantity": 2}], "discount": 15}

    def login(client, code):
        result = client.post("/api/login", json={"code": code})
        assert result.status_code == 200
        return {"X-CSRF-Token": result.json()["csrf_token"]}

    with TestClient(app) as caller, TestClient(app) as manager:
        login(caller, "nhanvien-012")
        assert caller.get(endpoint + "/customers", params={"query": "cust_001"}).status_code == 403
        headers = login(caller, "banhang")
        assert caller.get("/sales").status_code == 200
        assert caller.post(endpoint + "/quotes", json=body).status_code == 403
        preview = caller.post(endpoint + "/preview", json=body, headers=headers)
        assert preview.status_code == 200, preview.text
        assert preview.json()["total"] == 408000
        assert preview.json()["requires_approval"]
        pending = caller.post(endpoint + "/quotes", json=body, headers=headers).json()
        assert pending["status"] == "waiting_approval"
        assert not list((db / "quotes").glob("*.docx"))
        approval = "/api/assistant/approvals/" + pending["approval_id"] + "/decision"
        assert caller.post(approval, json={"decision": "approved"}, headers=headers).status_code == 403
        manager_header = login(manager, "truongbanhang")
        decision = manager.post(approval, json={"decision": "approved"}, headers=manager_header)
        assert decision.status_code == 200, decision.text
        finished = caller.post(endpoint + "/quotes", json=body, headers=headers).json()
        assert finished["status"] == "saved"
        assert finished["draft"]["status"] == "draft"
        file = endpoint + "/quotes/" + finished["quote_id"]
        assert caller.get(file).status_code == 200
        assert manager.get(file).status_code == 404
        draft = caller.get(file, params={"draft": "true"})
        assert draft.status_code == 200
        message = BytesParser(policy=policy.default).parsebytes(draft.content)
        assert message["X-Unsent"] == "1"
        assert [part.get_filename() for part in message.iter_attachments()] == [finished["filename"]]
        with ZipFile(db / "quotes" / finished["filename"]) as archive:
            content = archive.read("word/document.xml").decode()
            assert "408,000 VND" in content
        assert len(list((db / "quotes").glob("*.docx"))) == 1
        new = {"name": "Đại lý Nguồn Ghi", "phone": "0900000777", "email": "", "confirm": True}
        assert caller.post(endpoint + "/customers", json=new, headers=headers).json()["status"] == "created"
        deal = {"customer_id": "cust_001", "stage": "proposal", "note": "Đã gửi báo giá"}
        assert caller.post(endpoint + "/deal", json=deal, headers=headers).status_code == 200

    import json

    rows = [
        json.loads(line)
        for path in (tmp_path / "audit").glob("*.jsonl")
        for line in path.read_text("utf8").splitlines()
    ]
    tools = {"crm_mcp.create_customer", "crm_mcp.update_deal", "sheets_mcp.save_quote", "mail_mcp.create_draft"}
    sales = [row for row in rows if row["tool"] in tools]
    assert {row["tool"] for row in sales} == tools
    assert {row.get("via") for row in sales} == {"manual"}


def test_orchestrator_sales_preview_never_saves(tmp_path):
    import json

    from opsagent.api.demo_agent import DemoOpsAgent
    from opsagent.core.llm import FakeLLMClient
    from opsagent.core.schemas import Identity
    from opsagent.core.trace import Tracer

    db = tmp_path / "db"
    seed(output=db)
    request = {
        "intent": "preview_quote",
        "departments": ["sales"],
        "subtasks": [
            {
                "id": "t1",
                "department": "sales",
                "action": "preview_quote",
                "inputs": {"customer_id": "cust_001", "items": [{"sku": "CF-01", "quantity": 2}], "discount": 15},
            }
        ],
        "route": "single",
    }
    sales = Identity(
        user_id="emp_018", role="staff", department="sales", branch="q3", channel="web", channel_user_id="test"
    )
    agent = DemoOpsAgent(
        llm=FakeLLMClient(responses=[json.dumps(request)]), db_dir=db, audit_path=tmp_path / "audit.jsonl"
    )
    try:
        result = agent.run(
            "Xem trước giá 2 CF-01 cho cust_001, chiết khấu 15%",
            identity=sales,
            run_id="run_uc05_preview",
            tracer=Tracer("run_uc05_preview", root=tmp_path / "traces"),
            inputs={},
        )
        assert result["route"] == "single"
        assert result["results"]["t1"]["output"]["total"] == 408000
        assert not (db / "quotes").exists()
    finally:
        agent.close()
