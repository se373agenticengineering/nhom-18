"""Yêu cầu của tôi: gom phiếu người dùng đã gửi (và phiếu đang chờ họ duyệt) kèm bước đã qua và người đang giữ.

Chỉ đọc qua service hiện có: `ApprovalService.list_approvals` (đã lọc theo người gửi hoặc người duyệt) và
`StockTransfers.list` (đã lọc theo quyền xem chuyến). Không viết SQL vòng qua kiểm quyền; việc đọc `hr.db`
chỉ để ra tên và vai trò hiển thị.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from opsagent.core.schemas import VN_TZ, Identity
from opsagent.notifications import PENDING

log = logging.getLogger(__name__)

KIND_LABELS = {
    "leave_request": "Nghỉ phép",
    "payment_request": "Đề nghị thanh toán",
    "stock_request": "Yêu cầu chuyển hàng",
    "scheduled_job": "Báo cáo định kỳ",
    "supplier_bank_change": "Đổi tài khoản NCC",
    "employee_request": "Hồ sơ nhân viên mới",
    "marketing_content_plan": "Lịch Marketing",
    "sales_quote": "Chiết khấu báo giá",
}
ROLE_LABELS = {
    "driver": "Tài xế",
    "staff": "Nhân viên",
    "manager": "Quản lý",
    "director": "Giám đốc",
    "admin": "Quản trị",
}
APPROVAL_LABELS = {
    "approved": "Đã duyệt",
    "rejected": "Bị từ chối",
    "expired": "Hết hạn",
    "cancelled": "Đã huỷ",
}
TRANSFER_LABELS = {
    "pending_approval": "Chờ duyệt",
    "ready": "Chờ kho soạn hàng",
    "handed_over": "Chờ tài xế nhận hàng",
    "in_transit": "Tài xế đang giao",
    "delivered": "Đã giao, chờ quán nhận",
    "received": "Quán đã nhận",
    "rejected": "Bị từ chối",
    "cancelled": "Đã huỷ",
}
TRANSFER_DONE = frozenset({"received", "rejected", "cancelled"})
SHOPS = {
    "q1": "Quán Quận 1",
    "q3": "Quán Quận 3",
    "binh_thanh": "Quán Bình Thạnh",
    "phu_nhuan": "Quán Phú Nhuận",
    "thu_duc": "Quán Thủ Đức",
}


def _parse(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return value.replace(tzinfo=VN_TZ) if value.tzinfo is None else value.astimezone(VN_TZ)


def _iso(raw: Any) -> str | None:
    value = _parse(raw)
    return value.isoformat() if value else None


class WorkRequests:
    def __init__(self, db_dir: Path | str, *, approvals: Any = None, transfers: Any = None) -> None:
        self.db_dir = Path(db_dir)
        self._approvals = approvals
        self._transfers = transfers

    def _people(self) -> dict[str, dict[str, str]]:
        path = self.db_dir / "hr.db"
        if not path.is_file():
            return {}
        try:
            with closing(sqlite3.connect(path, timeout=10)) as conn:
                return {
                    str(r[0]): {"name": r[1] or "", "role": r[2] or ""}
                    for r in conn.execute("SELECT employee_id, name, role FROM employees")
                }
        except sqlite3.Error:
            log.exception("Không đọc được danh bạ để hiện tên người giữ phiếu")
            return {}

    @staticmethod
    def _who(people, user_id, fallback_role: str) -> dict[str, str | None]:
        """Tên người nếu biết, không thì vai trò."""
        p = people.get(str(user_id or ""))
        if p and p["name"]:
            return {"user_id": user_id, "label": p["name"]}
        if p and p["role"]:
            return {"user_id": user_id, "label": ROLE_LABELS.get(p["role"], p["role"])}
        return {"user_id": user_id, "label": fallback_role}

    def _transfer_rows(self, ident: Identity) -> dict[str, dict]:
        from opsagent.stock_transfers import StockTransfers, TransferError

        service = self._transfers or StockTransfers(self.db_dir)
        try:
            return {t["approval_id"]: t for t in service.list(ident) if t.get("approval_id")}
        except TransferError:
            return {}  # vai trò không xem được chuyến: chỉ còn trạng thái duyệt
        except Exception:  # noqa: BLE001 - lỗi đọc chuyến không làm mất cả danh sách
            log.exception("Không đọc được chuyến hàng cho Yêu cầu của tôi")
            return {}

    def list(self, ident: Identity, status: str = "all") -> list[dict[str, Any]]:
        service = self._approvals
        if service is None:
            from opsagent.api.approvals import ApprovalService

            service = ApprovalService(approvals_db=self.db_dir / "approvals.db")
        approvals = service.list_approvals(ident, status=None)
        mine = [a for a in approvals if a.get("requested_by") == ident.user_id]
        waiting = [
            a
            for a in approvals
            if a.get("approver_user_id") == ident.user_id
            and a.get("status") in PENDING
            and a.get("requested_by") != ident.user_id
        ]
        people = self._people()
        transfers = self._transfer_rows(ident) if any(a.get("kind") == "stock_request" for a in mine + waiting) else {}
        out = [self._build(a, transfers.get(a["approval_id"]), people, True) for a in mine]
        out += [self._build(a, transfers.get(a["approval_id"]), people, False) for a in waiting]
        if status in {"open", "done"}:
            out = [r for r in out if r["state"] == status]
        out.sort(key=lambda r: r["created_at"] or "", reverse=True)
        return out

    def _build(self, a: dict, transfer: dict | None, people: dict, is_mine: bool) -> dict[str, Any]:
        kind = a.get("kind", "")
        approver = self._who(people, a.get("approver_user_id"), "Người duyệt")
        pending = a.get("status") in PENDING
        steps: list[dict[str, Any]] = [{"label": "Đã gửi yêu cầu", "at": _iso(a.get("created_at")), "done": True}]
        decided = {
            "label": "Được duyệt" if a.get("status") == "approved" else APPROVAL_LABELS.get(a.get("status"), "Đã đóng"),
            "at": _iso(a.get("decided_at")),
            "done": True,
        }
        holder: dict[str, str | None] | None = None
        extra_holder: dict[str, str | None] | None = None
        if kind == "stock_request" and transfer:
            state, label, holder, extra_holder, steps = self._transfer(a, transfer, people, approver, pending, decided)
        else:
            if pending:
                steps.append(
                    {"label": "Chờ " + (approver["label"] or "người duyệt") + " duyệt", "at": None, "done": False}
                )
                holder, state, label = approver, "open", "Chờ duyệt"
            else:
                steps.append(decided)
                state = "done"
                label = APPROVAL_LABELS.get(a.get("status"), str(a.get("status")))
        return {
            "id": a["approval_id"],
            "kind": kind,
            "kind_label": KIND_LABELS.get(kind, kind),
            "title": a.get("title") or KIND_LABELS.get(kind, kind),
            "created_at": _iso(a.get("created_at")),
            "state": state,
            "status_label": label,
            "holder": holder,
            "approval_holder": extra_holder,
            "steps": steps,
            "note": a.get("decision_note") or None,
            "mine": is_mine,
            "waiting_on_me": not is_mine,
            "href": "/transfers" if kind == "stock_request" else "/approvals",
        }

    def _transfer(self, a, t, people, approver, pending, decided):
        shop = SHOPS.get(t.get("branch"), str(t.get("branch")))
        done: list[dict[str, Any]] = [
            {"label": "Đã gửi yêu cầu", "at": _iso(t.get("created_at") or a.get("created_at")), "done": True}
        ]
        if a.get("status") in {"approved", "rejected"}:
            done.append(decided)
        driver = self._who(people, t.get("driver_user_id"), "Tài xế")
        for key, text in (
            ("handed_over_at", "Kho giao cho " + str(driver["label"])),
            ("picked_up_at", str(driver["label"]) + " nhận hàng từ kho"),
            ("delivered_at", "Đã giao tới " + shop),
            ("received_at", shop + " đã nhận"),
        ):
            if t.get(key):
                done.append({"label": text, "at": _iso(t[key]), "done": True})

        # Phiếu khẩn đi trước khi duyệt, nên sắp theo thời điểm thật, không theo thứ tự quy trình thường.
        # Thời điểm duyệt do ApprovalService ghi tròn tới giây, các mốc chuyến có cả phần lẻ giây: so ở độ chính xác
        # giây; trùng giây thì phiếu khẩn xếp "duyệt" sau, phiếu thường xếp "duyệt" trước (đúng ràng buộc quy trình).
        def order(item):
            at = (item["at"] or "")[:19]
            is_decision = item is decided
            return (at, (1 if t.get("emergency") else -1) if is_decision else 0)

        done.sort(key=order)
        todo: list[dict[str, Any]] = []
        status = t.get("status")
        if pending:
            todo.append(
                {
                    "label": "Chờ "
                    + str(approver["label"])
                    + " duyệt"
                    + (" (duyệt sau)" if t.get("emergency") else ""),
                    "at": None,
                    "done": False,
                }
            )
        for key, text, until in (
            ("handed_over_at", "Kho giao cho tài xế", {"ready", "pending_approval"}),
            ("picked_up_at", "Tài xế nhận hàng từ kho", {"ready", "pending_approval", "handed_over"}),
            ("delivered_at", "Giao tới " + shop, {"ready", "pending_approval", "handed_over", "in_transit"}),
            (
                "received_at",
                shop + " nhận hàng",
                {"ready", "pending_approval", "handed_over", "in_transit", "delivered"},
            ),
        ):
            if not t.get(key) and status in until:
                todo.append({"label": text, "at": None, "done": False})
        label = TRANSFER_LABELS.get(status, str(status))
        if t.get("emergency"):
            label = "Khẩn, duyệt sau · " + label
        if t.get("needs_explanation"):
            label += " · cần giải trình"
        holders = {
            "pending_approval": approver,
            "ready": {"user_id": None, "label": "Kho Gò Vấp"},
            "handed_over": driver,
            "in_transit": driver,
            "delivered": {"user_id": None, "label": "Quản lý " + shop},
        }
        holder = holders.get(status)
        extra = approver if pending and t.get("emergency") and status != "pending_approval" else None
        state = "done" if status in TRANSFER_DONE else "open"
        return state, label, holder, extra, done + todo


# ---------------------------------------------------------------------------------------------------------
# Lịch sử từng hồ sơ: chỉ hiện người làm, việc đã làm (nhãn cố định), thời điểm, và việc do người bấm hay trợ lý.
# Không trả dòng audit thô, không trả `reason` (có thể chứa payload JSON), không trả run_id.
SOURCE_LABELS = {"manual": "Người bấm trực tiếp", "assistant": "Qua trợ lý", "schedule": "Lịch chạy"}
TRANSFER_ACTIONS = {
    "create": "Gửi yêu cầu chuyển hàng",
    "approval_approved": "Duyệt phiếu",
    "approval_rejected": "Từ chối phiếu",
    "handover": "Kho giao cho tài xế",
    "pickup": "Tài xế nhận hàng từ kho",
    "deliver": "Tài xế báo đã giao",
    "receive": "Quản lý quán xác nhận đã nhận",
    "reset": "Huỷ giao hoặc báo hàng sai, thiếu",
}


def _source(record: dict[str, Any] | None) -> str | None:
    """Nhãn cách thao tác; `None` khi nhật ký không ghi, để giao diện bỏ qua thay vì hiện chữ khó hiểu."""
    return SOURCE_LABELS.get((record or {}).get("via"))


class History:
    """`get(identity, approval_id)`: lịch sử của một phiếu, chỉ khi người gọi được xem chính phiếu đó."""

    def __init__(self, db_dir: Path | str, *, approvals: Any = None, audit_path: Path | str | None = None) -> None:
        self.db_dir = Path(db_dir)
        self._approvals = approvals
        self.audit_path = audit_path

    def get(self, ident: Identity, approval_id: str) -> list[dict[str, Any]]:
        from opsagent.api.approvals import ApprovalService
        from opsagent.policy import audit

        service = self._approvals or ApprovalService(approvals_db=self.db_dir / "approvals.db")
        # get_approval kiểm quyền xem: người gửi, người duyệt, giám đốc, quản trị; lỗi thì ném ApprovalServiceError.
        approval = service.get_approval(ident, approval_id)
        people = WorkRequests(self.db_dir)._people()

        def name(uid):
            p = people.get(str(uid or ""))
            return (p and (p["name"] or ROLE_LABELS.get(p["role"], p["role"]))) or "Không rõ"

        events: list[dict[str, Any]] = []
        if approval.get("kind") == "stock_request":
            payload = approval.get("payload") or {}
            request_id = payload.get("request_id")
            for r in audit.query(run_id=request_id, path=self.audit_path) if request_id else []:
                label = TRANSFER_ACTIONS.get(r.get("action")) if r.get("resource") == "ops.transfer" else None
                if label and r.get("decision") == "allow":
                    events.append(
                        {
                            "actor": name(r.get("user_id")),
                            "action": label,
                            "at": _iso(r.get("ts")),
                            "source": _source(r),
                        }
                    )
        else:
            run_id = approval.get("run_id")
            records = audit.query(run_id=run_id, path=self.audit_path) if run_id else []
            hr_trace = getattr(getattr(service, "hr_workflow", None), "trace", None)
            if run_id and not records and hr_trace is not None:
                # Phần nhân sự có nhật ký riêng; dùng khi nhật ký chung không có phiếu này (ví dụ đã đổi thư mục audit).
                records = audit.query(run_id=run_id, path=hr_trace.root_dir / "audit.jsonl")
            # Mọi dòng của người gửi trong cùng run đều có chung cách thao tác.
            made = next(
                (r for r in records if r.get("user_id") == approval.get("requested_by") and _source(r)),
                None,
            )
            events.append(
                {
                    "actor": name(approval.get("requested_by")),
                    "action": "Gửi yêu cầu",
                    "at": _iso(approval.get("created_at")),
                    "source": _source(made),
                }
            )
            decided_at = _parse(approval.get("decided_at"))
            if decided_at and approval.get("status") in {"approved", "rejected"}:
                match = None
                for r in records:
                    when = _parse(r.get("ts"))
                    if (
                        r.get("action") == "decide"  # `approval:<kind>` hoặc `decide_approval` của phần nhân sự
                        and r.get("decision") == "allow"
                        and r.get("user_id") == approval.get("approver_user_id")
                        and when
                        and abs((when - decided_at).total_seconds()) <= 10
                    ):
                        match = r
                events.append(
                    {
                        "actor": name(approval.get("approver_user_id")),
                        "action": "Duyệt phiếu" if approval["status"] == "approved" else "Từ chối phiếu",
                        "at": decided_at.isoformat(),
                        "source": _source(match),
                    }
                )
        events = [e for e in events if e["at"]]
        events.sort(key=lambda e: e["at"][:19])
        return events
