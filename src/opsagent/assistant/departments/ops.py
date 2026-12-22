"""Handler phòng vận hành: tồn kho, yêu cầu chuyển hàng và hàng đợi duyệt của người gọi."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from opsagent.api.approvals import ApprovalService
from opsagent.assistant.departments.common import handler_run_id, tool_failure
from opsagent.core.schemas import ErrorInfo, Identity, Subtask, SubtaskResult
from opsagent.graph.dispatch import AgentHandler
from opsagent.mcp.inventory_mcp import InventoryTools
from opsagent.rag.bm25 import strip_accents

_APPROVAL_KIND_LABELS = {
    "sales_quote": "Chiết khấu báo giá",
    "leave_request": "Đơn nghỉ phép",
    "payment_request": "Lệnh chi",
    "stock_request": "Yêu cầu chuyển hàng",
    "scheduled_job": "Lịch báo cáo",
    "supplier_bank_change": "Đổi STK NCC",
}
_APPROVAL_STATUS_LABELS = {
    "pending_approval": "Chờ duyệt",
    "approved": "Đã duyệt",
    "rejected": "Từ chối",
    "expired": "Hết hạn",
}


def _normalize_approval_status(raw: Any) -> str | None:
    text = strip_accents(str(raw or "")).strip()
    if not text or text in {"pending", "pending_approval", "cho duyet", "can duyet"}:
        return "pending_approval"
    if text in {"all", "tat ca", "moi trang thai"}:
        return None
    if text in {"approved", "da duyet"}:
        return "approved"
    if text in {"rejected", "tu choi", "da tu choi"}:
        return "rejected"
    if text in {"expired", "het han"}:
        return "expired"
    return "pending_approval"


def _normalize_approval_kind(raw: Any) -> str | None:
    text = strip_accents(str(raw or "")).strip()
    if not text or text in {"all", "tat ca"}:
        return None
    if text in _APPROVAL_KIND_LABELS:
        return text
    if "nghi" in text or "leave" in text:
        return "leave_request"
    if "chi" in text or "thanh toan" in text or "payment" in text:
        return "payment_request"
    if "kho" in text or "stock" in text:
        return "stock_request"
    if "lich" in text or "job" in text or "schedule" in text:
        return "scheduled_job"
    if "stk" in text or "bank" in text or "tai khoan" in text:
        return "supplier_bank_change"
    return None


def _person_label(user_id: Any, name: Any) -> str:
    uid = str(user_id or "").strip()
    nm = str(name or "").strip()
    if nm and uid and nm != uid:
        return f"{nm} ({uid})"
    return nm or uid or "—"


def _format_approval_line(item: dict[str, Any], *, is_approver: bool) -> str:
    kind = _APPROVAL_KIND_LABELS.get(str(item.get("kind") or ""), str(item.get("kind") or "Phiếu"))
    title = str(item.get("title") or kind).strip()
    aid = str(item.get("approval_id") or "").strip()
    st = _APPROVAL_STATUS_LABELS.get(str(item.get("status") or ""), str(item.get("status") or ""))
    if is_approver:
        who = f"người gửi: {_person_label(item.get('requested_by'), item.get('requested_by_name'))}"
    else:
        who = f"người duyệt: {_person_label(item.get('approver_user_id'), item.get('approver_name'))}"
    return f"• [{kind}] {title} (mã: {aid} · {st} · {who})"


def match_items(raw: str, rows: list[tuple[str, str]]) -> list[str]:
    """Các SKU khớp tên hoặc mã người dùng gõ: khớp nguyên văn trước, rồi mọi từ đều có trong tên."""
    text = raw.strip()

    def _tokens(value: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", strip_accents(value))

    raw_norm = " ".join(_tokens(text))
    if not raw_norm:
        return []
    for sku, name in rows:
        if text.lower() == str(sku).lower() or raw_norm == " ".join(_tokens(str(name))):
            return [str(sku)]
    if len(raw_norm) < 2:
        return []
    wanted = set(raw_norm.split())
    return [str(sku) for sku, name in rows if wanted <= set(_tokens(f"{sku} {name}"))]


def resolve_inventory_sku(db_dir: Path, raw_sku: str) -> str:
    """Ánh xạ tên mặt hàng tiếng Việt sang mã SKU chuẩn trong `inventory.db` khi khớp duy nhất."""
    text = raw_sku.strip()
    inv_db = db_dir / "inventory.db"
    if not text or not inv_db.is_file():
        return text

    try:
        with closing(sqlite3.connect(f"{inv_db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
            rows = conn.execute("SELECT sku, name FROM items ORDER BY sku").fetchall()
    except sqlite3.Error:
        return text

    matches = match_items(text, rows)
    return matches[0] if len(matches) == 1 else text


def inventory_options(db_dir: Path, raw: str = "") -> list[dict[str, Any]]:
    """Toàn bộ mặt hàng để người dùng chọn; hàng có tên gần với `raw` đứng trước và có `suggested`."""
    inv_db = db_dir / "inventory.db"
    if not inv_db.is_file():
        return []
    try:
        with closing(sqlite3.connect(f"{inv_db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
            rows = conn.execute("SELECT sku, name FROM items ORDER BY name").fetchall()
    except sqlite3.Error:
        return []
    wanted = set(re.findall(r"[a-z0-9]+", strip_accents(raw).lower()))
    scored = []
    for sku, name in rows:
        hits = len(wanted & set(re.findall(r"[a-z0-9]+", strip_accents(f"{sku} {name}").lower())))
        scored.append((hits, str(sku), str(name)))
    best = max((s[0] for s in scored), default=0)
    ranked = sorted(scored, key=lambda s: -s[0])
    return [{"value": sku, "label": name, "suggested": bool(best) and hits == best} for hits, sku, name in ranked]


def branch_label(branch: str | None) -> str:
    return f"Chi nhánh {branch}" if branch and branch not in ("hq", "all") else "Toàn chuỗi"


def _approvals_summary(
    items: list[dict[str, Any]],
    to_approve: list[dict[str, Any]],
    requested: list[dict[str, Any]],
    *,
    scope: Any,
    status: str | None,
) -> str:
    if status == "pending_approval":
        status_desc = "đang chờ duyệt"
    elif status:
        status_desc = _APPROVAL_STATUS_LABELS.get(status, status).lower()
    else:
        status_desc = "thuộc mọi trạng thái"
    if not items:
        if scope == "submitted":
            return f"Bạn chưa gửi đơn/phiếu nào {status_desc}."
        if scope == "both":
            return f"Hiện tại bạn không có đơn/phiếu nào {status_desc}."
        if status == "pending_approval":
            return "Hiện tại không có đơn/phiếu nào cần bạn duyệt."
        return f"Hiện tại không có đơn/phiếu nào được giao cho bạn {status_desc}."

    sections: list[str] = []
    for rows, title, is_approver in (
        (to_approve, "Cần bạn duyệt", True),
        (requested, "Phiếu bạn đã gửi", False),
    ):
        if not rows:
            continue
        lines = [_format_approval_line(it, is_approver=is_approver) for it in rows[:8]]
        extra = f"\n… và {len(rows) - 8} phiếu khác." if len(rows) > 8 else ""
        sections.append(f"{title} ({len(rows)} phiếu {status_desc}):\n" + "\n".join(lines) + extra)
    if to_approve and status == "pending_approval":
        sections.append("Bạn có thể dùng lệnh /approvals (Telegram) hoặc mở mục Phê duyệt trên Web để duyệt.")
    return "\n\n".join(sections)


class OpsHandler:
    """Mỗi action là một method; mọi tool gọi qua `InventoryTools` kèm `Identity` gốc của người gửi."""

    department = "ops"

    def __init__(
        self,
        db_dir: Path,
        audit_path: Path | str | None = None,
        approval_service: ApprovalService | None = None,
    ) -> None:
        self.db_dir = db_dir
        self.audit_path = audit_path
        self.approval_service = approval_service
        self.tools = InventoryTools(db_dir, audit_path=audit_path)

    def handle(self, subtask: Subtask, identity: Identity) -> SubtaskResult:
        run_id = handler_run_id("ops", subtask.id)
        if subtask.action == "list_approvals":
            return self._list_approvals(subtask, identity)
        if subtask.action == "list_stock_transfers":
            return self._list_stock_transfers(subtask, identity, run_id)
        if subtask.action == "get_stock" and subtask.inputs.get("sku"):
            return self._get_stock(subtask, identity, run_id)
        if subtask.action == "create_stock_request":
            return self._create_stock_request(subtask, identity, run_id)
        if subtask.action == "list_stock":
            return self._list_stock(subtask, identity, run_id)
        # `get_stock` không có mã hàng cũng rơi về danh sách dưới mức tối thiểu.
        return self._list_below_min(subtask, identity, run_id)

    def _list_approvals(self, subtask: Subtask, identity: Identity) -> SubtaskResult:
        service = self.approval_service or ApprovalService(
            approvals_db=self.db_dir / "approvals.db", audit_path=self.audit_path
        )
        status = _normalize_approval_status(subtask.inputs.get("status"))
        kind = _normalize_approval_kind(subtask.inputs.get("kind"))
        scope = subtask.inputs.get("scope")
        items = service.list_approvals(identity, status=status, kind=kind)
        if scope == "submitted":
            items = [it for it in items if it.get("requested_by") == identity.user_id]
        elif scope != "both":
            items = [it for it in items if it.get("approver_user_id") == identity.user_id]
        to_approve = [it for it in items if scope != "submitted" and it.get("approver_user_id") == identity.user_id]
        requested = [
            it
            for it in items
            if str(it.get("requested_by") or "") == identity.user_id
            and (scope == "submitted" or str(it.get("approver_user_id") or "") != identity.user_id)
        ]
        return SubtaskResult(
            subtask_id=subtask.id,
            department=self.department,
            status="done",
            summary=_approvals_summary(items, to_approve, requested, scope=scope, status=status),
            output={
                "items": items,
                "count": len(items),
                "to_approve_count": len(to_approve),
                "requested_count": len(requested),
                "status": status or "all",
                "kind": kind,
            },
        )

    def _list_stock_transfers(self, subtask: Subtask, identity: Identity, run_id: str) -> SubtaskResult:
        res = self.tools.call("list_stock_transfers", identity, run_id=run_id)
        if res.get("error"):
            # Luôn dùng câu cố định, không đưa thông điệp của tool cho người dùng.
            return SubtaskResult(
                subtask_id=subtask.id,
                department=self.department,
                status="failed",
                summary="Không thể xem chuyến chuyển hàng.",
                error=ErrorInfo(**res["error"]),
            )
        return SubtaskResult(
            subtask_id=subtask.id,
            department=self.department,
            status="done",
            summary=f"Có {res['count']} yêu cầu chuyển hàng.",
            output=res,
        )

    def _get_stock(self, subtask: Subtask, identity: Identity, run_id: str) -> SubtaskResult:
        branch = self._branch(subtask, identity)
        sku = resolve_inventory_sku(self.db_dir, str(subtask.inputs["sku"]))
        res = self.tools.call("get_stock", identity, run_id=run_id, sku=sku, branch=branch)
        if (res.get("error") or {}).get("code") == "not_found":
            near = [o for o in inventory_options(self.db_dir, sku) if o["suggested"]][:5]
            if near:
                names = "; ".join(o["label"] for o in near)
                return SubtaskResult(
                    subtask_id=subtask.id,
                    department=self.department,
                    status="done",
                    summary=f"“{sku}” chưa rõ là mặt hàng nào. Bạn muốn xem tồn của: {names}?",
                    output={"status": "needs_info", "options": near},
                )
        if res.get("error"):
            return tool_failure(subtask, self.department, res["error"], "Không thể đọc tồn kho.")
        stocks = res.get("stocks") or []
        qty = stocks[0]["quantity"] if len(stocks) == 1 else res.get("total_quantity", 0)
        return SubtaskResult(
            subtask_id=subtask.id,
            department=self.department,
            status="done",
            summary=(
                f"Tồn kho {res['name']} ({res['sku']}) "
                f"{'tại chi nhánh ' + branch if branch not in (None, 'hq') else 'toàn chuỗi'}: "
                f"{qty} {res['unit']} (mức tối thiểu {res['min_stock_level']})."
            ),
            output=res,
        )

    def _create_stock_request(self, subtask: Subtask, identity: Identity, run_id: str) -> SubtaskResult:
        branch = self._branch(subtask, identity)
        sku = resolve_inventory_sku(self.db_dir, str(subtask.inputs.get("sku") or ""))
        qty = subtask.inputs.get("qty", subtask.inputs.get("quantity"))
        res = self.tools.call("create_stock_request", identity, run_id=run_id, sku=sku, branch=branch, quantity=qty)
        if res.get("error"):
            return tool_failure(subtask, self.department, res["error"], "Không thể tạo yêu cầu chuyển hàng.")
        approval_id = res.get("approval_id")
        return SubtaskResult(
            subtask_id=subtask.id,
            department=self.department,
            status="waiting_approval" if approval_id else "done",
            summary=(
                f"Đã tạo yêu cầu chuyển hàng {sku} ({res['quantity']}) cho chi nhánh {res['branch']}, "
                f"đang chờ duyệt ({approval_id})."
            ),
            output=res,
            approval_id=approval_id,
        )

    def _list_stock(self, subtask: Subtask, identity: Identity, run_id: str) -> SubtaskResult:
        filters = {k: subtask.inputs.get(k) for k in ("branch", "query", "category", "below_min")}
        res = self.tools.call("list_stock", identity, run_id=run_id, **filters)
        if res.get("error"):
            return tool_failure(subtask, self.department, res["error"], "Không thể tra cứu tồn kho.")
        items = res.get("items") or []
        label = branch_label(res.get("branch"))
        lines = [_stock_line(r, res.get("branch")) for r in items[:15]]
        summary = f"{label} có {len(items)} mặt hàng" + (":\n" + "\n".join(lines) if lines else ".")
        return SubtaskResult(
            subtask_id=subtask.id,
            department=self.department,
            status="done",
            summary=summary,
            output={"branch": res.get("branch") or "all", "items": items, "count": len(items)},
        )

    def _list_below_min(self, subtask: Subtask, identity: Identity, run_id: str) -> SubtaskResult:
        branch = self._branch(subtask, identity)
        res = self.tools.call("list_below_min", identity, run_id=run_id, branch=branch)
        if res.get("error"):
            return tool_failure(subtask, self.department, res["error"], "Không thể tra cứu tồn kho dưới mức.")
        below = res.get("items") or []
        scope_label = branch_label(res.get("branch"))
        if below:
            shown = below[: 5 if res.get("branch") else 15]
            lines = [_stock_line(r, res.get("branch")) for r in shown]
            if len(below) > len(shown):
                lines.append(f"… và {len(below) - len(shown)} mặt hàng nữa, xem đủ ở trang Kho.")
            summary = f"{scope_label} có {len(below)} mặt hàng ở hoặc dưới mức tối thiểu:\n" + "\n".join(lines)
        else:
            summary = f"{scope_label}: không có mặt hàng nào dưới mức tối thiểu."
        return SubtaskResult(
            subtask_id=subtask.id,
            department=self.department,
            status="done",
            summary=summary,
            output={"branch": res.get("branch") or "all", "below_min": below, "count": len(below)},
        )

    @staticmethod
    def _branch(subtask: Subtask, identity: Identity) -> str:
        return str(subtask.inputs.get("branch") or identity.branch)


def _stock_line(row: dict[str, Any], branch: str | None) -> str:
    where = "" if branch else f" tại {row['branch']}"
    return f"• {row['name']} ({row['sku']}){where}: {row['quantity']}/{row['min_stock_level']} {row['unit']}"


def make_ops_handler(
    db_dir: Path,
    audit_path: Path | str | None = None,
    approval_service: ApprovalService | None = None,
) -> AgentHandler:
    return OpsHandler(db_dir, audit_path=audit_path, approval_service=approval_service).handle
