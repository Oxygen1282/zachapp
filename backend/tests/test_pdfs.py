"""
PDF generation (services/pdf_service.py + the two Jinja templates), checked
the way a customer sees it: real WeasyPrint PDFs are rendered and their TEXT is
read back with pypdf. Only public functions and API routes are used, so the
tests don't depend on private helper names or template variable names.
"""

import os
import secrets
from datetime import datetime, timezone

import pytest

from conftest import SAMPLE_ITEMS, known_bug, pdf_image_count, pdf_text, reload
from models.estimate import Estimate
from models.estimate_item import EstimateItem
from models.invoice import Invoice
from models.invoice_item import InvoiceItem
from services.pdf_service import generate_estimate_pdf, generate_invoice_pdf

pytestmark = pytest.mark.real_pdf

ISSUED = datetime(2026, 3, 2, 15, 0, tzinfo=timezone.utc)      # 10 a.m. Eastern


def make_invoice(**overrides):
    inv = Invoice(
        job_id=1, status="Sent", invoice_number="2026007", invoice_title="Spring wash",
        disclaimer="Thanks for your business", due_type="on_completion", due_days=None,
        date_issued=ISSUED, date_paid=None, tax_name="Boise City", tax_percentage=6.0,
        subtotal=250.0, tax_amount=15.0, total=265.0, public_token=secrets.token_urlsafe(8),
    )
    inv.items = [InvoiceItem(name="House Wash", description="Front", unit_price=100.0,
                             quantity=2),
                 InvoiceItem(name="Gutters", description="All sides", unit_price=50.0,
                             quantity=1)]
    for k, v in overrides.items():
        setattr(inv, k, v)
    return inv


def make_estimate(**overrides):
    est = Estimate(
        client_id=1, status="Awaiting Response", estimate_number="2026007",
        estimate_title="Spring wash", disclaimer="Valid 30 days", date_sent=ISSUED,
        address="1 Main St", job_type="Rad Power Washing", tax_name="Akron",
        tax_percentage=6.0, subtotal=250.0, tax_amount=15.0, total=265.0,
        public_token=secrets.token_urlsafe(8), signature=None, signed_date=None,
    )
    est.items = [EstimateItem(name="House Wash", description="Front", unit_price=125.0,
                              quantity=2)]
    for k, v in overrides.items():
        setattr(est, k, v)
    return est


def invoice_text(**overrides):
    return pdf_text(generate_invoice_pdf(make_invoice(**overrides), "Jane Doe", "1 Main St"))


def estimate_text(client_name="Jane Doe", **overrides):
    return pdf_text(generate_estimate_pdf(make_estimate(**overrides), client_name, "1 Main St"))


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Jane Doe", "O'Neil & Sons, LLC", "../../etc/passwd",
                                  "  Spaces  "])
def test_pdf_file_stays_inside_the_pdf_folder(pdf_dir, name):
    path = generate_invoice_pdf(make_invoice(), name, "A")
    assert os.path.dirname(os.path.abspath(path)) == str(pdf_dir)
    base = os.path.basename(path)
    assert base.endswith(".pdf") and ".." not in base and "/" not in base
    with open(path, "rb") as f:
        assert f.read(4) == b"%PDF"


def test_regenerating_overwrites_same_file(pdf_dir):
    a = generate_invoice_pdf(make_invoice(status="Sent"), "Jane Doe", "A")
    b = generate_invoice_pdf(make_invoice(status="Paid"), "Jane Doe", "A")
    assert a == b
    assert len(os.listdir(pdf_dir)) == 1
    assert "PAID" in pdf_text(b)


@known_bug("estimates and invoices share one filename pattern")
def test_estimate_and_invoice_pdfs_do_not_collide(pdf_dir):
    """Same client + same number: both files must survive."""
    inv_path = generate_invoice_pdf(make_invoice(), "Jane Doe", "A")
    est_path = generate_estimate_pdf(make_estimate(), "Jane Doe", "A")
    assert inv_path != est_path
    assert os.path.exists(inv_path) and os.path.exists(est_path)


