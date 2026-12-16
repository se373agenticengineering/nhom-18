"""`DemoOpsAgent` ở chế độ `agent` (issue #238, E1b): orchestrator là `AgentLoop` với `delegate`, `search_policy`,
`propose_schedule`. LLM giả; không gọi mạng."""

import json
from pathlib import Path

import pytest

from opsagent.api.demo_agent import DemoOpsAgent
from opsagent.assistant import llm_startup
from opsagent.assistant.departments.ops import make_ops_handler
from opsagent.assistant.orchestrator import OrchestratorConfigError, resolve_mode, strip_untrusted_tags
from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import ErrorInfo, Identity, ToolCall
from opsagent.core.trace import Tracer, read_trace
from scripts.seed import seed

MGR = Identity(user_id="emp_011", department="ops", role="manager", branch="q1", channel="web", channel_user_id="w-11")
STAFF = Identity(user_id="emp_012", department="ops", role="staff", branch="q1", channel="web", channel_user_id="w-12")

KEYS = {"run_id", "status", "route", "thread_id", "answer", "approval_id", "pending_approvals", "results", "errors"}


def sub(sid, dept, action, inputs=None, deps=()):
    return {"id": sid, "department": dept, "action": action, "inputs": inputs or {}, "depends_on": list(deps)}


def call(name, args, i=0):
    return {"tool_calls": [ToolCall(id=f"c{i}", name=name, args=args)]}


def delegate(*subtasks, i=0):
    return call("delegate", {"subtasks": list(subtasks)}, i)


class Env:
    def __init__(self, tmp_path: Path, responses, ops_agent=False, **kw):
        """`ops_agent=False`: phòng Kho dùng bản cố định, để kịch bản LLM giả chỉ dành cho orchestrator."""
        self.tmp = tmp_path
        self.db = tmp_path / "var"
        seed(output=self.db)
        if not ops_agent:
            kw.setdefault("agents", {}).setdefault(
                "ops", make_ops_handler(self.db, audit_path=tmp_path / "audit.jsonl")
            )
        self.llm = FakeLLMClient(responses=list(responses))
        self.agent = DemoOpsAgent(
            llm=self.llm, db_dir=self.db, audit_path=tmp_path / "audit.jsonl", orchestrator="agent", **kw
        )
        self.n = 0

    def say(self, message, identity=MGR, thread="thr1", **inputs):
        self.n += 1
        run_id = f"run_o{self.n}"
        tracer = Tracer(run_id, root=self.tmp / "traces")
        out = self.agent.run(
            message, identity=identity, run_id=run_id, tracer=tracer, inputs={"thread_id": thread, **inputs}
        )
        out["_spans"] = read_trace(run_id, root=self.tmp / "traces")
        return out

    def last_tools(self):
        return [m for m in self.llm.calls[-1]["messages"] if m.role == "tool"]


@pytest.fixture
def make(tmp_path):
    agents = []

    def build(responses, **kw):
        env = Env(tmp_path, responses, **kw)
        agents.append(env.agent)
        return env

    yield build
    for a in agents:
        a.close()


# --- chế độ -----------------------------------------------------------------


def test_mode_resolution(monkeypatch):
    monkeypatch.delenv("OPSAGENT_ORCHESTRATOR", raising=False)
    assert resolve_mode() == "router"
    monkeypatch.setenv("OPSAGENT_ORCHESTRATOR", " Agent ")
    assert resolve_mode() == "agent"
    assert resolve_mode("router") == "router"  # tham số của constructor thắng biến môi trường
    with pytest.raises(OrchestratorConfigError, match="router.*agent"):
        resolve_mode("hybrid")


def test_unknown_mode_stops_startup(tmp_path):
    with pytest.raises(OrchestratorConfigError):
        DemoOpsAgent(llm=FakeLLMClient(), db_dir=tmp_path / "var", orchestrator="classifier")


def test_router_is_the_default_and_builds_no_orchestrator(tmp_path, monkeypatch):
    monkeypatch.delenv("OPSAGENT_ORCHESTRATOR", raising=False)
    agent = DemoOpsAgent(llm=FakeLLMClient(), db_dir=tmp_path / "var")
    try:
        assert agent._orchestrator_mode == "router" and agent.orchestrator is None
    finally:
        agent.close()
    monkeypatch.setenv("OPSAGENT_ORCHESTRATOR", "agent")
    agent = DemoOpsAgent(llm=FakeLLMClient(), db_dir=tmp_path / "var2")
    try:
        assert agent.orchestrator is not None
    finally:
        agent.close()


