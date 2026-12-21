"""
PDF generation (services/pdf_service.py): filenames, the data handed to the
invoice/estimate templates, real rendering with WeasyPrint, and the
estimate-vs-invoice filename collision.
"""

import os
import secrets
from datetime import datetime, timezone

import pytest

from models.estimate import Estimate
from models.estimate_item import EstimateItem
from models.invoice import Invoice
from models.invoice_item import InvoiceItem
from services import pdf_service
from services.pdf_service import (
    _build_estimate_context,
    _build_filename,
    _build_invoice_context,
    generate_estimate_pdf,
    generate_invoice_pdf,
)

ISSUED = datetime(2026, 3, 2, 15, 0, tzinfo=timezone.utc)


def make_invoice(**overrides):
    inv = Invoice(
        job_id=1, status="Sent", invoice_number="2026007", invoice_title="Spring wash",
        disclaimer="Thanks!", due_type="on_completion", due_days=None,
        date_issued=ISSUED, date_paid=None, tax_name="Boise City", tax_percentage=6.0,
        subtotal=250.0, tax_amount=15.0, total=265.0, public_token=secrets.token_urlsafe(8),
    )
    inv.items = [InvoiceItem(name="House Wash", description="Front", unit_price=100.0,
                             quantity=2),
                 InvoiceItem(name="Gutters", description=None, unit_price=50.0, quantity=1)]
    for k, v in overrides.items():
        setattr(inv, k, v)
    return inv


def make_estimate(**overrides):
    est = Estimate(
        client_id=1, status="Awaiting Response", estimate_number="2026007",
        estimate_title="Spring wash", disclaimer="Valid 30 days", date_sent=ISSUED,
        address="1 Main St", job_type="Rad Power Washing", tax_name=None,
        tax_percentage=None, subtotal=250.0, tax_amount=0.0, total=250.0,
        public_token=secrets.token_urlsafe(8), signature=None, signed_date=None,
    )
    est.items = [EstimateItem(name="House Wash", description=None, unit_price=125.0,
                              quantity=2)]
    for k, v in overrides.items():
        setattr(est, k, v)
    return est


def render(template_name, context):
    return pdf_service._jinja_env.get_template(template_name).render(context)


# ---------------------------------------------------------------------------
# Filenames
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name, expected", [
    ("Jane Doe", "jane_doe_2026007.pdf"),
    ("O'Neil & Sons, LLC", "o_neil___sons__llc_2026007.pdf"),
    ("  Spaces  ", "spaces_2026007.pdf"),
    ("../../etc/passwd", "etc_passwd_2026007.pdf"),
])
def test_build_filename_is_safe(name, expected):
    assert _build_filename(name, "2026007") == expected


# ---------------------------------------------------------------------------
# Invoice context
# ---------------------------------------------------------------------------

def test_invoice_context_due_on_completion():
    ctx = _build_invoice_context(make_invoice(), "Jane Doe", "1 Main St")
    assert ctx["due_display"] == "On Completion"
    assert ctx["issued_date"] == "Mar 02, 2026"
    assert ctx["paid_date"] == ""
    assert ctx["watermark"] == ""
    assert ctx["client_name"] == "Jane Doe"
    assert ctx["job_address"] == "1 Main St"
    assert ctx["total"] == 265.0
    assert len(ctx["items"]) == 2


def test_invoice_context_due_in_days():
    ctx = _build_invoice_context(make_invoice(due_type="days", due_days=15), "J", "A")
    assert ctx["due_display"] == "Mar 17, 2026"


def test_invoice_context_days_without_issue_date_falls_back():
    ctx = _build_invoice_context(make_invoice(due_type="days", due_days=15, date_issued=None),
                                 "J", "A")
    assert ctx["due_display"] == "On Completion"
    assert ctx["issued_date"] == ""


@pytest.mark.parametrize("status, watermark", [("Paid", "paid"), ("Void", "void"),
                                               ("Sent", ""), ("Draft", "")])
