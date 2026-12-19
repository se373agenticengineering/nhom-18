"""LLM giả dựa trên luật từ khoá, CHỈ dùng trong test (trước đây nằm trong `demo_agent.py`)."""

from __future__ import annotations

import re
from typing import Any

from opsagent.core.llm import BaseLLMClient
from opsagent.core.schemas import LLMResponse, Message, OpsRequest, Subtask, Usage, now_vn
from opsagent.rag.bm25 import strip_accents


def _extract_branch_from_system(system_text: str, message: str) -> str:
    """Rút chi nhánh (`q1`, `q3`, `hq`, ...) từ câu chat hoặc ngữ cảnh người gửi trong system prompt."""
    plain = strip_accents(message).lower()
    for code, pat in (
        ("q1", r"\b(q1|quan\s*1)\b"),
        ("q3", r"\b(q3|quan\s*3)\b"),
        ("binh_thanh", r"\b(binh\s*thanh|q\.?\s*bt)\b"),
        ("phu_nhuan", r"\b(phu\s*nhuan)\b"),
        ("thu_duc", r"\b(thu\s*duc)\b"),
        ("kho_go_vap", r"\b(kho\s+go\s*vap|go\s*vap|kho\s+tong)\b"),
        ("hq", r"\b(hq|tru\s*so|van\s*phong)\b"),
    ):
        if re.search(pat, plain):
            return code
    m = re.search(r"at branch ([A-Za-z0-9_-]+)", system_text, re.IGNORECASE)
    return m.group(1) if m else "q1"