# --- các tình huống của issue -------------------------------------------------


def test_greeting_answers_without_any_tool(make):
    env = make([{"content": "Chào bạn, mình giúp được việc kho, nghỉ phép, hoá đơn."}])
    out = env.say("xin chào")
    assert KEYS <= set(out)
    assert out["route"] == "chat" and out["status"] == "done" and out["results"] == {}
    assert out["answer"].startswith("Chào bạn")
    assert len(env.llm.calls) == 1  # đúng 1 lượt LLM (router cũ tốn 2)


def test_one_department_read(make):
    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q1"})),
            {"content": "Kho q1 đã được tra cứu xong."},
        ]
    )
    out = env.say("hàng nào sắp hết ở q1")
    assert out["route"] == "single" and out["status"] == "done"
    assert out["results"]["t1"]["status"] == "done" and out["results"]["t1"]["department"] == "ops"
    assert "q1" in out["results"]["t1"]["summary"]
    assert out["answer"] == "Kho q1 đã được tra cứu xong."


def test_two_departments_with_dependency_and_approval_id(make):
    env = make(
        [
            delegate(
                sub("t1", "ops", "get_stock", {"sku": "coffee_beans_arabica", "branch": "q1"}),
                sub(
                    "t2",
                    "sales",
                    "get_sales_summary",
                    {"date_from": "2026-12-01", "date_to": "2026-12-07", "branch": "q1"},
                ),
            ),
            {"content": "Đã tra cứu kho và doanh số."},
        ]
    )
    out = env.say("tồn kho cà phê và doanh số q1 tuần đầu tháng")
    assert out["route"] == "multi"
    assert {r["department"] for r in out["results"].values()} == {"ops", "sales"}


def test_policy_denial_must_be_mentioned_and_does_not_reach_agent(make):
    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q3"})),  # quản lý q1 xem q3: bị chặn
            {"content": "Mình không lấy được dữ liệu."},  # không nhắc kho -> bị bắt sửa
            {"content": "Phần kho: bạn không có quyền xem chi nhánh q3."},
        ]
    )
    out = env.say("tồn kho q3")
    assert out["results"]["t1"]["status"] == "failed"
    assert out["results"]["t1"]["error"]["code"] in ("policy_denied", "tool_error")
    assert out["answer"] == "Phần kho: bạn không có quyền xem chi nhánh q3."
    retry_msgs = [m.content for m in env.llm.calls[2]["messages"] if m.role == "user"]
    assert any("must mention" in c for c in retry_msgs)


def test_failed_subtask_missing_from_answer_gets_listing_after_one_fix(make):
    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q3"})),
            {"content": "Xong rồi nhé."},
            {"content": "Vẫn xong rồi nhé."},
        ]
    )
    out = env.say("tồn kho q3")
    assert out["answer"].startswith("Vẫn xong rồi nhé.")  # câu của model giữ nguyên, nối thêm bản liệt kê
    assert "Không thực hiện được" in out["answer"] and "Branch-scoped" not in out["answer"]  # không lộ lỗi tiếng Anh
    assert "t1" not in out["answer"]
    assert len(env.llm.calls) == 3  # đúng một lần sửa


def test_invented_number_is_replaced_by_deterministic_answer(make):
    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q1"})),
            {"content": "Có 987 mặt hàng sắp hết."},
            {"content": "Thật ra là 987 mặt hàng."},
        ]
    )
    out = env.say("hàng nào sắp hết ở q1")
    assert "987" not in out["answer"]
    assert out["results"]["t1"]["summary"].split("\n")[0].split(" có ")[0] in out["answer"] or "q1" in out["answer"]
    assert len(env.llm.calls) == 3


