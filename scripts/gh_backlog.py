"""Đồng bộ backlog trên GitHub từ docs/backlog.yaml.

Script tạo / cập nhật label, milestone (theo phase của môn), field của Project,
issue cha và sub-issue, gắn quan hệ và thứ tự sub-issue, thêm vào Project và
điền field (Feature, Area, Iteration, Estimate, Start date, Target date),
gán assignee. Chạy lại được: ticket được nhận diện theo (feature, tiêu đề)
— tiêu đề cũ ghi trong `aka` — nên chỉ cập nhật phần khác đi.

    python scripts/gh_backlog.py --dry-run   # in ra những gì sẽ tạo / sửa
    python scripts/gh_backlog.py             # đồng bộ thật

Cần `gh` đã đăng nhập với scope `repo` và `project`.
Field Status của Project không bị đụng tới.
"""

from __future__ import annotations

import argparse
import json
import re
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
TITLE_RE = re.compile(r"^\[Phase [\d-]+\]\[(?P<feature>[^\]]+)\](?P<sub>\[Sub-issue [A-Z]\])? (?P<title>.+)$")
TRANSIENT = ("dial tcp", "timeout", "connection", "502", "503", "504")
RETRIES = 3


def gh(*args: str, input_: str | None = None, retry: bool = False) -> str:
    """Gọi gh. Chỉ thử lại khi lỗi mạng tạm thời VÀ caller đánh dấu `retry=True`.

    `retry=True` chỉ dùng cho lệnh đọc, hoặc lệnh ghi đặt giá trị cố định (chạy lại cho cùng kết quả).
    Lệnh tạo mới (issue, field, milestone, quan hệ sub-issue) không retry: lỗi mạng có thể xảy ra
    sau khi server đã ghi, thử lại sẽ tạo trùng — lần chạy script sau sẽ đọc lại và bỏ qua phần đã có.
    """
    retries = RETRIES if retry else 0
    for attempt in range(retries + 1):
        res = subprocess.run(["gh", *args], input=input_, capture_output=True, text=True, encoding="utf-8")
        if res.returncode == 0:
            return res.stdout
        err = res.stderr.strip()
        if attempt < retries and any(t in err.lower() for t in TRANSIENT):
            time.sleep(3 * (attempt + 1))
            continue
        raise RuntimeError(f"gh {' '.join(args[:3])}… failed: {err}")
    raise AssertionError("unreachable")


def graphql(query: str, retry: bool = False, **variables) -> dict:
    payload = json.dumps({"query": query, "variables": variables})
    out = json.loads(gh("api", "graphql", "--input", "-", input_=payload, retry=retry))
    if out.get("errors"):
        raise RuntimeError(json.dumps(out["errors"], ensure_ascii=False))
    return out["data"]


# ---------------------------------------------------------------- backlog


def load_backlog() -> dict:
    cfg = yaml.safe_load(BACKLOG.read_text(encoding="utf-8"))
    cfg["weeks"] = {int(k): (date.fromisoformat(v["start"]), int(v["days"])) for k, v in cfg["weeks"].items()}
    cfg["milestones"] = {int(k): v for k, v in cfg["milestones"].items()}
    return cfg


def sub_letter(i: int) -> str:
    return chr(ord("A") + i)


def phase_label(phases: list[int]) -> str:
    lo, hi = min(phases), max(phases)
    return f"Phase {lo}" if lo == hi else f"Phase {lo}-{hi}"


def feature_title(f: dict) -> str:
    return f"[{phase_label([s['phase'] for s in f['subs']])}][{f['feature']}] {f['title']}"


def sub_title(f: dict, i: int, s: dict) -> str:
    return f"[Phase {s['phase']}][{f['feature']}][Sub-issue {sub_letter(i)}] {s['title']}"


def bullet(items: list[str], check: bool = False) -> str:
    prefix = "- [ ] " if check else "- "
    return "\n".join(prefix + x for x in items)


