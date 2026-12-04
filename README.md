# nhom-18
SE373 Đồ án cuối kỳ — Nhóm 18: Business Ops Agent

Trợ lý vận hành cho **Công ty TNHH Cà phê Gỗ Mộc** (hư cấu): orchestrator cùng các agent phòng ban, có phân quyền, điểm duyệt của người, báo cáo định kỳ và audit log.

Kế hoạch và bộ UC: [docs/plan.md](docs/plan.md).

## Chạy UC-03 (HR)

Hướng dẫn demo đơn nghỉ phép, duyệt quản lý, rà soát chấm công và nghiệm thu từng task: [docs/uc03-demo.md](docs/uc03-demo.md).

```bash
python -m uvicorn opsagent.api.app:app --host 127.0.0.1 --port 8000
python -m evals.run --uc UC-03
```

Web demo dùng danh tính hư cấu và parser quy tắc offline, không phải hệ thống xác thực production hay kết quả đánh giá LLM trực tiếp.

## Cài đặt

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env    # điền key thử nghiệm
python scripts/seed.py
python -m evals.run --all
```

UC-02 (hỏi đáp quy định có trích dẫn) cần thêm nhóm `rag` để chạy embedding `BAAI/bge-m3` trên máy:

```bash
pip install -e ".[dev,rag]"
python -m opsagent.rag.ingest            # nạp data/kb vào var/chroma; lần đầu tải model bge-m3
python -m evals.run --uc UC-02
python scripts/uc02_demo.py --step 1     # kịch bản demo, xem docs/uc/UC-02-demo.md
```

Không cài `rag` thì đặt `EMBEDDING_MODEL=hash` trong `.env` (eval UC-02 dùng `UC02_EVAL_EMBEDDER=hash`): chạy được nhưng chỉ để kiểm logic, không đo chất lượng truy xuất.
Eval và demo UC-02 cần LLM cấu hình trong `.env` (`LLM_API_KEY`, hoặc `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL`).

## Chạy API run + SSE (#68)

App riêng với demo UC-03 ở trên; sẽ gộp làm một ở bước tiếp theo của #68.

```bash
OPSAGENT_DEV=1 uvicorn opsagent.api.runs_app:app --reload --app-dir src --port 8001
```

Mở http://127.0.0.1:8001, gửi yêu cầu và xem từng vòng của agent loop qua SSE. `OPSAGENT_DEV=1` bật chế độ dev: danh tính lấy từ form, echo agent làm mặc định, chỉ nhận request từ máy local (PowerShell: `$env:OPSAGENT_DEV="1"`).

| Endpoint | Việc |
|---|---|
| `POST /runs` | Body `{"message": "...", "identity": {...}, "inputs": {...}}` (identity chỉ dùng khi dev) → `202 {run_id, events_url}` |
| `GET /runs/{run_id}` | Trạng thái `running` / `finished` / `failed` và kết quả; ngoài dev chỉ chủ run hoặc admin/director xem được |
| `GET /runs/{run_id}/events` | SSE: `run_started` → `step` → `run_finished` / `run_failed`; hỗ trợ `Last-Event-ID` |

Agent thật cắm vào `RunService(agent=...)` theo Protocol `opsagent.service.Agent`: `LoopAgent` cho `AgentLoop`, `WorkflowAgent` cho workflow kiểu `HRWorkflow`.

## Cấu trúc

| Thư mục | Nội dung |
|---|---|
| `agents/` | Cấu hình từng agent phòng ban |
| `skills/` | Skill có contract đầy đủ |
| `mcp_servers/` | MCP server của hệ thống giả lập |
| `src/opsagent/` | Mã nguồn agent: graph, RAG, policy, scheduler, gateway, API |
| `data/` | Hồ sơ công ty, kho tri thức, hoá đơn hư cấu |
| `evals/` | Bộ dữ liệu chấm và script chạy eval |
| `config/` | Policy RBAC |
| `docs/` | Kế hoạch, kiến trúc, bảng phân quyền |
| `web/` | Web app quản trị |