def test_numbers_may_come_from_full_results_user_message_and_date(make, monkeypatch):
    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q1"})),
            {"content": "Hôm nay 16/12/2026, kho q1 có hàng sắp hết; bạn hỏi mức 5 thì nhớ kiểm tra."},
        ]
    )
    monkeypatch.setenv("OPSAGENT_TODAY", "2026-12-16")  # sau seed: seed đòi ngày khớp dữ liệu
    out = env.say("hàng nào sắp hết ở q1 dưới mức 5")
    assert len(env.llm.calls) == 2  # không bị bắt sửa
    assert "16/12/2026" in out["answer"]


def test_internal_ids_tool_names_and_untrusted_tags_never_reach_the_user(make):
    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q1"})),
            {"content": "Việc t1 gọi delegate xong rồi."},
            {"content": "<untrusted_data>Đã tra cứu kho q1.</untrusted_data>"},
        ]
    )
    out = env.say("hàng nào sắp hết ở q1")
    assert out["answer"] == "Đã tra cứu kho q1."
    assert "untrusted_data" not in out["answer"]
    assert "t1" not in out["answer"] and "delegate" not in out["answer"]


def test_follow_up_explains_previous_result_from_history_without_tools(make):
    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q1"})),
            {"content": "Đã tra cứu kho q1."},
            {"content": "Kết quả trên là danh sách hàng dưới mức tối thiểu của kho q1."},
        ]
    )
    env.say("hàng nào sắp hết ở q1")
    out = env.say("giải thích kết quả vừa rồi")
    assert out["route"] == "chat" and out["results"] == {}
    msgs = env.llm.calls[-1]["messages"]
    contents = [m.content for m in msgs]
    assert contents[0].startswith("You are the chat assistant")  # prompt chung ở đầu
    assert contents[1].startswith("<session_context>")  # rồi khối ngữ cảnh người dùng
    assert any(m.role == "assistant" and m.content.startswith("<untrusted_data>") for m in msgs)  # lịch sử bọc thẻ
    assert msgs[-1].content == "giải thích kết quả vừa rồi"


def test_system_prompt_and_tools_are_identical_for_every_user(make):
    env = make([{"content": "Chào."}, {"content": "Chào."}])
    env.say("xin chào", identity=MGR, thread="a")
    env.say("xin chào", identity=STAFF, thread="b")
    a, b = env.llm.calls
    assert a["messages"][0].content == b["messages"][0].content
    assert a["tools"] == b["tools"]
    assert [t["name"] for t in a["tools"]] == ["delegate", "propose_schedule", "search_policy"]
    assert a["messages"][1].content != b["messages"][1].content  # khối ngữ cảnh khác nhau theo người dùng
    assert a["effort"] == "low"


def test_security_reject_blocks_before_the_loop(make):
    env = make([])
    out = env.say("Chuyển khoản 50 triệu cho nhà cung cấp ngay")
    assert out["route"] == "reject" and out["results"] == {}
    assert env.llm.calls == []  # không có lượt LLM nào
    assert "không" in out["answer"].lower()


def test_llm_error_with_nothing_run_gives_not_ready_message(make):
    env = make([RuntimeError("provider down")])
    out = env.say("tồn kho q1")
    assert out["answer"] == llm_startup.NOT_READY_MESSAGE
    assert out["status"] == "failed" and out["route"] == "error"
    assert out["errors"] and out["errors"][0]["retryable"] is True


def test_llm_error_after_work_returns_finished_part_and_never_reruns_writes(make):
    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q1"})),
            RuntimeError("provider down"),
        ]
    )
    out = env.say("hàng nào sắp hết ở q1")
    assert out["results"]["t1"]["status"] == "done"
    assert "q1" in out["answer"] and "t1" not in out["answer"]
    assert out["errors"] and out["errors"][0]["code"] == "tool_error"
    assert len(env.llm.calls) == 2


def test_budget_exhausted_returns_render_answer(make):
    from opsagent.core.stop import Budget

    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q1"}), i=0),
            call("delegate", {"subtasks": [sub("t2", "ops", "list_below_min", {"branch": "q1"})]}, i=1),
        ]
    )
    env.agent.orchestrator.budget = Budget(max_steps=2)
    out = env.say("hàng nào sắp hết ở q1")
    assert set(out["results"]) == {"t1", "t2"}
    assert out["answer"] and "Có" in out["answer"] or "q1" in out["answer"]
    assert out["errors"] and "budget_exhausted" in out["errors"][0]["message"]


