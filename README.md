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
