"""
Billing page (owner side): /invoices routes — create, money/tax, list/get,
edit rules, delete rules, send (numbering, PDF attachment, email), resend,
mark paid (job reflection, notification), void, PDF download, and the
first-view service hook.
"""

import asyncio
import os
import secrets
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from conftest import SAMPLE_ITEMS, auth_header, clock_at, pdf_text, reload
from models.invoice import Invoice
from models.invoice_item import InvoiceItem
from models.item import Item
from models.job import Job
from models.notification import Notification
from models.tax_location import TaxLocation
from services.invoice_service import mark_invoice_first_view
from conftest import assert_not_found, business_year, known_bug, racy_known_bug  # noqa: F401



# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def inv_payload(job, **overrides):
    data = {
        "job_id": job.id,
        "invoice_title": "Spring wash",
        "disclaimer": "Thanks!",
        "due_type": "on_completion",
        "due_days": None,
        "tax_location_id": None,
        "items": SAMPLE_ITEMS,
    }
    data.update(overrides)
    return data


async def create_inv(client, owner_h, job, **overrides):
    r = await client.post("/invoices/", json=inv_payload(job, **overrides), headers=owner_h)
    assert r.status_code == 200, r.text
    return r.json()


async def send_inv(client, owner_h, inv_id):
    r = await client.post(f"/invoices/{inv_id}/send", headers=owner_h)
    assert r.status_code == 200, r.text
    return r.json()


async def sent_invoice(client, owner_h, job, **overrides):
    inv = await create_inv(client, owner_h, job, **overrides)
    return await send_inv(client, owner_h, inv["id"])


async def set_status(db, inv_id, status):
    i = await reload(db, Invoice, inv_id)
    i.status = status
    await db.commit()


async def job_status(db, job_id):
    return (await reload(db, Job, job_id)).status


@pytest.fixture
async def job(make_client, make_job):
    c = await make_client(name="Jane Doe", email="jane@x.com")
    return await make_job(client=c, status="Completed", address="1 Main St, Boise, ID 83702")


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

async def test_create_invoice(client, owner_h, job):
    body = await create_inv(client, owner_h, job)
    assert body["status"] == "Draft"
    assert body["job_id"] == job.id
    assert body["invoice_number"] is None
    assert body["date_issued"] is None and body["date_paid"] is None
    assert body["due_type"] == "on_completion"
    assert len(body["public_token"]) >= 32
    assert body["subtotal"] == pytest.approx(250.0)
    assert body["total"] == pytest.approx(250.0)
    assert [i["line_total"] for i in body["items"]] == [200.0, 50.0]
    # Read back in a fresh request, so this checks what was saved, not an echo.
    saved = (await client.get(f"/invoices/{body['id']}", headers=owner_h)).json()
    assert saved["invoice_title"] == "Spring wash"
    assert saved["disclaimer"] == "Thanks!"
    assert [(i["name"], i["description"]) for i in saved["items"]] == \
           [("House Wash", "Full exterior"), ("Gutter Clean", None)]


async def test_create_invoice_due_in_days(client, owner_h, job):
    body = await create_inv(client, owner_h, job, due_type="days", due_days=15)
    assert body["due_type"] == "days"
    assert body["due_days"] == 15


async def test_create_invoice_defaults_due_on_completion(client, owner_h, job):
    data = inv_payload(job)
    del data["due_type"]
    r = await client.post("/invoices/", json=data, headers=owner_h)
    assert r.json()["due_type"] == "on_completion"


async def test_create_invoice_with_tax(client, owner_h, job, make_tax):
    t = await make_tax(percentage=6.0)
    body = await create_inv(client, owner_h, job, tax_location_id=t.id)
    assert body["tax_amount"] == pytest.approx(15.0)
    assert body["total"] == pytest.approx(265.0)
    assert body["tax_name"] is None          # snapshot only at send