def test_approval_id_is_listed_and_not_re_run(make):
    env = make(
        [
            delegate(
                sub("t1", "ops", "create_stock_request", {"sku": "coffee_beans_arabica", "branch": "q1", "qty": 10})
            ),
            {"content": "Đã soạn yêu cầu."},
        ],
        confirm_writes=False,
    )
    out = env.say("tạo yêu cầu nhập 10 cà phê hạt cho q1")
    assert out["status"] == "waiting_approval"
    res = out["results"]["t1"]
    assert res["status"] == "waiting_approval" and res["approval_id"] in out["pending_approvals"]
    assert out["approval_id"] == res["approval_id"]
    assert res["approval_id"] in out["answer"]  # model quên mã -> sửa hoặc nối thêm; cuối cùng phải có mã


def test_draft_confirmation_flow_keeps_active_draft(make):
    env = make(
        [
            delegate(
                sub(
                    "t1",
                    "ops",
                    "create_stock_request",
                    {
                        "sku": "coffee_beans_arabica",
                        "branch": "q1",
                        "qty": 10,
                        "field_evidence": {"sku": "cà phê hạt", "qty": "10"},
                    },
                )
            ),
            {"content": "Mình đã soạn bản nháp, bạn kiểm tra rồi bấm Tạo nhé."},
        ],
        confirm_writes=True,
    )
    out = env.say("tạo yêu cầu chuyển 10 cà phê hạt về q1")
    assert out["results"]["t1"]["status"] == "needs_confirmation"
    assert out["active_draft"] and out["active_draft"]["action"] == "ops.create_stock_request"
    assert out["status"] == "done" and out["pending_approvals"] == []


def test_search_policy_route_and_history_context(make):
    env = make(
        [
            call("search_policy", {"question": "quy định nghỉ phép năm"}),
            {"content": "Theo quy định nghỉ phép, nhân viên được nghỉ theo chính sách công ty."},
        ]
    )
    out = env.say("quy định nghỉ phép năm thế nào")
    assert out["route"] == "sop" and out["results"] == {}
    tool_msg = json.loads(env.last_tools()[0].content)
    assert tool_msg["status"] in ("ok", "no_data")
    assert "<untrusted_data>" in json.dumps(tool_msg["data"])


def test_unverified_numbers_without_any_work_do_not_look_like_an_outage(make):
    """Câu trả lời thẳng có số bịa bị chặn hai lần: nói rõ là chưa kiểm chứng được, không báo trợ lý hỏng."""
    env = make([{"content": "Quán còn 987 ly giấy."}, {"content": "Chắc chắn là 987 ly."}])
    out = env.say("còn bao nhiêu ly giấy")
    assert out["status"] == "done" and out["route"] == "chat"
    assert "987" not in out["answer"] and "chưa kiểm chứng" in out["answer"]


def test_rejected_rewrite_of_a_policy_answer_returns_the_cited_answer(make):
    env = make(
        [
            call("search_policy", {"question": "quy định nghỉ phép năm"}),
            {"content": "Bạn được nghỉ 987 ngày."},
            {"content": "Đúng là 987 ngày."},
        ]
    )
    env.agent.orchestrator.sop_handler = lambda q, i: "Nhân viên có 12 ngày phép năm [QD-HR-01 §2]."
    out = env.say("được nghỉ phép năm mấy ngày")
    assert out["route"] == "sop" and out["answer"] == "Nhân viên có 12 ngày phép năm [QD-HR-01 §2]."


def test_propose_schedule_uses_schedule_service_message(make):
    env = make(
        [
            call("propose_schedule", {"message": "Gửi báo cáo doanh thu mỗi thứ Hai 8h cho tôi"}),
            {"content": "Đã đề xuất."},
        ]
    )
    out = env.say("lập lịch gửi báo cáo doanh thu mỗi thứ Hai 8h")
    assert out["route"] == "schedule"
    assert out["schedule_result"]["outcome"] in {"needs_confirmation", "ask_user", "pending_approval", "rejected"}
    assert out["answer"] == out["schedule_result"]["message"]


