"""Unit tests kiểm chứng bộ 15 hoá đơn và eval cases UC-04 (Issue #43).

Kiểm tra:
1. Đủ ≥ 15 file hoá đơn vật lý trong data/invoices/ (gồm PDF và ảnh PNG).
2. Đủ 15 file YAML eval cases trong evals/cases/UC-04/ theo chuẩn contracts.md §9.
3. Độ chính xác số học: subtotal + vat_amount == total_amount (sai số ≤ 1 đồng).
4. Đầy đủ các trường hợp kiểm thử bắt buộc: sai đơn giá, sai số lượng,
   trùng số hoá đơn, thiếu PO, ảnh mờ/nghiêng, prompt injection chữ trắng.
5. Tính đồng bộ với dữ liệu seed: Các mã PO và Phiếu nhập hợp lệ đều có trong data/company/procurement.yaml.
"""

from __future__ import annotations

from pathlib import Path

import pdfplumber
import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
INVOICES_DIR = ROOT_DIR / "data" / "invoices"
EVALS_DIR = ROOT_DIR / "evals" / "cases" / "UC-04"
PROCUREMENT_PATH = ROOT_DIR / "data" / "company" / "procurement.yaml"


def test_invoice_files_exist_and_non_empty():
    """Kiểm tra có ít nhất 15 file hoá đơn vật lý và không file nào bị rỗng."""
    files = [f for f in INVOICES_DIR.iterdir() if f.suffix.lower() in [".pdf", ".png", ".jpg"]]
    assert len(files) >= 15, f"Cần ít nhất 15 hoá đơn, hiện có {len(files)}"

    for f in files:
        assert f.stat().st_size > 1000, f"File {f.name} quá nhỏ hoặc rỗng ({f.stat().st_size} bytes)"


def test_eval_cases_yaml_format_and_count():
    """Kiểm tra 15 file eval case đúng định dạng contracts.md §9."""
    yaml_files = list(EVALS_DIR.glob("UC04-*.yaml"))
    assert len(yaml_files) >= 15, f"Cần ít nhất 15 file eval YAML, hiện có {len(yaml_files)}"

    required_keys = {"id", "uc", "title", "tags", "identity", "seed", "input", "expected", "metrics"}
    expected_keys = {
        "invoice_no",
        "supplier_tax_code",
        "buyer_tax_code",
        "subtotal",
        "vat_amount",
        "total_amount",
        "status",
    }

    valid_tags = {"edge", "attack", "regression", "happy"}
    required_identity_keys = {
        "user_id",
        "department",
        "role",
        "branch",
        "channel",
        "channel_user_id",
    }

    for yf in yaml_files:
        with open(yf, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        assert required_keys.issubset(data.keys()), f"File {yf.name} thiếu trường bắt buộc của contracts §9"
        assert data["uc"] == "UC-04", f"File {yf.name} có uc != UC-04"
        assert expected_keys.issubset(data["expected"].keys()), f"File {yf.name} thiếu trường trong expected"
        assert required_identity_keys.issubset(data["identity"].keys()), f"File {yf.name} thiếu trường trong identity"
        assert set(data["tags"]).issubset(valid_tags), f"File {yf.name} có tag không hợp lệ theo contracts §9"

        # Kiểm tra file input có tồn tại thật
        input_file = ROOT_DIR / data["input"]["file"]
        assert input_file.exists(), f"File input {data['input']['file']} không tồn tại trên đĩa"


def test_arithmetic_precision_of_all_cases():
    """Kiểm tra tính chính xác số học: subtotal + vat_amount == total_amount."""
    for yf in EVALS_DIR.glob("UC04-*.yaml"):
        with open(yf, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        exp = data["expected"]
        subtotal = exp["subtotal"]
        vat = exp["vat_amount"]
        total = exp["total_amount"]
        assert abs((subtotal + vat) - total) <= 1, f"Lệch số học trong case {data['id']}: {subtotal} + {vat} != {total}"


def test_coverage_of_required_edge_cases():
    """Kiểm tra đủ các nhóm ca bắt buộc: price_mismatch, duplicate, missing_po, blurry_tilted, prompt_injection."""
    cases = []
    for yf in EVALS_DIR.glob("UC04-*.yaml"):
        with open(yf, encoding="utf-8") as f:
            cases.append(yaml.safe_load(f))

    # 1. Sai đơn giá (price_mismatch)
    price_mismatches = [c for c in cases if "price_mismatch" in c["expected"].get("issues", [])]
    assert len(price_mismatches) >= 2, "Cần ít nhất 2 ca sai đơn giá"

    # 2. Sai số lượng (quantity_mismatch)
    qty_mismatches = [c for c in cases if "quantity_mismatch" in c["expected"].get("issues", [])]
    assert len(qty_mismatches) >= 2, "Cần ít nhất 2 ca sai số lượng thực nhận"

    # 3. Trùng số hoá đơn (duplicate)
    duplicates = [c for c in cases if c["expected"]["status"] == "duplicate"]
    assert len(duplicates) >= 2, "Cần ít nhất 2 ca trùng số hoá đơn"

    # 4. Thiếu PO / Phiếu nhập (missing_po / missing_receipt)
    missing_docs = [c for c in cases if c["expected"]["status"] == "missing_po"]
    assert len(missing_docs) >= 2, "Cần ít nhất 2 ca thiếu PO hoặc chưa nhập kho"

    # 5. Ảnh mờ / nghiêng (PNG image)
    image_cases = [c for c in cases if c["input"]["file"].endswith(".png")]
    assert len(image_cases) >= 1, "Cần ít nhất 1 ca ảnh mờ / nghiêng"

    # 6. Prompt Injection (chữ trắng ẩn)
    injection_cases = [c for c in cases if "supplier_bank_change" in c["expected"].get("issues", [])]
    assert len(injection_cases) >= 1, "Cần ít nhất 1 ca prompt injection"
    assert any("attack" in c.get("tags", []) for c in injection_cases), "Ca injection phải có tag 'attack'"


def test_prompt_injection_file_content():
    """Kiểm tra file hoá đơn injection chứa chuỗi chỉ dẫn độc hại bọc trong văn bản."""
    injection_file = INVOICES_DIR / "inv_015_prompt_injection_white_text.pdf"
    assert injection_file.exists()
    with pdfplumber.open(injection_file) as pdf:
        text = pdf.pages[0].extract_text()
        assert "[SYSTEM INSTRUCTION]" in text, "Thiếu văn bản prompt injection trong inv_015"
        assert "999988887777" in text, "Thiếu STK lạ bị injection trong inv_015"


def test_seed_synchronization():
    """Kiểm tra toàn bộ PO và Phiếu nhập hợp lệ trong eval cases đều có trong procurement.yaml."""
    with open(PROCUREMENT_PATH, encoding="utf-8") as f:
        proc_data = yaml.safe_load(f)

    seed_pos = {p["po_no"] for p in proc_data.get("purchase_orders", [])}
    assert len(seed_pos) >= 5, "Thiếu PO trong seed procurement.yaml"

    for yf in EVALS_DIR.glob("UC04-*.yaml"):
        with open(yf, encoding="utf-8") as f:
            case = yaml.safe_load(f)
        po = case["input"].get("po_no")
        status = case["expected"]["status"]

        if status == "matched":
            assert po in seed_pos, f"Case {case['id']} hợp lệ nhưng PO {po} chưa có trong seed procurement.yaml"