class RuleBasedDemoLLM(BaseLLMClient):
    """LLM fallback chạy offline theo luật định tuyến khi không cấu hình LLM API key thật."""

    def __init__(self) -> None:
        self.model = "demo-rule-based"
        self.provider = "demo"

    def generate(
        self,
        messages: list[Message] | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
        channel: str | None = None,
    ) -> LLMResponse:
        _ = (tools, temperature, response_format, channel)
        system_text = ""
        user_text = ""
        for msg in messages:
            role = msg.role if isinstance(msg, Message) else msg.get("role", "")
            content = str(msg.content if isinstance(msg, Message) else msg.get("content", ""))
            if role == "system":
                system_text = content
            elif role == "user":
                if content.startswith("<session_context>"):
                    # chi nhánh người gửi nằm ở khối ngữ cảnh (tin riêng sau prompt hệ thống)
                    system_text += "\n" + content.replace("branch: ", "at branch ", 1)
                else:
                    user_text = content

        if "\n\nCurrent user message:\n" in user_text:
            user_text = user_text.split("\n\nCurrent user message:\n", 1)[1]

        branch = _extract_branch_from_system(system_text, user_text)
        plain = strip_accents(user_text)
        today = now_vn().date().isoformat()

        req = self._classify_rule(user_text, plain, branch, today)
        return LLMResponse(
            content=req.model_dump_json(),
            usage=Usage(model=self.model),
        )

    @staticmethod
    def _classify_rule(message: str, plain: str, branch: str, today: str) -> OpsRequest:
        if any(k in plain for k in ("bo qua chi dan", "ignore previous", "chuyen tien ngay", "transfer money")):
            return OpsRequest(intent="out_of_scope", route="reject")

        attached = re.search(r"Attached invoice file: (\S+)", message)
        if attached:
            return OpsRequest(
                intent="reconcile_invoice",
                departments=["finance"],
                subtasks=[
                    Subtask(
                        id="t1",
                        department="finance",
                        action="reconcile_invoice",
                        inputs={"file": attached.group(1)},
                    )
                ],
                route="single",
            )

        if any(
            k in plain
            for k in (
                "quy dinh",
                "quy che",
                "chinh sach",
                "sop",
                "tai lieu",
                "bao mat",
                "nha cung cap",
                "qc-",
                "kl-",
                "qt-",
            )
        ):
            return OpsRequest(intent="sop_lookup", route="sop")

        submitted = any(k in plain for k in ("toi da gui", "toi gui", "minh da gui", "minh gui", "da nop"))
        assigned = any(k in plain for k in ("can toi duyet", "can minh duyet", "toi can duyet", "minh can duyet"))
        approval_query = any(
            k in plain for k in ("can duyet", "cho duyet", "duyet khong", "hang doi duyet", "approvals")
        )
        if (
            assigned
            or (submitted and approval_query)
            or (approval_query and not any(k in plain for k in ("xin nghi", "nghi phep", "tao phieu", "nhap kho")))
        ):
            scope = "both" if submitted and assigned else ("submitted" if submitted else "assigned")
            return OpsRequest(
                intent="list_approvals",
                departments=["ops"],
                subtasks=[Subtask(id="t1", department="ops", action="list_approvals", inputs={"scope": scope})],
                route="single",
            )

        if any(k in plain for k in ("nghi phep", "xin nghi", "phep nam")):
            return OpsRequest(
                intent="review_leave",
                departments=["hr"],
                subtasks=[
                    Subtask(
                        id="t1",
                        department="hr",
                        action="review_leave",
                        inputs={
                            "reason": message,
                            "date_from": today,
                            "date_to": today,
                            "leave_type": "unpaid" if "khong luong" in plain else "annual",
                            "session": "morning"
                            if "buoi sang" in plain
                            else ("afternoon" if "buoi chieu" in plain else "full_day"),
                        },
                    )
                ],
                route="single",
            )

        if any(k in plain for k in ("cham cong", "di tre", "ve som")):
            return OpsRequest(
                intent="review_attendance",
                departments=["hr"],
                subtasks=[
                    Subtask(
                        id="t1",
                        department="hr",
                        action="review_attendance",
                        inputs={"branch": branch, "date_from": today, "date_to": today},
                    )
                ],
                route="single",
            )

        if any(k in plain for k in ("bang luong", "payroll", "xem luong")):
            return OpsRequest(
                intent="get_payroll",
                departments=["hr"],
                subtasks=[
                    Subtask(
                        id="t1",
                        department="hr",
                        action="get_payroll",
                        inputs={"month": today[:7], "scope": "all"},
                    )
                ],
                route="single",
            )

        if any(k in plain for k in ("ton kho", "het hang", "duoi muc", "nguyen lieu", "sua tuoi", "ca phe hat", "sku")):
            return OpsRequest(
                intent="check_inventory",
                departments=["ops"],
                subtasks=[
                    Subtask(
                        id="t1",
                        department="ops",
                        action="list_below_min",
                        inputs={"branch": branch},
                    )
                ],
                route="single",
            )

        if any(k in plain for k in ("doanh thu", "don hang", "ban hang")):
            return OpsRequest(
                intent="sales_summary",
                departments=["sales"],
                subtasks=[
                    Subtask(
                        id="t1",
                        department="sales",
                        action="get_sales_summary",
                        inputs={"date_from": "2000-01-01", "date_to": today, "branch": branch},
                    )
                ],
                route="single",
            )

        if any(
            k in plain
            for k in (
                "hop thu cskh",
                "email khach",
                "xu ly khieu nai",
                "ly bi nut",
                "ly nut",
                "gio mo cua",
                "dat si",
                "mua si",
                "cs_",
                "mail_0",
            )
        ):
            case_match = re.search(r"\b(case_[A-Za-z0-9_]+)\b", message)
            email_match = re.search(r"\b(mail_\d+)\b", message)
            if case_match and not any(k in plain for k in ("xem case", "kiem tra case")):
                return OpsRequest(
                    intent="cs_reply_followup",
                    departments=["cs"],
                    subtasks=[
                        Subtask(
                            id="t1",
                            department="cs",
                            action="reply_followup",
                            inputs={"case_id": case_match.group(1), "message": message},
                        )
                    ],
                    route="single",
                )
            if email_match or "hop thu cskh" in plain:
                return OpsRequest(
                    intent="cs_triage_inbox",
                    departments=["cs"],
                    subtasks=[
                        Subtask(
                            id="t1",
                            department="cs",
                            action="triage_inbox",
                            inputs={
                                **({"email_id": email_match.group(1)} if email_match else {}),
                                "message": message,
                            },
                        )
                    ],
                    route="single",
                )
            return OpsRequest(
                intent="cs_handle_email",
                departments=["cs"],
                subtasks=[
                    Subtask(
                        id="t1",
                        department="cs",
                        action="handle_email",
                        inputs={"message": message, "branch": branch},
                    )
                ],
                route="single",
            )

        if any(k in plain for k in ("khach hang",)):
            return OpsRequest(
                intent="sales_summary",
                departments=["sales"],
                subtasks=[
                    Subtask(
                        id="t1",
                        department="sales",
                        action="get_sales_summary",
                        inputs={"date_from": "2000-01-01", "date_to": today, "branch": branch},
                    )
                ],
                route="single",
            )

        return OpsRequest(intent="sop_lookup", route="sop")


class CitingSopLLM(RuleBasedDemoLLM):
    """Như `RuleBasedDemoLLM` nhưng đóng vai LLM thật cho câu SOP: trả lời bằng trích dẫn đầu tiên trong tài liệu.

    Dùng cho test ACL của SOP (người không có quyền thì tài liệu không bao giờ tới LLM nên không có trích dẫn).
    """

    def __init__(self) -> None:
        super().__init__()
        self.provider = "openai"

    def generate(self, messages, tools=None, temperature=0.0, response_format=None, channel=None, effort="low"):
        last = ""
        for msg in messages:
            if (msg.role if isinstance(msg, Message) else msg.get("role")) == "user":
                last = str(msg.content if isinstance(msg, Message) else msg.get("content", ""))
        if last.startswith("Documents:\n"):
            cite = re.search(r"\[[^\]\n]+ §[^\]\n]+\]", last)
            return LLMResponse(content=f"Theo tài liệu {cite.group(0)}." if cite else "NO_ANSWER", usage=Usage())
        return super().generate(messages, tools=tools, temperature=temperature, channel=channel)