async def test_create_invoice_adds_items_to_catalog_once(client, db, owner_h, job):
    await create_inv(client, owner_h, job)
    await create_inv(client, owner_h, job)
    names = (await db.execute(select(Item.name).order_by(Item.name))).scalars().all()
    assert names == ["Gutter Clean", "House Wash"]


async def test_create_invoice_with_no_items(client, owner_h, job):
    body = await create_inv(client, owner_h, job, items=[])
    assert body["items"] == [] and body["total"] == 0.0


async def test_create_invoice_job_not_found(client, owner_h, job):
    r = await client.post("/invoices/", json=inv_payload(job, job_id=9999), headers=owner_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Job does not exist"


async def test_create_invoice_tax_location_not_found(client, db, owner_h, job):
    r = await client.post("/invoices/", json=inv_payload(job, tax_location_id=9999),
                          headers=owner_h)
    assert r.status_code == 400
    assert (await db.execute(select(func.count()).select_from(Invoice))).scalar_one() == 0


@pytest.mark.parametrize("bad", [
    {"due_type": "net30"},
    {"due_days": "soon"},
    {"items": [{"name": "X", "unit_price": 1, "quantity": 0.5}]},
])
async def test_create_invoice_validation(client, owner_h, job, bad):
    r = await client.post("/invoices/", json=inv_payload(job, **bad), headers=owner_h)
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# List / get
# ---------------------------------------------------------------------------

async def test_list_invoices_most_recently_modified_first(client, owner_h, job):
    a = await create_inv(client, owner_h, job)
    b = await create_inv(client, owner_h, job)
    r = await client.get("/invoices/", headers=owner_h)
    assert [i["id"] for i in r.json()] == [b["id"], a["id"]]
    await send_inv(client, owner_h, a["id"])
    r = await client.get("/invoices/", headers=owner_h)
    assert [i["id"] for i in r.json()] == [a["id"], b["id"]]


async def test_get_invoice(client, owner_h, job):
    await create_inv(client, owner_h, job, invoice_title="Other")
    inv = await create_inv(client, owner_h, job)
    r = await client.get(f"/invoices/{inv['id']}", headers=owner_h)
    assert r.status_code == 200 and r.json()["id"] == inv["id"]
    assert r.json()["invoice_title"] == "Spring wash"


async def test_get_invoice_not_found(client, owner_h):
    r = await client.get("/invoices/9999", headers=owner_h)
    assert_not_found(r)
    assert r.json()["detail"] == "Invoice not found"


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

async def test_update_draft_invoice(client, db, owner_h, job, make_tax):
    t = await make_tax(percentage=10.0)
    inv = await create_inv(client, owner_h, job)
    old_ids = [i["id"] for i in inv["items"]]
    r = await client.put(f"/invoices/{inv['id']}",
                         json=inv_payload(job, invoice_title="Revised", due_type="days",
                                          due_days=30, tax_location_id=t.id,
                                          disclaimer="Net 30, thank you",
                                          items=[{"name": "Deck Seal", "description": "Back deck",
                                                  "unit_price": 300.0, "quantity": 1}]),
                         headers=owner_h)
    assert r.status_code == 200
    body = r.json()
    assert body["invoice_title"] == "Revised"
    assert body["due_type"] == "days" and body["due_days"] == 30
    assert [i["name"] for i in body["items"]] == ["Deck Seal"]
    assert body["items"][0]["description"] == "Back deck"
    assert body["total"] == pytest.approx(330.0)
    for i in old_ids:
        assert await reload(db, InvoiceItem, i) is None
    row = await reload(db, Invoice, inv["id"])
    assert row.tax_location_id == t.id
    assert row.disclaimer == "Net 30, thank you"


async def test_update_invoice_can_move_to_another_job(client, owner_h, job, make_job):
    other = await make_job()
    inv = await create_inv(client, owner_h, job)
    r = await client.put(f"/invoices/{inv['id']}", json=inv_payload(other), headers=owner_h)
    assert r.status_code == 200
    assert r.json()["job_id"] == other.id


@pytest.mark.parametrize("status", ["Sent", "Paid", "Void"])
async def test_update_locked_invoice_rejected(client, db, owner_h, job, status):
    inv = await create_inv(client, owner_h, job)
    await set_status(db, inv["id"], status)
    r = await client.put(f"/invoices/{inv['id']}", json=inv_payload(job, invoice_title="X"),
                         headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Only draft invoices can be edited"
    assert (await reload(db, Invoice, inv["id"])).invoice_title == "Spring wash"


async def test_update_invoice_not_found(client, owner_h, job):
    r = await client.put("/invoices/9999", json=inv_payload(job), headers=owner_h)
    assert_not_found(r)


@known_bug("update_invoice never checks the job exists (500)")
async def test_update_invoice_to_missing_job_gives_404(client, owner_h, job):
    """Known bug (see the known_bug mark): currently a database error (500)."""
    inv = await create_inv(client, owner_h, job)
    r = await client.put(f"/invoices/{inv['id']}", json=inv_payload(job, job_id=9999),
                         headers=owner_h)
    assert_not_found(r)


@known_bug("autoflush hits the foreign key before the tax check (500)")
async def test_update_invoice_tax_location_not_found(client, owner_h, job):
    """Known bug (see the known_bug mark): same autoflush bug as estimates (500)."""
    inv = await create_inv(client, owner_h, job)
    r = await client.put(f"/invoices/{inv['id']}", json=inv_payload(job, tax_location_id=9999),
                         headers=owner_h)
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Delete (agreed: drafts only)
# ---------------------------------------------------------------------------

async def test_delete_draft_invoice(client, db, owner_h, job):
    inv = await create_inv(client, owner_h, job)
    item_ids = [i["id"] for i in inv["items"]]
    r = await client.delete(f"/invoices/{inv['id']}", headers=owner_h)
    assert r.status_code == 200
    assert r.json() == {"message": "Invoice deleted"}
    assert await reload(db, Invoice, inv["id"]) is None
    for i in item_ids:
        assert await reload(db, InvoiceItem, i) is None


@known_bug("the non-draft delete guard is commented out")
@pytest.mark.parametrize("status", ["Sent", "Paid", "Void"])
async def test_delete_non_draft_invoice_rejected(client, db, owner_h, job, status):
    """Known bug (see the known_bug mark): only drafts may be deleted."""
    inv = await create_inv(client, owner_h, job)
    await set_status(db, inv["id"], status)
    r = await client.delete(f"/invoices/{inv['id']}", headers=owner_h)
    assert r.status_code == 400
    assert await reload(db, Invoice, inv["id"]) is not None


async def test_delete_invoice_not_found(client, owner_h):
    r = await client.delete("/invoices/9999", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Send
# ---------------------------------------------------------------------------

async def _sent_with_tax(client, owner_h, job, make_tax):
    t = await make_tax(name="Boise City", percentage=6.0)
    inv = await create_inv(client, owner_h, job, tax_location_id=t.id)
    return inv, await send_inv(client, owner_h, inv["id"])


async def test_send_invoice_status_number_and_date(client, db, owner_h, job, make_tax):
    before = datetime.now(timezone.utc)
    inv, body = await _sent_with_tax(client, owner_h, job, make_tax)
    assert body["status"] == "Sent"
    assert body["invoice_number"] == f"{business_year()}001"
    assert datetime.fromisoformat(body["date_issued"]) >= before.replace(microsecond=0)
    assert body["email_status"] == "sent"
    row = await reload(db, Invoice, inv["id"])
    assert (row.status, row.invoice_number) == ("Sent", f"{business_year()}001")


async def test_send_invoice_freezes_tax(client, db, owner_h, job, make_tax):
    inv, body = await _sent_with_tax(client, owner_h, job, make_tax)
    assert body["tax_name"] == "Boise City"
    assert body["tax_percentage"] == 6.0
    assert body["tax_amount"] == pytest.approx(15.0)
    assert body["total"] == pytest.approx(265.0)
    row = await reload(db, Invoice, inv["id"])
    assert (row.tax_name, row.tax_percentage) == ("Boise City", 6.0)


async def test_send_invoice_writes_pdf(client, db, owner_h, job, make_tax):
    inv, _ = await _sent_with_tax(client, owner_h, job, make_tax)
    row = await reload(db, Invoice, inv["id"])
    assert row.pdf_path and os.path.exists(row.pdf_path)


async def test_send_invoice_emails_customer_with_pdf(client, db, owner_h, job, make_tax,
                                                     fake_email):
    inv, _ = await _sent_with_tax(client, owner_h, job, make_tax)
    row = await reload(db, Invoice, inv["id"])
    assert len(fake_email.sent) == 1
    mail = fake_email.sent[0]
    assert mail["to"] == "jane@x.com"
    assert mail["subject"] == f"Invoice from Rad Power Washing (Inv #{business_year()}001)"
    assert (f'href="http://frontend.test/api/public/invoices/{inv["public_token"]}/pay"'
            in mail["html"])
    assert mail["attachment_bytes"][:4] == b"%PDF"
    assert mail["attachment_filename"] == os.path.basename(row.pdf_path)


async def test_send_invoice_email_failure_reported(client, owner_h, job, fake_email):
    fake_email.succeed = False
    inv = await create_inv(client, owner_h, job)
    body = await send_inv(client, owner_h, inv["id"])
    assert body["status"] == "Sent"
    assert body["email_status"] == "failed"


async def test_send_numbers_invoices_in_sequence(client, owner_h, job):
    a = await create_inv(client, owner_h, job)
    b = await create_inv(client, owner_h, job)
    d = await create_inv(client, owner_h, job)
    y = business_year()
    assert (await send_inv(client, owner_h, a["id"]))["invoice_number"] == f"{y}001"
    assert (await send_inv(client, owner_h, b["id"]))["invoice_number"] == f"{y}002"
    assert (await send_inv(client, owner_h, d["id"]))["invoice_number"] == f"{y}003"


async def test_send_numbering_ignores_previous_years(client, db, owner_h, job):
    db.add(Invoice(job_id=job.id, public_token=secrets.token_urlsafe(16),
                   invoice_number=f"{int(business_year()) - 1}044", status="Paid"))
    await db.commit()
    inv = await create_inv(client, owner_h, job)
    assert (await send_inv(client, owner_h, inv["id"]))["invoice_number"] == f"{business_year()}001"


async def test_send_uses_live_tax_rate(client, db, owner_h, job, make_tax):
    t = await make_tax(percentage=6.0)
    inv = await create_inv(client, owner_h, job, tax_location_id=t.id)
    row = await reload(db, TaxLocation, t.id)
    row.percentage = 8.0
    await db.commit()
    body = await send_inv(client, owner_h, inv["id"])
    assert body["tax_percentage"] == 8.0
    assert body["total"] == pytest.approx(270.0)


async def test_send_after_tax_location_deleted_drops_tax(client, db, owner_h, job, make_tax):
    t = await make_tax(percentage=6.0)
    inv = await create_inv(client, owner_h, job, tax_location_id=t.id)
    await db.delete(await reload(db, TaxLocation, t.id))
    await db.commit()
    body = await send_inv(client, owner_h, inv["id"])
    assert body["tax_name"] is None
    assert body["total"] == pytest.approx(250.0)


async def test_send_without_items_rejected(client, db, owner_h, job, fake_email):
    inv = await create_inv(client, owner_h, job, items=[])
    r = await client.post(f"/invoices/{inv['id']}/send", headers=owner_h)
    assert r.status_code == 400
    assert (await reload(db, Invoice, inv["id"])).status == "Draft"
    assert fake_email.sent == []


async def test_send_client_without_email_rejected(client, db, owner_h, make_client, make_job,
                                                  fake_email):
    c = await make_client(email=None)
    j = await make_job(client=c)
    inv = await create_inv(client, owner_h, j)
    r = await client.post(f"/invoices/{inv['id']}/send", headers=owner_h)
    assert r.status_code == 400
    row = await reload(db, Invoice, inv["id"])
    assert row.status == "Draft" and row.invoice_number is None
    assert fake_email.sent == []


@pytest.mark.parametrize("status", ["Sent", "Paid", "Void"])
async def test_send_non_draft_rejected(client, db, owner_h, job, status):
    inv = await create_inv(client, owner_h, job)
    await set_status(db, inv["id"], status)
    r = await client.post(f"/invoices/{inv['id']}/send", headers=owner_h)
    assert r.status_code == 400


async def test_send_invoice_not_found(client, owner_h):
    r = await client.post("/invoices/9999/send", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Resend email
# ---------------------------------------------------------------------------

@known_bug("resend_invoice_email calls get_invoice_by_id without db (500)")
async def test_resend_invoice_email(client, owner_h, job, fake_email):
    """Known bug (see the known_bug mark): get_invoice_by_id is called without db (500)."""
    inv = await sent_invoice(client, owner_h, job)
    r = await client.post(f"/invoices/{inv['id']}/resend-email", headers=owner_h)
    assert r.status_code == 200
    assert r.json()["email_status"] == "sent"
    assert len(fake_email.sent) == 2
    assert fake_email.sent[1]["to"] == "jane@x.com"
    assert fake_email.sent[1]["subject"] == fake_email.sent[0]["subject"]
    assert fake_email.sent[1]["attachment_bytes"][:4] == b"%PDF"
    # Same email as the first send: same body (with the pay link) and same file name.
    assert fake_email.sent[1]["html"] == fake_email.sent[0]["html"]
    assert f"/public/invoices/{inv['public_token']}/pay" in fake_email.sent[1]["html"]
    assert fake_email.sent[1]["attachment_filename"] == fake_email.sent[0]["attachment_filename"]
    assert fake_email.sent[1]["attachment_filename"].endswith(".pdf")
    assert r.json()["status"] == "Sent"


@known_bug("resend_invoice_email calls get_invoice_by_id without db (500)")
async def test_resend_invoice_email_failure_reported(client, owner_h, job, fake_email):
    """Known bug (see the known_bug mark) (same bug)."""
    inv = await sent_invoice(client, owner_h, job)
    fake_email.succeed = False
    r = await client.post(f"/invoices/{inv['id']}/resend-email", headers=owner_h)
    assert r.status_code == 200
    assert r.json()["email_status"] == "failed"


@known_bug("resend_invoice_email calls get_invoice_by_id without db (500)")
async def test_resend_draft_invoice_rejected(client, owner_h, job):
    """Known bug (see the known_bug mark) (same bug: crashes before the status check)."""
    inv = await create_inv(client, owner_h, job)
    r = await client.post(f"/invoices/{inv['id']}/resend-email", headers=owner_h)
    assert r.status_code == 400


@known_bug("resend_invoice_email calls get_invoice_by_id without db (500)")
async def test_resend_client_without_email_rejected(client, db, owner_h, job):
    """Known bug (see the known_bug mark) (same bug)."""
    inv = await sent_invoice(client, owner_h, job)
    from models.client import Client
    c = await reload(db, Client, job.client_id)
    c.email = None
    await db.commit()
    r = await client.post(f"/invoices/{inv['id']}/resend-email", headers=owner_h)
    assert r.status_code == 400


@known_bug("resend_invoice_email calls get_invoice_by_id without db (500)")
async def test_resend_invoice_not_found(client, owner_h):
    """Known bug (see the known_bug mark) (same bug)."""
    r = await client.post("/invoices/9999/resend-email", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Mark paid
# ---------------------------------------------------------------------------

@pytest.mark.real_pdf
async def test_mark_paid(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    sent_text = pdf_text((await reload(db, Invoice, inv["id"])).pdf_path)
    assert "PAID" not in sent_text
    before = datetime.now(timezone.utc)

    r = await client.post(f"/invoices/{inv['id']}/paid", headers=owner_h)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "Paid"
    assert datetime.fromisoformat(body["date_paid"]) >= before.replace(microsecond=0)

    # The customer's PDF is rebuilt with the PAID stamp and the same total.
    paid_text = pdf_text((await reload(db, Invoice, inv["id"])).pdf_path)
    assert "PAID" in paid_text
    assert "Total $250.00" in paid_text


async def test_mark_paid_notifies_owner(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{inv['id']}/paid", headers=owner_h)
    notes = (await db.execute(select(Notification))).scalars().all()
    assert len(notes) == 1
    assert notes[0].type == "Invoices"
    assert notes[0].audience == "owner"
    assert "Jane Doe" in notes[0].notification_message
    assert f"#{business_year()}001" in notes[0].notification_message


@known_bug("notification reads \"Jane Doe's paid\"")
async def test_mark_paid_notification_wording(client, db, owner_h, job):
    """Known bug (see the known_bug mark): message reads "Jane Doe's paid the invoice"."""
    inv = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{inv['id']}/paid", headers=owner_h)
    note = (await db.execute(select(Notification))).scalars().one()
    assert note.notification_message == f"Invoice #{business_year()}001: Jane Doe paid the invoice."


async def test_job_becomes_paid_when_all_invoices_paid(client, db, owner_h, job):
    a = await sent_invoice(client, owner_h, job)
    b = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{a['id']}/paid", headers=owner_h)
    assert await job_status(db, job.id) == "Completed"       # b still unpaid
    await client.post(f"/invoices/{b['id']}/paid", headers=owner_h)
    assert await job_status(db, job.id) == "Paid"


async def test_other_jobs_invoices_do_not_affect_paid_status(client, db, owner_h, job,
                                                             make_job):
    """Only THIS job's invoices decide whether it is Paid."""
    other = await make_job(status="Completed", description="other job")
    await sent_invoice(client, owner_h, other)                # unpaid, other job
    a = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{a['id']}/paid", headers=owner_h)
    assert await job_status(db, job.id) == "Paid"
    assert await job_status(db, other.id) == "Completed"


async def test_draft_invoice_keeps_job_from_becoming_paid(client, db, owner_h, job):
    a = await sent_invoice(client, owner_h, job)
    await create_inv(client, owner_h, job)                    # unsent draft
    await client.post(f"/invoices/{a['id']}/paid", headers=owner_h)
    assert await job_status(db, job.id) == "Completed"


@known_bug("Void invoices are counted as unpaid")
async def test_paid_plus_void_makes_job_paid(client, db, owner_h, job):
    """Known bug (see the known_bug mark): void invoices are ignored when deciding Paid."""
    a = await sent_invoice(client, owner_h, job)
    b = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{b['id']}/void", headers=owner_h)
    await client.post(f"/invoices/{a['id']}/paid", headers=owner_h)
    assert await job_status(db, job.id) == "Paid"


@known_bug("voiding never re-checks the job's Paid status")
async def test_voiding_last_unpaid_invoice_makes_job_paid(client, db, owner_h, job):
    """Known bug (see the known_bug mark): void invoices are ignored when deciding Paid."""
    a = await sent_invoice(client, owner_h, job)
    b = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{a['id']}/paid", headers=owner_h)
    await client.post(f"/invoices/{b['id']}/void", headers=owner_h)
    assert await job_status(db, job.id) == "Paid"


async def test_job_with_only_void_invoices_is_not_paid(client, db, owner_h, job):
    a = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{a['id']}/void", headers=owner_h)
    assert await job_status(db, job.id) == "Completed"


@pytest.mark.parametrize("status", ["Draft", "Paid", "Void"])
async def test_mark_paid_wrong_status_rejected(client, db, owner_h, job, status):
    inv = await create_inv(client, owner_h, job)
    await set_status(db, inv["id"], status)
    r = await client.post(f"/invoices/{inv['id']}/paid", headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Only sent invoices can be marked paid"


async def test_mark_paid_not_found(client, owner_h):
    r = await client.post("/invoices/9999/paid", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# Void
# ---------------------------------------------------------------------------

@pytest.mark.real_pdf
async def test_void_invoice(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    assert "VOID" not in pdf_text((await reload(db, Invoice, inv["id"])).pdf_path)
    r = await client.post(f"/invoices/{inv['id']}/void", headers=owner_h)
    assert r.status_code == 200
    assert r.json()["status"] == "Void"
    assert r.json()["date_paid"] is None
    void_text = pdf_text((await reload(db, Invoice, inv["id"])).pdf_path)
    assert "VOID" in void_text
    assert "PAID" not in void_text
    assert await job_status(db, job.id) == "Completed"
    assert (await db.execute(select(func.count()).select_from(Notification))).scalar_one() == 0


@pytest.mark.parametrize("status", ["Draft", "Paid", "Void"])
async def test_void_wrong_status_rejected(client, db, owner_h, job, status):
    inv = await create_inv(client, owner_h, job)
    await set_status(db, inv["id"], status)
    r = await client.post(f"/invoices/{inv['id']}/void", headers=owner_h)
    assert r.status_code == 400
    assert r.json()["detail"] == "Only sent invoices can be voided"


async def test_void_not_found(client, owner_h):
    r = await client.post("/invoices/9999/void", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# PDF download
# ---------------------------------------------------------------------------

async def test_invoice_pdf_download(client, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    r = await client.get(f"/invoices/{inv['id']}/pdf", headers=owner_h)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"
    assert "jane_doe" in r.headers["content-disposition"]


async def test_invoice_pdf_for_draft_is_404(client, owner_h, job):
    inv = await create_inv(client, owner_h, job)
    r = await client.get(f"/invoices/{inv['id']}/pdf", headers=owner_h)
    assert_not_found(r)


async def test_invoice_pdf_missing_on_disk_is_404(client, db, owner_h, job):
    inv = await sent_invoice(client, owner_h, job)
    os.remove((await reload(db, Invoice, inv["id"])).pdf_path)
    r = await client.get(f"/invoices/{inv['id']}/pdf", headers=owner_h)
    assert_not_found(r)


async def test_invoice_pdf_not_found(client, owner_h):
    r = await client.get("/invoices/9999/pdf", headers=owner_h)
    assert_not_found(r)


# ---------------------------------------------------------------------------
# First-view hook (service only — no public invoice page yet)
# ---------------------------------------------------------------------------

async def test_mark_invoice_first_view_stamps_and_notifies_once(client, db, owner_h, job):
    """Kept on purpose: no route calls mark_invoice_first_view yet (a planned
    'customer opened the invoice' feature). Delete with the helper if dropped."""
    inv = await sent_invoice(client, owner_h, job)
    first = await mark_invoice_first_view(db, inv["id"])
    stamp = first.first_viewed_at
    assert stamp is not None
    again = await mark_invoice_first_view(db, inv["id"])
    assert again.first_viewed_at == stamp
    notes = (await db.execute(select(Notification))).scalars().all()
    assert [n.notification_message for n in notes] == \
           [f"Invoice #{business_year()}001: Jane Doe opened the invoice."]


async def test_mark_invoice_first_view_not_found(db):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        await mark_invoice_first_view(db, 9999)
    assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# Rules added after review
# ---------------------------------------------------------------------------

async def test_paying_and_voiding_move_invoice_to_top_of_list(client, owner_h, job):
    a = await sent_invoice(client, owner_h, job)
    b = await sent_invoice(client, owner_h, job)
    await client.post(f"/invoices/{a['id']}/paid", headers=owner_h)
    assert [i["id"] for i in (await client.get("/invoices/", headers=owner_h)).json()][:2] == \
        [a["id"], b["id"]]
    await client.post(f"/invoices/{b['id']}/void", headers=owner_h)
    assert [i["id"] for i in (await client.get("/invoices/", headers=owner_h)).json()][:2] == \
        [b["id"], a["id"]]


async def test_editing_invoice_moves_it_to_top_of_list(client, owner_h, job):
    a = await create_inv(client, owner_h, job)
    b = await create_inv(client, owner_h, job)
    r = await client.put(f"/invoices/{a['id']}", json=inv_payload(job, invoice_title="Changed"),
                         headers=owner_h)
    assert r.status_code == 200, r.text
    assert [i["id"] for i in (await client.get("/invoices/", headers=owner_h)).json()][:2] == \
        [a["id"], b["id"]]


@known_bug("'due in days' is accepted without a number of days")
@pytest.mark.parametrize("days", [None, 0, -5])
async def test_due_in_days_needs_a_positive_number(client, db, owner_h, job, days):
    r = await client.post("/invoices/", json=inv_payload(job, due_type="days", due_days=days),
                          headers=owner_h)
    assert r.status_code in (400, 422)
    assert (await db.execute(select(func.count()).select_from(Invoice))).scalar_one() == 0


@known_bug("line items accept blank names, zero/negative quantities and negative prices")
@pytest.mark.parametrize("bad_item", [
    {"name": "", "unit_price": 10.0, "quantity": 1},
    {"name": "   ", "unit_price": 10.0, "quantity": 1},
    {"name": "Wash", "unit_price": 10.0, "quantity": 0},
    {"name": "Wash", "unit_price": 10.0, "quantity": -1},
    {"name": "Wash", "unit_price": -10.0, "quantity": 1},
], ids=["blank-name", "spaces-name", "zero-qty", "negative-qty", "negative-price"])
async def test_invoice_rejects_bad_line_items(client, db, owner_h, job, bad_item):
    r = await client.post("/invoices/", json=inv_payload(job, items=[bad_item]), headers=owner_h)
    assert r.status_code in (400, 422)
    assert (await db.execute(select(func.count()).select_from(Invoice))).scalar_one() == 0


@known_bug("the number's year is taken in UTC, not business local time")
async def test_invoice_number_year_uses_business_local_time(client, owner, job):
    """Same rule as estimates: 9 p.m. Dec 31 in Akron is still the old year.
    Fixing only estimates must not pass."""
    with clock_at(datetime(2027, 1, 1, 2, 0, tzinfo=timezone.utc)):
        h = auth_header(owner)
        inv = await create_inv(client, h, job)
        assert (await send_inv(client, h, inv["id"]))["invoice_number"] == "2026001"


@racy_known_bug("concurrent sends race on the next number (unique violation -> 500)")
async def test_three_invoices_sent_at_once_all_get_numbers(client, db, owner_h, job):
    invs = [await create_inv(client, owner_h, job) for _ in range(3)]
    results = await asyncio.gather(*[client.post(f"/invoices/{i['id']}/send", headers=owner_h)
                                     for i in invs])
    assert [r.status_code for r in results] == [200, 200, 200]
    numbers = sorted(r.json()["invoice_number"] for r in results)
    y = business_year()
    assert numbers == [f"{y}001", f"{y}002", f"{y}003"]


@racy_known_bug("sending the same invoice twice at once emails the customer twice")
async def test_same_invoice_sent_twice_at_once_emails_once(client, db, owner_h, job, fake_email):
    inv = await create_inv(client, owner_h, job)
    results = await asyncio.gather(*[client.post(f"/invoices/{inv['id']}/send", headers=owner_h)
                                     for _ in range(2)])
    assert sorted(r.status_code for r in results) == [200, 400]
    assert len(fake_email.sent) == 1