def test_invoice_watermark(status, watermark):
    ctx = _build_invoice_context(make_invoice(status=status), "J", "A")
    assert ctx["watermark"] == watermark


def test_invoice_paid_date_shown():
    paid = datetime(2026, 4, 1, tzinfo=timezone.utc)
    ctx = _build_invoice_context(make_invoice(status="Paid", date_paid=paid), "J", "A")
    assert ctx["paid_date"] == "Apr 01, 2026"


def test_invoice_template_renders_key_values():
    html = render("invoice.html", _build_invoice_context(
        make_invoice(status="Paid", due_type="days", due_days=15), "Jane Doe", "1 Main St"))
    for text in ("Jane Doe", "1 Main St", "2026007", "Mar 02, 2026", "Mar 17, 2026",
                 "House Wash", "PAID"):
        assert text in html


# ---------------------------------------------------------------------------
# Estimate context
# ---------------------------------------------------------------------------

def test_estimate_context_basics():
    ctx = _build_estimate_context(make_estimate(), "Jane Doe", "1 Main St")
    assert ctx["client_name"] == "Jane Doe"
    assert ctx["address"] == "1 Main St"
    assert ctx["estimate_number"] == "2026007"
    assert ctx["watermark"] == ""
    assert ctx["signature"] is None
    assert ctx["signed_date"] == ""


def test_estimate_context_approved():
    signed = datetime(2026, 3, 5, tzinfo=timezone.utc)
    ctx = _build_estimate_context(
        make_estimate(status="Approved", signature="Jane Doe", signed_date=signed), "J", "A")
    assert ctx["watermark"] == "approved"
    assert ctx["signature"] == "Jane Doe"
    assert ctx["signed_date"] == "Mar 05, 2026"


def test_estimate_pdf_shows_sent_date():
    """EXPECTED TO FAIL until fixed: the context key is 'sent_data' but the
    template reads 'sent_date', so the Sent date is always blank."""
    html = render("estimate.html", _build_estimate_context(make_estimate(), "Jane", "A"))
    assert "Mar 02, 2026" in html


def test_estimate_template_renders_approval():
    signed = datetime(2026, 3, 5, tzinfo=timezone.utc)
    html = render("estimate.html", _build_estimate_context(
        make_estimate(status="Approved", signature="Jane Doe", signed_date=signed),
        "Jane Doe", "1 Main St"))
    for text in ("APPROVED", "Jane Doe", "Mar 05, 2026", "1 Main St", "House Wash"):
        assert text in html


# ---------------------------------------------------------------------------
# Real rendering
# ---------------------------------------------------------------------------

def test_generate_invoice_pdf_writes_real_pdf(pdf_dir):
    path = generate_invoice_pdf(make_invoice(), "Jane Doe", "1 Main St")
    assert path == os.path.join(str(pdf_dir), "jane_doe_2026007.pdf")
    with open(path, "rb") as f:
        assert f.read(4) == b"%PDF"


def test_generate_estimate_pdf_writes_real_pdf(pdf_dir):
    path = generate_estimate_pdf(make_estimate(), "Jane Doe", "1 Main St")
    assert os.path.dirname(path) == str(pdf_dir)
    with open(path, "rb") as f:
        assert f.read(4) == b"%PDF"


def test_regenerating_overwrites_same_file(pdf_dir):
    a = generate_invoice_pdf(make_invoice(status="Sent"), "Jane Doe", "A")
    b = generate_invoice_pdf(make_invoice(status="Paid"), "Jane Doe", "A")
    assert a == b
    assert len(os.listdir(pdf_dir)) == 1


def test_estimate_and_invoice_pdfs_do_not_collide(pdf_dir):
    """EXPECTED TO FAIL until fixed: both use '<client>_<number>.pdf' in the same
    folder, so estimate #2026007 and invoice #2026007 overwrite each other."""
    inv_path = generate_invoice_pdf(make_invoice(), "Jane Doe", "A")
    est_path = generate_estimate_pdf(make_estimate(), "Jane Doe", "A")
    assert inv_path != est_path
    assert os.path.exists(inv_path) and os.path.exists(est_path)