def test_both_pdfs_include_the_logo():
    assert pdf_image_count(generate_invoice_pdf(make_invoice(), "J", "A")) >= 1
    assert pdf_image_count(generate_estimate_pdf(make_estimate(), "J", "A")) >= 1


# ---------------------------------------------------------------------------
# Invoice content
# ---------------------------------------------------------------------------

def test_invoice_shows_recipient_number_dates_and_money():
    text = invoice_text()
    for expected in ("Jane Doe", "1 Main St", "Invoice #2026007", "Issued Mar 02, 2026",
                     "Due On Completion", "Spring wash",
                     "House Wash Front 2 $100.00 $200.00", "Gutters All sides 1 $50.00 $50.00",
                     "Subtotal $250.00", "Boise City (6.0%) $15.00", "Total $265.00",
                     "Thanks for your business"):
        assert expected in text, expected


def test_invoice_due_in_days():
    assert "Due Mar 17, 2026" in invoice_text(due_type="days", due_days=15)


def test_invoice_due_in_days_without_issue_date_falls_back():
    assert "Due On Completion" in invoice_text(due_type="days", due_days=15, date_issued=None)


@pytest.mark.parametrize("status, shown, hidden", [
    ("Paid", "PAID", "VOID"), ("Void", "VOID", "PAID"),
    ("Sent", None, ("PAID", "VOID")), ("Draft", None, ("PAID", "VOID")),
])
def test_invoice_stamp_matches_status(status, shown, hidden):
    text = invoice_text(status=status)
    if shown:
        assert shown in text
    for word in (hidden if isinstance(hidden, tuple) else (hidden,)):
        assert word not in text


def test_paid_invoice_shows_paid_date():
    text = invoice_text(status="Paid", date_paid=datetime(2026, 4, 1, 16, tzinfo=timezone.utc))
    assert "Paid Apr 01, 2026" in text


@known_bug("a line item with no description prints the word None")
def test_invoice_blank_description_prints_blank():
    inv_items = [InvoiceItem(name="House Wash", description=None, unit_price=100.0, quantity=2)]
    text = invoice_text(items=inv_items)
    assert "House Wash 2 $100.00 $200.00" in text
    assert "None" not in text


@known_bug("PDF dates use the UTC day, not business local (Eastern) time")
def test_invoice_dates_use_business_local_day():
    """Sent at 9 p.m. Mar 2 in Akron (Mar 3 in UTC): the invoice says Mar 02."""
    text = invoice_text(date_issued=datetime(2026, 3, 3, 2, 0, tzinfo=timezone.utc))
    assert "Issued Mar 02, 2026" in text


# Every other date the PDFs print, at 9 p.m. in Akron (already the next day in
# UTC). Each needs its own case: fixing only the issued date must not pass.
NINE_PM_MAR_2 = datetime(2026, 3, 3, 2, 0, tzinfo=timezone.utc)


@known_bug("PDF dates use the UTC day, not business local (Eastern) time")
@pytest.mark.parametrize("render, expected", [
    (lambda: invoice_text(date_issued=NINE_PM_MAR_2, due_type="days", due_days=15),
     "Due Mar 17, 2026"),
    (lambda: invoice_text(status="Paid", date_paid=NINE_PM_MAR_2), "Paid Mar 02, 2026"),
    (lambda: estimate_text(date_sent=NINE_PM_MAR_2), "Sent Mar 02, 2026"),
    (lambda: estimate_text(status="Approved", signature="Pat Signer", signed_date=NINE_PM_MAR_2,
                           date_sent=datetime(2026, 2, 20, 15, tzinfo=timezone.utc)),
     "Mar 02, 2026"),
], ids=["invoice-due", "invoice-paid", "estimate-sent", "estimate-signed"])
def test_other_pdf_dates_use_business_local_day(render, expected):
    text = render()
    assert expected in text
    assert "Mar 03, 2026" not in text and "Mar 18, 2026" not in text