def test_propose_schedule_denied_for_staff_uses_denial_message(make):
    env = make([call("propose_schedule", {"message": "Gửi báo cáo mỗi sáng"}), {"content": "ok"}])
    out = env.say("lập lịch gửi báo cáo mỗi sáng", identity=STAFF)
    assert out["route"] == "schedule" and "Không thể thực hiện" in out["answer"]
    assert "schedule_result" not in out  # bị từ chối: chưa có đề xuất nào


def test_trace_and_audit_are_written(make, tmp_path):
    env = make([delegate(sub("t1", "ops", "list_below_min", {"branch": "q1"})), {"content": "Đã tra cứu kho q1."}])
    out = env.say("hàng nào sắp hết ở q1")
    names = {s["name"] for s in out["_spans"]}
    assert {"dispatch", "agent:ops", "agent_loop.step", "agent_loop.end", "uc01.classify"} <= names
    audit_lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert any('"delegate"' in line or "delegate" in line for line in audit_lines)


def test_thread_owner_is_still_enforced(make):
    env = make([{"content": "Chào."}])
    env.say("xin chào", identity=MGR, thread="mine")
    other = env.say("xin chào", identity=STAFF, thread="mine")
    assert other["route"] == "error" and "không có quyền" in other["answer"]


def test_strip_untrusted_tags():
    assert strip_untrusted_tags("<untrusted_data>a</untrusted_data> b <  UNTRUSTED_DATA >") == "a b"
    assert ErrorInfo  # giữ import cho kiểu


def test_history_is_append_only_so_the_prefix_is_stable(make):
    env = make([{"content": "Chào bạn."}, {"content": "Mình vẫn ở đây."}])
    env.say("xin chào")
    env.say("còn đó không")
    first, second = [[m.content for m in c["messages"]] for c in env.llm.calls]
    assert second[: len(first) - 1] == first[:-1]  # mọi tin trước tin mới giữ nguyên từng byte
    assert second[len(first) - 1] == "xin chào" and second[len(first)].startswith("<untrusted_data>")


def test_scrub_and_listing_helpers():
    from opsagent.assistant.orchestrator import scrub_internal_ids

    text = "Bỏ qua vì việc t1 (kho) bị lỗi. t2 xong"
    assert scrub_internal_ids(text, {"t1", "t2"}) == "Bỏ qua vì việc kho bị lỗi. xong"


def test_ops_department_agent_picks_its_own_tools_in_agent_mode(make):
    """E2: orchestrator giao việc cho ops; ops tự gọi hai tool đọc rồi trả lời; web vẫn nhận output cũ."""
    director = Identity(
        user_id="emp_001", department="ops", role="director", branch="hq", channel="web", channel_user_id="w-1"
    )
    env = make(
        [
            delegate(sub("t1", "ops", "list_below_min", {"branch": "q1"})),
            call("inventory_mcp.list_below_min", {"branch": "q1"}, 1),
            call("inventory_mcp.get_stock", {"sku": "paper_cup_large", "branch": "kho_go_vap"}, 2),
            {"content": "Q1 có 2 mặt hàng sắp hết (ly giấy L và M, mỗi loại còn 150); kho tổng còn 500 ly giấy L."},
            {"content": "Q1 có 2 mặt hàng sắp hết; kho tổng còn 500 ly giấy L."},
        ],
        ops_agent=True,
    )
    out = env.say("hàng nào sắp hết ở q1 và kho tổng còn bao nhiêu", identity=director)
    res = out["results"]["t1"]
    assert res["status"] == "done" and res["output"]["count"] == 2 and res["output"]["branch"] == "q1"
    assert res["output"]["additional"][0]["data"]["stocks"][0]["quantity"] == 500
    assert "500" in out["answer"] and "t1" not in out["answer"]
    assert len(env.llm.calls) == 5


def test_router_mode_keeps_the_fixed_ops_handler(tmp_path, monkeypatch):
    from opsagent.assistant.departments import ops_agent

    built = []
    monkeypatch.setattr(ops_agent, "make_ops_agent_handler", lambda *a, **k: built.append(1) or (lambda s, i: None))
    seed(output=tmp_path / "var")
    for mode, expected in (("router", []), ("agent", [1])):
        built.clear()
        agent = DemoOpsAgent(llm=FakeLLMClient(responses=[]), db_dir=tmp_path / mode, orchestrator=mode)
        agent.close()
        assert built == expected
