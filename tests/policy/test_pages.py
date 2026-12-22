"""Quyền mở trang web (`pages` trong config/policy.yaml): menu, link và server dùng chung một nguồn."""

import json
import re
from pathlib import Path

import pytest

from opsagent.core.schemas import Identity
from opsagent.policy.engine import PolicyEngine, PolicyError, get_engine

ROOT = Path(__file__).resolve().parents[2]
PEOPLE = {p["employee_id"]: p for p in json.loads((ROOT / "data/company/employees.json").read_text(encoding="utf-8"))}


def who(employee_id: str) -> Identity:
    p = PEOPLE[employee_id]
    return Identity(
        user_id=employee_id,
        department=p["department"],
        role=p["role"],
        branch=p["branch"],
        channel="web",
        channel_user_id=employee_id,
    )


BASE = {"/home", "/assistant", "/sop", "/requests"}


@pytest.mark.parametrize(
    ("employee_id", "extra"),
    [
        ("emp_012", {"/hr", "/inventory"}),  # nhân viên quán: xem Kho, không Phê duyệt, không Chuyến hàng
        ("emp_010", {"/hr", "/transfers", "/inventory"}),  # nhân viên kho
        ("emp_driver_001", {"/transfers"}),
        ("emp_003", {"/hr"}),
        ("emp_005", {"/hr", "/invoices"}),
        ("emp_013", {"/hr", "/sales"}),
        ("emp_036", {"/hr", "/marketing"}),
        ("emp_011", {"/hr", "/transfers", "/inventory", "/approvals", "/jobs"}),
        ("emp_008", {"/hr", "/cs", "/approvals", "/jobs"}),
    ],
)
def test_each_role_opens_only_its_pages(employee_id, extra):
    assert set(get_engine().allowed_pages(who(employee_id))) == BASE | extra


def test_every_page_route_and_menu_link_is_declared():
    from opsagent.api.app import app

    html = {
        r.path
        for r in app.routes
        if getattr(getattr(r, "response_class", None), "__name__", "") == "HTMLResponse" and "{" not in r.path
    }
    pages = set(get_engine().pages)
    assert html - {"/login"} <= pages
    menu = re.search(r"const NAV_RULES = \[.*?\n  \];", (ROOT / "web/app.js").read_text(encoding="utf-8"), re.S).group()
    assert set(re.findall(r'href: "([^"]+)"', menu)) == pages


def test_visible_href_never_points_to_a_forbidden_page():
    engine, staff, manager = get_engine(), who("emp_012"), who("emp_011")
    assert engine.visible_href(staff, "/approvals#ap_1") == "/requests"
    assert engine.visible_href(staff, "/transfers") is None
    assert engine.visible_href(manager, "/inventory#new") == "/inventory#new"
    assert engine.visible_href(None, "/home") is None


def test_unknown_branch_in_pages_is_rejected(tmp_path):
    path = tmp_path / "p.yaml"
    path.write_text("pages:\n  /x: [{roles: [staff], branches: [q9]}]\n", encoding="utf-8")
    with pytest.raises(PolicyError):
        PolicyEngine(path)