@known_bug("templates don't escape HTML: typed tags become markup")
def test_invoice_prints_names_as_plain_text():
    text = pdf_text(generate_invoice_pdf(make_invoice(), "<b>Jane</b> & Co", "1 Main St"))
    assert "<b>Jane</b> & Co" in text


# ---------------------------------------------------------------------------
# Estimate content
# ---------------------------------------------------------------------------

def test_estimate_shows_recipient_number_and_money():
    text = estimate_text()
    """Taxed, so a total that prints the subtotal is caught."""
    for expected in ("Jane Doe", "1 Main St", "Estimate #007", "Spring wash",
                     "House Wash Front 2 $125.00 $250.00", "Subtotal $250.00",
                     "Akron (6.0%) $15.00", "Total $265.00", "Valid 30 days"):
        assert expected in text, expected


def test_unapproved_estimate_has_no_stamp_or_signature():
    text = estimate_text()
    assert "APPROVED" not in text


def test_approved_estimate_shows_stamp_signer_and_date():
    """The signer differs from the client, so the signature can't pass by
    matching the recipient line."""
    text = estimate_text(status="Approved", signature="Pat Signer",
                         signed_date=datetime(2026, 3, 5, 16, tzinfo=timezone.utc))
    assert "Pat Signer" in text
    assert "Mar 05, 2026" in text
    assert "APPROVED & SIGNED" in text
    assert "APPROVED" in text.replace("APPROVED & SIGNED", "")      # the stamp itself


@known_bug("context key is sent_data, template reads sent_date")
def test_estimate_shows_sent_date():
    assert "Sent Mar 02, 2026" in estimate_text()


@known_bug("a line item with no description prints the word None")
def test_estimate_blank_description_prints_blank():
    items = [EstimateItem(name="House Wash", description=None, unit_price=125.0, quantity=2)]
    text = estimate_text(items=items)
    assert "House Wash 2 $125.00 $250.00" in text
    assert "None" not in text


@known_bug("templates don't escape HTML: typed tags become markup")
def test_estimate_signature_prints_as_plain_text():
    """Once approval rebuilds the PDF, anyone with the link types the signature."""
    text = estimate_text(status="Approved", signature="<i>Pat</i> <b>Signer</b>",
                         signed_date=datetime(2026, 3, 5, 16, tzinfo=timezone.utc))
    assert "<i>Pat</i> <b>Signer</b>" in text


# ---------------------------------------------------------------------------
# Brand (through the API, since the brand comes from the job)
# ---------------------------------------------------------------------------

@known_bug("both templates always print Rad Power Washing")
async def test_rad_renovations_invoice_pdf_uses_its_brand(client, db, owner_h, make_client,
                                                          make_job):
    c = await make_client(name="Jane Doe", email="jane@x.com")
    j = await make_job(client=c, job_type="Rad Renovations", status="Completed")
    inv = (await client.post("/invoices/", json={"job_id": j.id, "items": SAMPLE_ITEMS},
                             headers=owner_h)).json()
    assert (await client.post(f"/invoices/{inv['id']}/send", headers=owner_h)).status_code == 200
    text = pdf_text((await reload(db, Invoice, inv["id"])).pdf_path)
    assert "Rad Renovations" in text
    assert "Rad Power Washing" not in text


@known_bug("both templates always print Rad Power Washing")
async def test_rad_renovations_estimate_pdf_uses_its_brand(client, db, owner_h, make_client):
    c = await make_client(name="Jane Doe", email="jane@x.com")
    est = (await client.post("/estimates/", json={
        "client_id": c.id, "client_address_id": c.addresses[0].id,
        "job_type": "Rad Renovations", "items": SAMPLE_ITEMS}, headers=owner_h)).json()
    assert (await client.post(f"/estimates/{est['id']}/send", headers=owner_h)).status_code == 200
    text = pdf_text((await reload(db, Estimate, est["id"])).pdf_path)
    assert "Rad Renovations" in text
    assert "Rad Power Washing" not in text
