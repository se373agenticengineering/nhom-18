"""Action reconcile_invoice: chỉ nhận tên tệp phẳng trong data/invoices."""

import pytest

from opsagent.actions.executor import _invoice_path


@pytest.mark.parametrize("bad", ["../secret.pdf", "/etc/passwd", "C:\\x\\a.pdf", "sub/a.pdf", "..", "", None])
def test_rejects_paths_outside_invoice_dir(bad):
    with pytest.raises(ValueError) as exc:
        _invoice_path(bad)
    assert "C:" not in str(exc.value) and "data" not in str(exc.value)


def test_accepts_flat_name_inside_invoice_dir():
    path = _invoice_path("hoa_don_01.pdf")
    assert path.endswith("hoa_don_01.pdf") and "invoices" in path
