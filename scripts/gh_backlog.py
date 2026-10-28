"""Tạo backlog trên GitHub từ docs/backlog.yaml.

Script tạo label, field của Project, issue cha và sub-issue, gắn quan hệ
sub-issue, thêm vào Project và điền field (Feature, Area, Iteration,
Estimate, Start date, Target date). Chạy lại được: issue nào đã có (khớp
tiêu đề) thì bỏ qua bước tạo, chỉ đồng bộ quan hệ và field.

    python scripts/gh_backlog.py --dry-run   # in ra những gì sẽ tạo
    python scripts/gh_backlog.py             # tạo thật

Cần `gh` đã đăng nhập với scope `repo` và `project`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
BACKLOG = ROOT / "docs" / "backlog.yaml"

LABELS = {
    "Feature": ("40c249", "Issue cha của một feature / UC"),
    "attack": ("b60205", "Case tấn công an toàn (đề tài mục 4.3)"),
}
UC_LABEL_COLOR = "1d76db"
AREAS = ["infra", "data", "agent", "eval", "web", "docs"]
STATUS_OPTIONS = [
    ("Todo", "GRAY", "Đã lên kế hoạch, chưa bắt đầu"),
    ("In progress", "YELLOW", "Đang làm"),
    ("In review", "PURPLE", "Đã mở PR, chờ review"),
    ("Done", "GREEN", "Đã merge / hoàn thành"),
]


TRANSIENT = ("dial tcp", "timeout", "connection", "502", "503", "504")


def gh(*args: str, input_: str | None = None, retries: int = 3) -> str:
    """Gọi gh; lỗi mạng tạm thời thì thử lại (retries=0 cho lệnh không idempotent)."""
    for attempt in range(retries + 1):
        res = subprocess.run(
            ["gh", *args], input=input_, capture_output=True, text=True, encoding="utf-8"
        )
        if res.returncode == 0:
            return res.stdout
        err = res.stderr.strip()
        if attempt < retries and any(t in err.lower() for t in TRANSIENT):
            time.sleep(3 * (attempt + 1))
            continue
        raise RuntimeError(f"gh {' '.join(args[:3])}… failed: {err}")
    raise AssertionError("unreachable")


def graphql(query: str, **variables) -> dict:
    payload = json.dumps({"query": query, "variables": variables})
    out = json.loads(gh("api", "graphql", "--input", "-", input_=payload))
    if out.get("errors"):
        raise RuntimeError(json.dumps(out["errors"], ensure_ascii=False))
    return out["data"]


# ---------------------------------------------------------------- backlog


def load_backlog() -> dict:
    cfg = yaml.safe_load(BACKLOG.read_text(encoding="utf-8"))
    cfg["iterations"] = {int(k): date.fromisoformat(v) for k, v in cfg["iterations"].items()}
    return cfg


def sub_letter(i: int) -> str:
    return chr(ord("A") + i)


def feature_title(f: dict) -> str:
    return f"[Phase {f['phase']}][{f['feature']}] {f['title']}"


def sub_title(f: dict, i: int, s: dict) -> str:
    return f"[Phase {f['phase']}][{f['feature']}][Sub-issue {sub_letter(i)}] {s['title']}"


def bullet(items: list[str], check: bool = False) -> str:
    prefix = "- [ ] " if check else "- "
    return "\n".join(prefix + x for x in items)


def feature_body(f: dict) -> str:
    parts = [f"## Overview\n{f['overview']}", f"## Reference\n- {f['reference']}"]
    if f.get("ac"):
        parts.append(f"## Acceptance Criteria\n{bullet(f['ac'], check=True)}")
    parts.append("## Notes\nTiến độ theo dõi qua sub-issue. Backlog sinh từ `docs/backlog.yaml`.")
    return "\n\n".join(parts) + "\n"


def sub_body(f: dict, s: dict, parent_no: int | None) -> str:
    ref = [f"Parent issue: #{parent_no}" if parent_no else "Parent issue: (gắn sau)", f["reference"]]
    parts = [
        f"## Overview\n{s.get('overview', s['title'])}.",
        f"## Reference\n{bullet(ref)}",
        f"## Scope\n{bullet(s['scope'])}",
        f"## Acceptance Criteria\n{bullet(s['ac'], check=True)}",
    ]
    return "\n\n".join(parts) + "\n"


def labels_for(f: dict, s: dict | None) -> list[str]:
    out = []
    if s is None:
        out.append("Feature")
    if f["feature"].startswith("UC-"):
        out.append(f["feature"])
    if s:
        out += s.get("labels", [])
    return out


# ---------------------------------------------------------------- setup


def ensure_labels(repo: str, features: list[dict], dry: bool) -> None:
    wanted = dict(LABELS)
    for f in features:
        if f["feature"].startswith("UC-"):
            wanted[f["feature"]] = (UC_LABEL_COLOR, f"Use case {f['feature']}")
    for name, (color, desc) in wanted.items():
        print(f"label  {name}")
        if not dry:
            gh("label", "create", name, "-R", repo, "--color", color, "--description", desc, "--force")


PROJECT_Q = """
query($org:String!,$num:Int!){ organization(login:$org){ projectV2(number:$num){
  id
  fields(first:50){ nodes{
    ... on ProjectV2FieldCommon { id name dataType }
    ... on ProjectV2SingleSelectField { options { id name } }
    ... on ProjectV2IterationField { configuration { iterations { id title startDate } } }
  } }
} } }"""


def load_project(owner: str, number: int) -> tuple[str, dict]:
    p = graphql(PROJECT_Q, org=owner, num=number)["organization"]["projectV2"]
    return p["id"], {n["name"]: n for n in p["fields"]["nodes"] if n}


def ensure_fields(cfg: dict, dry: bool) -> tuple[str, dict]:
    owner, number = cfg["project"]["owner"], cfg["project"]["number"]
    pid, fields = load_project(owner, number)
    features = [f["feature"] for f in cfg["features"]]

    status = fields["Status"]
    if [o["name"] for o in status["options"]] != [s[0] for s in STATUS_OPTIONS]:
        print("field  Status → " + ", ".join(s[0] for s in STATUS_OPTIONS))
        if not dry:
            graphql(
                """mutation($f:ID!,$o:[ProjectV2SingleSelectFieldOptionInput!]){
                  updateProjectV2Field(input:{fieldId:$f,singleSelectOptions:$o}){ clientMutationId } }""",
                f=status["id"],
                o=[{"name": n, "color": c, "description": d} for n, c, d in STATUS_OPTIONS],
            )

    simple = {"Estimate": "NUMBER", "Start date": "DATE", "Target date": "DATE"}
    selects = {"Feature": features, "Area": AREAS}
    for name, dtype in simple.items():
        if name not in fields:
            print(f"field  {name} ({dtype})")
            if not dry:
                gh("project", "field-create", str(number), "--owner", owner, "--name", name, "--data-type", dtype)
    for name, opts in selects.items():
        if name not in fields:
            print(f"field  {name} ({', '.join(opts)})")
            if not dry:
                gh("project", "field-create", str(number), "--owner", owner, "--name", name,
                   "--data-type", "SINGLE_SELECT", "--single-select-options", ",".join(opts))

    if "Iteration" not in fields:
        its = sorted(cfg["iterations"].items())
        print(f"field  Iteration ({len(its)} tuần từ {its[0][1]})")
        if not dry:
            graphql(
                """mutation($p:ID!,$c:ProjectV2IterationFieldConfigurationInput!){
                  createProjectV2Field(input:{projectId:$p,dataType:ITERATION,name:"Iteration",
                    iterationConfiguration:$c}){ clientMutationId } }""",
                p=pid,
                c={
                    "startDate": its[0][1].isoformat(),
                    "duration": 7,
                    "iterations": [
                        {"title": f"Tuần {n}", "startDate": d.isoformat(), "duration": 7} for n, d in its
                    ],
                },
            )
    return load_project(owner, number) if not dry else (pid, fields)


# ---------------------------------------------------------------- issues


def existing_issues(repo: str) -> dict[str, int]:
    out = gh("issue", "list", "-R", repo, "--state", "all", "--limit", "500", "--json", "number,title")
    return {i["title"]: i["number"] for i in json.loads(out)}


def create_issue(repo: str, title: str, body: str, labels: list[str], assignees: list[str]) -> int:
    args = ["issue", "create", "-R", repo, "--title", title, "--body-file", "-"]
    for lb in labels:
        args += ["--label", lb]
    for a in assignees:
        args += ["--assignee", a]
    try:
        url = gh(*args, input_=body, retries=0).strip().splitlines()[-1]
    except RuntimeError:
        # Lỗi mạng có thể xảy ra sau khi server đã tạo issue: kiểm lại theo tiêu đề trước khi thử lại.
        time.sleep(5)
        no = existing_issues(repo).get(title)
        if no:
            return no
        url = gh(*args, input_=body).strip().splitlines()[-1]
    return int(url.rsplit("/", 1)[1])


def issue_meta(repo: str, number: int) -> dict:
    return json.loads(gh("api", f"repos/{repo}/issues/{number}"))


def assignees_for(f: dict, s: dict | None) -> list[str]:
    who = (s or {}).get("assignee") or f.get("owner")
    if not who:
        return []
    return who if isinstance(who, list) else [who]


def ensure_assignees(repo: str, meta: dict, wanted: list[str]) -> None:
    current = {a["login"].lower() for a in meta.get("assignees") or []}
    missing = [a for a in wanted if a.lower() not in current]
    if missing:
        gh("issue", "edit", str(meta["number"]), "-R", repo, "--add-assignee", ",".join(missing))


def ensure_sub_issue(repo: str, parent: int, child: int) -> None:
    subs = json.loads(gh("api", f"repos/{repo}/issues/{parent}/sub_issues", "--paginate"))
    if any(s["number"] == child for s in subs):
        return
    child_id = issue_meta(repo, child)["id"]
    gh("api", "-X", "POST", f"repos/{repo}/issues/{parent}/sub_issues", "-F", f"sub_issue_id={child_id}")


ADD_ITEM = """mutation($p:ID!,$c:ID!){ addProjectV2ItemById(input:{projectId:$p,contentId:$c}){ item{ id } } }"""


def set_fields(pid: str, item: str, fields: dict, values: dict) -> None:
    """values: tên field → giá trị (str option / số / date / 'Tuần N')."""
    parts, n = [], 0
    for name, val in values.items():
        if val is None:
            continue
        f = fields[name]
        if f["dataType"] == "NUMBER":
            v = f"{{number:{float(val)}}}"
        elif f["dataType"] == "DATE":
            v = f'{{date:"{val}"}}'
        elif f["dataType"] == "ITERATION":
            it = next(i for i in f["configuration"]["iterations"] if i["title"] == val)
            v = f'{{iterationId:"{it["id"]}"}}'
        else:
            opt = next(o for o in f["options"] if o["name"] == val)
            v = f'{{singleSelectOptionId:"{opt["id"]}"}}'
        n += 1
        parts.append(
            f'f{n}: updateProjectV2ItemFieldValue(input:{{projectId:"{pid}",itemId:"{item}",'
            f'fieldId:"{f["id"]}",value:{v}}}){{ clientMutationId }}'
        )
    if parts:
        graphql("mutation{ " + " ".join(parts) + " }")


def span(cfg: dict, iters: list[int]) -> tuple[str, str]:
    start = cfg["iterations"][min(iters)]
    end = cfg["iterations"][max(iters)] + timedelta(days=6)
    return start.isoformat(), end.isoformat()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    dry = args.dry_run

    cfg = load_backlog()
    repo = cfg["repo"]
    ensure_labels(repo, cfg["features"], dry)
    pid, fields = ensure_fields(cfg, dry)
    have = existing_issues(repo)

    def upsert(title: str, body: str, labels: list[str], assignees: list[str], values: dict) -> int | None:
        no = have.get(title)
        print(f"{'sync ' if no else 'issue'}  {title}  → {', '.join(assignees) or '-'}")
        if dry:
            return no
        if not no:
            no = create_issue(repo, title, body, labels, assignees)
            have[title] = no
        meta = issue_meta(repo, no)
        ensure_assignees(repo, meta, assignees)
        item = graphql(ADD_ITEM, p=pid, c=meta["node_id"])["addProjectV2ItemById"]["item"]["id"]
        set_fields(pid, item, fields, values)
        return no

    total = 0
    for f in cfg["features"]:
        iters = [s["iteration"] for s in f["subs"]]
        start, target = span(cfg, iters)
        parent = upsert(
            feature_title(f), feature_body(f), labels_for(f, None), assignees_for(f, None),
            {"Feature": f["feature"], "Estimate": sum(s["estimate"] for s in f["subs"]),
             "Start date": start, "Target date": target, "Iteration": f"Tuần {min(iters)}"},
        )
        total += 1
        for i, s in enumerate(f["subs"]):
            s_start, s_target = span(cfg, [s["iteration"]])
            child = upsert(
                sub_title(f, i, s), sub_body(f, s, parent), labels_for(f, s), assignees_for(f, s),
                {"Feature": f["feature"], "Area": s["area"], "Estimate": s["estimate"],
                 "Start date": s_start, "Target date": s_target, "Iteration": f"Tuần {s['iteration']}"},
            )
            total += 1
            if not dry:
                ensure_sub_issue(repo, parent, child)

    print(f"\n{total} issue {'sẽ được xử lý' if dry else 'đã đồng bộ'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