def marker(f: dict, s: dict | None) -> str:
    return f"<!-- backlog: {f['feature']} / {s['title'] if s else '(feature)'} -->"


def feature_body(f: dict) -> str:
    parts = [f"## Overview\n{f['overview']}", f"## Reference\n- {f['reference']}"]
    if f.get("ac"):
        parts.append(f"## Acceptance Criteria\n{bullet(f['ac'], check=True)}")
    parts.append("## Notes\nTiến độ theo dõi qua sub-issue. Backlog sinh từ `docs/backlog.yaml`.")
    parts.append(marker(f, None))
    return "\n\n".join(parts) + "\n"


def sub_body(f: dict, s: dict, parent_no: int | None) -> str:
    ref = [f"Parent issue: #{parent_no}" if parent_no else "Parent issue: (gắn sau)", f["reference"]]
    parts = [
        f"## Overview\n{s.get('overview', s['title'])}.",
        f"## Reference\n{bullet(ref)}",
        f"## Scope\n{bullet(s['scope'])}",
        f"## Acceptance Criteria\n{bullet(s['ac'], check=True)}",
        marker(f, s),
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


def assignees_for(f: dict, s: dict | None) -> list[str]:
    who = (s or {}).get("assignee") or f.get("owner")
    if not who:
        return []
    return who if isinstance(who, list) else [who]


def week_span(cfg: dict, weeks: list[int]) -> tuple[str, str]:
    start = cfg["weeks"][min(weeks)][0]
    last_start, last_days = cfg["weeks"][max(weeks)]
    return start.isoformat(), (last_start + timedelta(days=last_days - 1)).isoformat()


# ---------------------------------------------------------------- setup


def managed_labels(features: list[dict]) -> dict[str, tuple[str, str]]:
    """Label do backlog sinh ra: tên → (màu, mô tả)."""
    out = dict(LABELS)
    for f in features:
        if f["feature"].startswith("UC-"):
            out[f["feature"]] = (UC_LABEL_COLOR, f"Use case {f['feature']}")
    return out


def ensure_labels(repo: str, features: list[dict], dry: bool) -> None:
    listed = gh("label", "list", "-R", repo, "--limit", "200", "--json", "name", retry=True)
    have = {lb["name"] for lb in json.loads(listed)}
    for name, (color, desc) in managed_labels(features).items():
        if name in have:
            continue
        print(f"label      + {name}")
        if not dry:
            # --force: ghi đè, chạy lại an toàn
            gh("label", "create", name, "-R", repo, "--color", color, "--description", desc, "--force", retry=True)


def ensure_milestones(repo: str, cfg: dict, dry: bool) -> None:
    have = {m["title"] for m in json.loads(gh("api", f"repos/{repo}/milestones?state=all&per_page=100", retry=True))}
    for m in cfg["milestones"].values():
        if m["title"] in have:
            continue
        print(f"milestone  + {m['title']} (hạn {m['due']})")
        if not dry:
            gh(
                "api",
                "-X",
                "POST",
                f"repos/{repo}/milestones",
                "-f",
                f"title={m['title']}",
                "-f",
                f"due_on={m['due']}T12:00:00Z",
                "-f",
                f"description={m['description']}",
            )


PROJECT_Q = """
query($org:String!,$num:Int!){ organization(login:$org){ projectV2(number:$num){
  id
  fields(first:50){ nodes{
    ... on ProjectV2FieldCommon { id name dataType }
    ... on ProjectV2SingleSelectField { options { id name color description } }
    ... on ProjectV2IterationField { configuration { iterations { id title startDate duration } } }
  } }
} } }"""

UPDATE_FIELD = """mutation($f:ID!,$o:[ProjectV2SingleSelectFieldOptionInput!]){
  updateProjectV2Field(input:{fieldId:$f,singleSelectOptions:$o}){ clientMutationId } }"""


def load_project(owner: str, number: int) -> tuple[str, dict]:
    p = graphql(PROJECT_Q, retry=True, org=owner, num=number)["organization"]["projectV2"]
    return p["id"], {n["name"]: n for n in p["fields"]["nodes"] if n}


def iteration_config(cfg: dict) -> dict:
    weeks = sorted(cfg["weeks"].items())
    return {
        "startDate": weeks[0][1][0].isoformat(),
        "duration": 7,
        "iterations": [{"title": f"Tuần {n}", "startDate": d.isoformat(), "duration": days} for n, (d, days) in weeks],
    }


def ensure_fields(cfg: dict, dry: bool) -> tuple[str, dict]:
    owner, number = cfg["project"]["owner"], cfg["project"]["number"]
    pid, fields = load_project(owner, number)
    features = [f["feature"] for f in cfg["features"]]

    # Status do nhóm quản lý trên board; script không đọc hay ghi field này
    # (ghi lại danh sách option sẽ sinh option id mới và làm mất trạng thái của mọi item).
    for name, dtype in {"Estimate": "NUMBER", "Start date": "DATE", "Target date": "DATE"}.items():
        if name not in fields:
            print(f"field      + {name} ({dtype})")
            if not dry:
                gh("project", "field-create", str(number), "--owner", owner, "--name", name, "--data-type", dtype)

    for name, opts in {"Feature": features, "Area": AREAS}.items():
        if name not in fields:
            print(f"field      + {name} ({', '.join(opts)})")
            if not dry:
                gh(
                    "project",
                    "field-create",
                    str(number),
                    "--owner",
                    owner,
                    "--name",
                    name,
                    "--data-type",
                    "SINGLE_SELECT",
                    "--single-select-options",
                    ",".join(opts),
                )
            continue
        current = fields[name]["options"]
        missing = [o for o in opts if o not in {c["name"] for c in current}]
        if missing:
            print(f"field      ~ {name} thêm option {', '.join(missing)}")
            if not dry:
                keep = [
                    {"name": c["name"], "color": c["color"], "description": c["description"] or ""} for c in current
                ]
                graphql(
                    UPDATE_FIELD,
                    f=fields[name]["id"],
                    o=keep + [{"name": o, "color": "GRAY", "description": ""} for o in missing],
                )

    conf = iteration_config(cfg)
    want = [(i["title"], i["startDate"], i["duration"]) for i in conf["iterations"]]
    if "Iteration" not in fields:
        print(f"field      + Iteration ({want[0][0]} → {want[-1][0]})")
        if not dry:
            graphql(
                """mutation($p:ID!,$c:ProjectV2IterationFieldConfigurationInput!){
                      createProjectV2Field(input:{projectId:$p,dataType:ITERATION,name:"Iteration",
                        iterationConfiguration:$c}){ clientMutationId } }""",
                p=pid,
                c=conf,
            )
    else:
        have = [(i["title"], i["startDate"], i["duration"]) for i in fields["Iteration"]["configuration"]["iterations"]]
        if have != want:
            print(f"field      ~ Iteration → {want[0][0]} ({want[0][1]}) … {want[-1][0]} ({want[-1][1]})")
            if not dry:
                graphql(
                    """mutation($f:ID!,$c:ProjectV2IterationFieldConfigurationInput!){
                          updateProjectV2Field(input:{fieldId:$f,iterationConfiguration:$c}){ clientMutationId } }""",
                    f=fields["Iteration"]["id"],
                    c=conf,
                )
    return load_project(owner, number) if not dry else (pid, fields)


# ---------------------------------------------------------------- issues


def existing_issues(repo: str) -> dict[tuple[str, str | None], int]:
    out = gh("issue", "list", "-R", repo, "--state", "all", "--limit", "500", "--json", "number,title", retry=True)
    index = {}
    for i in json.loads(out):
        m = TITLE_RE.match(i["title"])
        if m:
            index[(m["feature"], m["title"] if m["sub"] else None)] = i["number"]
    return index


def find_issue(index: dict, f: dict, s: dict | None) -> int | None:
    if s is None:
        return index.get((f["feature"], None))
    for t in [s["title"], *s.get("aka", [])]:
        if (f["feature"], t) in index:
            return index[(f["feature"], t)]
    return None


def issue_meta(repo: str, number: int) -> dict:
    return json.loads(gh("api", f"repos/{repo}/issues/{number}", retry=True))


def create_issue(repo: str, title: str, body: str, labels: list[str], assignees: list[str], milestone: str) -> int:
    args = ["issue", "create", "-R", repo, "--title", title, "--body-file", "-", "--milestone", milestone]
    for lb in labels:
        args += ["--label", lb]
    for a in assignees:
        args += ["--assignee", a]
    try:
        url = gh(*args, input_=body).strip().splitlines()[-1]
    except RuntimeError:
        # Lỗi mạng có thể xảy ra sau khi server đã tạo issue: kiểm lại theo tiêu đề trước khi thử lại.
        time.sleep(5)
        out = json.loads(
            gh("issue", "list", "-R", repo, "--state", "all", "--limit", "500", "--json", "number,title", retry=True)
        )
        for i in out:
            if i["title"] == title:
                return i["number"]
        url = gh(*args, input_=body).strip().splitlines()[-1]
    return int(url.rsplit("/", 1)[1])


def sync_issue(
    repo: str,
    meta: dict,
    title: str,
    body: str,
    labels: list[str],
    managed_labels: set[str],
    assignees: list[str],
    milestone: str,
    dry: bool,
) -> list[str]:
    """Sửa những gì khác so với backlog; trả về danh sách thay đổi.

    Label: chỉ quản lý label do backlog sinh ra (`managed_labels`); label nhóm tự gắn (bug, question…)
    được giữ nguyên.
    """
    args, changes = [], []
    if meta["title"] != title:
        args += ["--title", title]
        changes.append("title")
    # GitHub trả body với CRLF; so sánh sau khi chuẩn hoá để không sửa lại body không đổi
    if (meta.get("body") or "").replace("\r\n", "\n").strip() != body.strip():
        args += ["--body-file", "-"]
        changes.append("body")
    if (meta.get("milestone") or {}).get("title") != milestone:
        args += ["--milestone", milestone]
        changes.append("milestone")
    have_labels = {lb["name"] for lb in meta.get("labels", [])}
    missing_labels = [lb for lb in labels if lb not in have_labels]
    extra_labels = sorted((have_labels & managed_labels) - set(labels))
    if missing_labels:
        args += ["--add-label", ",".join(missing_labels)]
    if extra_labels:
        args += ["--remove-label", ",".join(extra_labels)]
    if missing_labels or extra_labels:
        changes.append("labels")
    # backlog là nguồn sự thật cho assignee: thêm người thiếu, gỡ người không còn được giao
    have_people = {a["login"] for a in meta.get("assignees") or []}
    wanted = {a.lower() for a in assignees}
    missing_people = [a for a in assignees if a.lower() not in {h.lower() for h in have_people}]
    extra_people = [h for h in have_people if h.lower() not in wanted]
    if missing_people:
        args += ["--add-assignee", ",".join(missing_people)]
    if extra_people:
        args += ["--remove-assignee", ",".join(extra_people)]
    if missing_people or extra_people:
        changes.append("assignees")
    if args and not dry:
        # edit chỉ đặt giá trị cố định (title, body, milestone, thêm/bớt label, assignee): chạy lại an toàn
        gh(
            "issue",
            "edit",
            str(meta["number"]),
            "-R",
            repo,
            *args,
            input_=body if "body" in changes else None,
            retry=True,
        )
    return changes


def ensure_sub_issues(repo: str, parent: int, children: list[dict]) -> None:
    """Gắn các sub-issue còn thiếu rồi sắp đúng thứ tự trong backlog."""
    url = f"repos/{repo}/issues/{parent}/sub_issues"
    current = json.loads(gh("api", url, "--paginate", retry=True))
    linked = {c["number"] for c in current}
    for c in children:
        if c["number"] not in linked:
            gh("api", "-X", "POST", url, "-F", f"sub_issue_id={c['id']}")
            current.append(c)
    if [c["number"] for c in current] == [c["number"] for c in children]:
        return
    for prev, c in zip(children, children[1:], strict=False):
        gh(
            "api",
            "-X",
            "PATCH",
            f"{url}/priority",
            "-F",
            f"sub_issue_id={c['id']}",
            "-F",
            f"after_id={prev['id']}",
            retry=True,
        )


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
        graphql("mutation{ " + " ".join(parts) + " }", retry=True)  # đặt giá trị field


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    dry = args.dry_run

    cfg = load_backlog()
    repo = cfg["repo"]
    milestone = {k: v["title"] for k, v in cfg["milestones"].items()}
    ensure_labels(repo, cfg["features"], dry)
    ensure_milestones(repo, cfg, dry)
    pid, fields = ensure_fields(cfg, dry)
    index = existing_issues(repo)
    managed = set(managed_labels(cfg["features"]))
    counts = {"new": 0, "updated": 0, "same": 0}

    def upsert(f: dict, s: dict | None, title: str, body: str, ms: str, values: dict) -> dict | None:
        labels, people = labels_for(f, s), assignees_for(f, s)
        no = find_issue(index, f, s)
        if no is None:
            counts["new"] += 1
            print(f"+ {title}  → {', '.join(people)}")
            if dry:
                return None
            no = create_issue(repo, title, body, labels, people, ms)
            meta = issue_meta(repo, no)
        else:
            meta = issue_meta(repo, no)
            changes = sync_issue(repo, meta, title, body, labels, managed, people, ms, dry)
            counts["updated" if changes else "same"] += 1
            if changes:
                print(f"~ #{no} {title}  ({', '.join(changes)})")
        if not dry:
            # item đã có trong Project thì API trả lại item cũ, nên retry an toàn
            item = graphql(ADD_ITEM, retry=True, p=pid, c=meta["node_id"])["addProjectV2ItemById"]["item"]["id"]
            set_fields(pid, item, fields, values)
        return {"number": meta["number"], "id": meta["id"]}

    for f in cfg["features"]:
        weeks = [s["week"] for s in f["subs"]]
        start, target = week_span(cfg, weeks)
        parent = upsert(
            f,
            None,
            feature_title(f),
            feature_body(f),
            milestone[max(s["phase"] for s in f["subs"])],
            {
                "Feature": f["feature"],
                "Estimate": sum(s["estimate"] for s in f["subs"]),
                "Start date": start,
                "Target date": target,
                "Iteration": f"Tuần {min(weeks)}",
            },
        )
        parent_no = parent["number"] if parent else find_issue(index, f, None)
        children = []
        for i, s in enumerate(f["subs"]):
            s_start, s_target = week_span(cfg, [s["week"]])
            child = upsert(
                f,
                s,
                sub_title(f, i, s),
                sub_body(f, s, parent_no),
                milestone[s["phase"]],
                {
                    "Feature": f["feature"],
                    "Area": s["area"],
                    "Estimate": s["estimate"],
                    "Start date": s_start,
                    "Target date": s_target,
                    "Iteration": f"Tuần {s['week']}",
                },
            )
            if child:
                children.append(child)
        if not dry and parent:
            ensure_sub_issues(repo, parent["number"], children)

    total = sum(counts.values())
    verb = "sẽ" if dry else "đã"
    print(
        f"\n{total} issue: {counts['new']} {verb} tạo mới, {counts['updated']} {verb} cập nhật, "
        f"{counts['same']} không đổi nội dung (field Project {verb} được đồng bộ lại)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
